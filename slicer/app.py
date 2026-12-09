"""
Runi slicer service — PrusaSlicer CLI behind a small HTTP API.

Runs as the `slicer` compose service (internal only; the shell `printer` module is
its one client). Presets come from the PrusaResearch vendor bundle that ships with
PrusaSlicer, flattened here (the 2.7 CLI cannot load a system preset by name), plus
any user config exported from the PrusaSlicer GUI dropped into /profiles.

Endpoints
  GET  /health                     version + vendor bundle info
  GET  /presets?kind=&printer=     preset names (printer | print | filament)
  POST /info    (multipart file)   model size / volume / manifold, no slicing
  POST /slice   (multipart)        slice -> {id, filename, meta}
  GET  /output/{id}                download the sliced (b)gcode
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

SLICER_BIN   = os.getenv("PRUSA_SLICER_BIN", "prusa-slicer")
VENDOR_INI   = Path(os.getenv("PRUSA_VENDOR_INI", "/usr/share/PrusaSlicer/profiles/PrusaResearch.ini"))
PROFILES_DIR = Path(os.getenv("PROFILES_DIR", "/profiles"))
OUT_DIR      = Path(os.getenv("OUT_DIR", "/data/out"))
OUT_TTL_S    = 7 * 24 * 3600
MODEL_EXT    = {".stl", ".3mf", ".obj", ".step", ".stp", ".amf"}
# Keys that only mean something inside the vendor bundle / preset UI.
_DROP_KEYS   = {"inherits", "renamed_from", "alias"}

OUT_DIR.mkdir(parents=True, exist_ok=True)
app = FastAPI(title="Runi slicer", version="1.0.0")


# ── Vendor bundle parsing / preset flattening ─────────────────────────────────

@lru_cache(maxsize=1)
def _bundle() -> Dict[str, Dict[str, Dict[str, str]]]:
    """{kind: {name: {key: value}}} from the vendor ini (raw, unresolved)."""
    out: Dict[str, Dict[str, Dict[str, str]]] = {}
    cur: Optional[Dict[str, str]] = None
    if not VENDOR_INI.exists():
        return out
    for line in VENDOR_INI.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            m = re.match(r"\[(\w+):(.+)\]\s*$", line)
            cur = None
            if m:
                cur = out.setdefault(m.group(1), {}).setdefault(m.group(2), {})
            continue
        if cur is None or not line.strip() or line.lstrip().startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            cur[k.strip()] = v.strip()
    return out


def _resolve(kind: str, name: str, _seen: tuple = ()) -> Dict[str, str]:
    sections = _bundle().get(kind, {})
    if name not in sections:
        raise KeyError(f"{kind} preset not found: {name!r}")
    if name in _seen:
        raise ValueError(f"inheritance loop at {name!r}")
    raw = sections[name]
    merged: Dict[str, str] = {}
    parents = [p.strip().strip('"') for p in raw.get("inherits", "").split(";") if p.strip()]
    for p in parents:
        merged.update(_resolve(kind, p, _seen + (name,)))
    merged.update(raw)
    return merged


def _flatten(kind: str, name: str) -> Dict[str, str]:
    cfg = {k: v for k, v in _resolve(kind, name).items() if k not in _DROP_KEYS}
    cfg[f"{kind}_settings_id"] = f'"{name}"'
    return cfg


def _user_ini(name: str) -> Path:
    p = (PROFILES_DIR / name).resolve()
    if p.parent != PROFILES_DIR.resolve() or p.suffix.lower() != ".ini" or not p.exists():
        raise HTTPException(404, f"user profile not found in /profiles: {name}")
    return p


def _write_ini(path: Path, cfg: Dict[str, str]) -> None:
    path.write_text("".join(f"{k} = {v}\n" for k, v in cfg.items()), encoding="utf-8")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _version() -> str:
    try:
        r = subprocess.run([SLICER_BIN, "--help"], capture_output=True, text=True, timeout=60)
        return (r.stdout or r.stderr).splitlines()[0].strip()
    except Exception as exc:  # pragma: no cover
        return f"unavailable: {exc}"


def _safe_stem(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name or "model").stem).strip("._") or "model"
    return stem[:48]


async def _save_upload(f: UploadFile, workdir: Path) -> Path:
    ext = Path(f.filename or "").suffix.lower()
    if ext not in MODEL_EXT:
        raise HTTPException(400, f"unsupported model type {ext!r}; use one of {sorted(MODEL_EXT)}")
    dst = workdir / f"{_safe_stem(f.filename)}{ext}"
    with dst.open("wb") as fh:
        shutil.copyfileobj(f.file, fh)
    return dst


def _run(args: List[str], timeout: int = 900) -> subprocess.CompletedProcess:
    r = subprocess.run([SLICER_BIN, *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        tail = "\n".join((r.stderr or r.stdout).strip().splitlines()[-15:])
        raise HTTPException(422, f"PrusaSlicer failed (exit {r.returncode}):\n{tail}")
    return r


def _parse_info(text: str) -> List[dict]:
    """`prusa-slicer --info` -> one dict per model file."""
    models: List[dict] = []
    cur: dict = {}
    for line in text.splitlines():
        m = re.match(r"\[(.+)\]\s*$", line.strip())
        if m:
            cur = {"file": m.group(1)}
            models.append(cur)
            continue
        if "=" in line and cur is not None:
            k, v = [s.strip() for s in line.split("=", 1)]
            cur[k] = v
    for mdl in models:
        try:
            mdl["size_mm"] = [round(float(mdl[f"size_{a}"]), 2) for a in "xyz"]
        except (KeyError, ValueError):
            pass
    return models


_META_PATTERNS = {
    "print_time":       r"estimated printing time \(normal mode\)\s*=\s*(.+)",
    "print_time_silent": r"estimated printing time \(silent mode\)\s*=\s*(.+)",
    "filament_mm":      r"filament used \[mm\]\s*=\s*([\d.]+)",
    "filament_cm3":     r"filament used \[cm3\]\s*=\s*([\d.]+)",
    "filament_g":       r"(?:total )?filament used \[g\]\s*=\s*([\d.]+)",
    "filament_cost":    r"total filament cost\s*=\s*([\d.]+)",
    "layer_height":     r"^; layer_height\s*=\s*([\d.]+)",
    "fill_density":     r"^; fill_density\s*=\s*(\S+)",
    "support_material": r"^; support_material\s*=\s*(\d)",
    "filament_type":    r"^; filament_type\s*=\s*(.+)",
    "nozzle_diameter":  r"^; nozzle_diameter\s*=\s*(.+)",
    "printer_model":    r"^; printer_model\s*=\s*(.+)",
    "max_layer_z":      r"max_layer_z\s*=\s*([\d.]+)",
}


def _meta_from_text(text: str) -> dict:
    meta = {}
    for k, pat in _META_PATTERNS.items():
        m = re.search(pat, text, re.MULTILINE)
        if m:
            meta[k] = m.group(1).strip()
    return meta


def _gcode_meta(gcode_path: Path, binary: bool, cfg_dump: Path) -> dict:
    if not binary:
        data = gcode_path.read_bytes()
        text = (data[:200_000] + b"\n" + data[-400_000:]).decode("utf-8", "replace")
        return _meta_from_text(text)
    # .bgcode metadata blocks are plain "key=value" text inside the binary container
    # (the config block may be compressed), so read what we can and top up from the
    # exported config.
    raw = gcode_path.read_bytes().decode("latin-1", "replace")
    meta = {}
    for k, pat in _META_PATTERNS.items():
        m = re.search(pat.replace("^; ", r"(?:^|\n|\x00); ?"),
                      raw, re.MULTILINE)
        if m:
            meta[k] = m.group(1).split("\x00")[0].strip()
    if cfg_dump.exists():
        for k, v in _meta_from_text(
                "\n".join("; " + l for l in cfg_dump.read_text().splitlines())).items():
            meta.setdefault(k, v)
    return meta


def _gc_outputs() -> None:
    cutoff = time.time() - OUT_TTL_S
    for p in OUT_DIR.glob("*"):
        try:
            if p.stat().st_mtime < cutoff:
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
        except OSError:
            pass


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    b = _bundle()
    vendor_ver = ""
    if VENDOR_INI.exists():
        m = re.search(r"^config_version\s*=\s*(\S+)", VENDOR_INI.read_text(encoding="utf-8"), re.M)
        vendor_ver = m.group(1) if m else ""
    return {
        "ok": shutil.which(SLICER_BIN) is not None,
        "slicer": _version(),
        "vendor_bundle": vendor_ver,
        "preset_counts": {k: len(v) for k, v in b.items() if k in ("printer", "print", "filament")},
        "user_profiles": sorted(p.name for p in PROFILES_DIR.glob("*.ini")) if PROFILES_DIR.exists() else [],
    }


@app.get("/presets")
def presets(kind: str = "printer", printer: str = "MINI", q: str = ""):
    """Concrete (non-abstract) vendor presets. `printer` filters print/filament
    presets to the @<printer> family (default MINI) plus generic filaments."""
    if kind not in ("printer", "print", "filament"):
        raise HTTPException(400, "kind must be printer | print | filament")
    names = [n for n in _bundle().get(kind, {}) if not n.startswith("*")]
    if printer:
        tag = printer.upper()
        if kind == "printer":
            names = [n for n in names if tag in n.upper()]
        elif kind == "print":
            names = [n for n in names if re.search(rf"@{tag}\b", n, re.I)
                     or re.search(rf"\b{tag}\b", n.split("@")[-1], re.I)]
        else:  # filament: printer-specific variants + generic ones (no @)
            names = [n for n in names if "@" not in n or re.search(rf"@{tag}(IS)?\b", n, re.I)]
    if q:
        names = [n for n in names if q.lower() in n.lower()]
    return {"kind": kind, "count": len(names), "presets": sorted(names)}


@app.post("/info")
async def model_info(file: UploadFile = File(...)):
    with tempfile.TemporaryDirectory() as td:
        model = await _save_upload(file, Path(td))
        r = _run(["--info", str(model)], timeout=300)
        return {"models": _parse_info(r.stdout)}


@app.post("/slice")
async def slice_model(
    file: UploadFile = File(...),
    printer: str = Form("Original Prusa MINI & MINI+"),
    print_preset: str = Form("0.20mm QUALITY @MINI"),
    filament: str = Form("Prusament PLA"),
    user_profile: str = Form(""),          # optional exported .ini in /profiles (applied after presets)
    overrides: str = Form("{}"),           # JSON {config_key: value}, applied last
    binary_gcode: bool = Form(True),       # MINI firmware >= 5.1 reads .bgcode; 4.x needs plain gcode
    scale: str = Form(""),                 # "150%" or "1.5"
    rotate: float = Form(0.0),             # degrees around Z
    rotate_x: float = Form(0.0),
    rotate_y: float = Form(0.0),
    copies: int = Form(1),
    scale_to_fit: bool = Form(False),      # shrink to the printer's build volume
    output_name: str = Form(""),
):
    _gc_outputs()
    try:
        ov = json.loads(overrides or "{}")
        if not isinstance(ov, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "overrides must be a JSON object of config_key -> value")

    job_id = uuid.uuid4().hex[:12]
    work = OUT_DIR / job_id
    work.mkdir(parents=True)
    try:
        model = await _save_upload(file, work)
        loads: List[str] = []
        for kind, name in (("printer", printer), ("print", print_preset), ("filament", filament)):
            if not name:
                continue
            try:
                cfg = _flatten(kind, name)
            except KeyError as exc:
                raise HTTPException(404, str(exc))
            ini = work / f"{kind}.ini"
            _write_ini(ini, cfg)
            loads += ["--load", str(ini)]
        if user_profile:
            loads += ["--load", str(_user_ini(user_profile))]
        final = {"binary_gcode": "1" if binary_gcode else "0"}
        final.update({str(k): str(v) for k, v in ov.items()})
        _write_ini(work / "overrides.ini", final)
        loads += ["--load", str(work / "overrides.ini")]

        ext = ".bgcode" if binary_gcode else ".gcode"
        stem = _safe_stem(output_name or file.filename or "model")
        out_path = work / f"{stem}{ext}"
        args = ["--export-gcode", *loads, "--output", str(out_path)]
        if scale_to_fit:
            args += ["--scale-to-fit", _bed_fit(work)]
        elif scale:
            args += ["--scale", scale]
        if rotate:
            args += ["--rotate", str(rotate)]
        if rotate_x:
            args += ["--rotate-x", str(rotate_x)]
        if rotate_y:
            args += ["--rotate-y", str(rotate_y)]
        if copies and copies > 1:
            args += ["--duplicate", str(min(copies, 50))]
        args.append(str(model))

        t0 = time.time()
        r = _run(args)
        cfg_dump = work / "final_config.ini"
        _run(["--save", str(cfg_dump), *loads], timeout=120)
        info = _parse_info(_run(["--info", str(model)], timeout=300).stdout)
        meta = _gcode_meta(out_path, binary_gcode, cfg_dump)
        result = {
            "id": job_id,
            "filename": out_path.name,
            "bytes": out_path.stat().st_size,
            "slice_seconds": round(time.time() - t0, 1),
            "presets": {"printer": printer, "print": print_preset, "filament": filament,
                        "user_profile": user_profile or None},
            "overrides": ov,
            "model": info[0] if info else {},
            "meta": meta,
            "warnings": [l for l in (r.stdout + r.stderr).splitlines()
                         if re.search(r"warn|error|outside|empty", l, re.I)][:20],
        }
        (work / "result.json").write_text(json.dumps(result, indent=2))
        model.unlink(missing_ok=True)
        return result
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


def _bed_fit(work: Path) -> str:
    cfg = (work / "printer.ini").read_text() if (work / "printer.ini").exists() else ""
    bed = re.search(r"^bed_shape = (.+)$", cfg, re.M)
    h = re.search(r"^max_print_height = ([\d.]+)", cfg, re.M)
    xs, ys = [0.0], [0.0]
    if bed:
        for pt in bed.group(1).split(","):
            x, y = pt.split("x")
            xs.append(float(x)); ys.append(float(y))
    # leave a small margin for skirt/brim
    return f"{max(xs) - 6:g},{max(ys) - 6:g},{float(h.group(1)) if h else 180:g}"


@app.get("/output/{job_id}")
def output(job_id: str):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(400, "bad id")
    work = OUT_DIR / job_id
    files = [p for p in work.glob("*") if p.suffix in (".gcode", ".bgcode")]
    if not files:
        raise HTTPException(404, "no output for that id (expired or never sliced)")
    return FileResponse(files[0], filename=files[0].name, media_type="application/octet-stream")


@app.get("/output/{job_id}/result")
def output_result(job_id: str):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(400, "bad id")
    p = OUT_DIR / job_id / "result.json"
    if not p.exists():
        raise HTTPException(404, "unknown id")
    return json.loads(p.read_text())
