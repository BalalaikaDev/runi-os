"""
3D Printer — Prusa MINI/MINI+ over PrusaLink (local HTTP API, firmware 5.x),
with slicing delegated to the `slicer` sibling container (PrusaSlicer CLI).

Connection settings come from env (PRUSALINK_HOST / _USER / _PASSWORD / _API_KEY)
and can be overridden at runtime via POST /config (stored in printer_config.json,
gitignored). The printer's knowledge base (build volume, nozzle, default presets,
filaments on hand, notes) is printer_profile.json — GET/PUT /profile.

PrusaLink v1 auth is HTTP Digest (user "maker", password from the printer's
Settings → Network → PrusaLink menu). Older firmware with an API key is supported
via X-Api-Key.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

log = logging.getLogger("printer")

_HERE         = Path(__file__).parent
_PROFILE_PATH = _HERE / "printer_profile.json"
_CONFIG_PATH  = _HERE / "printer_config.json"
_MACRO_NAME   = "RUNI_MACRO.gcode"
_IDLE_STATES  = {"IDLE", "READY", "FINISHED", "STOPPED", "ERROR_CLEARED"}
_SAFE_NAME    = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,90}\.(b?gcode)$", re.I)

# Built-in macros for POST /gcode (run as a tiny print file — PrusaLink has no
# raw-gcode endpoint on the MINI).
_MACROS: Dict[str, List[str]] = {
    "home":          ["G28 ; home all axes"],
    "preheat_pla":   ["M104 S215", "M140 S60"],
    "preheat_petg":  ["M104 S240", "M140 S85"],
    "preheat_asa":   ["M104 S260", "M140 S105"],
    "cooldown":      ["M104 S0", "M140 S0", "M107"],
    "park":          ["G28", "G1 Z50 F720", "G1 X178 Y178 F4200"],
    "disable_motors": ["M84"],
}


# ── Config / profile storage ────────────────────────────────────────────────

def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _config() -> Dict[str, str]:
    cfg = {
        "host":     os.getenv("PRUSALINK_HOST", ""),
        "user":     os.getenv("PRUSALINK_USER", "maker"),
        "password": os.getenv("PRUSALINK_PASSWORD", ""),
        "api_key":  os.getenv("PRUSALINK_API_KEY", ""),
        "storage":  os.getenv("PRUSALINK_STORAGE", "usb"),
    }
    cfg.update({k: v for k, v in _read_json(_CONFIG_PATH, {}).items() if v not in (None, "")})
    host = cfg["host"].strip().rstrip("/")
    if host and not host.startswith(("http://", "https://")):
        host = "http://" + host
    cfg["host"] = host
    return cfg


def _profile() -> Dict[str, Any]:
    return _read_json(_PROFILE_PATH, {})


# ── PrusaLink client ────────────────────────────────────────────────────────

class _Link:
    def __init__(self, cfg: Dict[str, str]):
        if not cfg["host"]:
            raise HTTPException(503, "printer not configured: set PRUSALINK_HOST (+ PRUSALINK_PASSWORD) "
                                     "in .env or POST /api/printer/config")
        self.cfg = cfg
        self.auth = httpx.DigestAuth(cfg["user"], cfg["password"]) if cfg["password"] else None
        self.headers = {"X-Api-Key": cfg["api_key"]} if cfg["api_key"] else {}

    async def req(self, method: str, path: str, *, timeout: float = 10.0,
                  ok404: bool = False, **kw) -> httpx.Response:
        headers = {**self.headers, **kw.pop("headers", {})}
        try:
            async with httpx.AsyncClient(timeout=timeout, auth=self.auth) as c:
                r = await c.request(method, self.cfg["host"] + path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise HTTPException(504, f"printer unreachable at {self.cfg['host']}: {exc.__class__.__name__}")
        if r.status_code == 401:
            raise HTTPException(502, "PrusaLink rejected the credentials (check user 'maker' + password "
                                     "from the printer's Settings → Network menu)")
        if r.status_code == 404 and ok404:
            return r
        if r.status_code >= 400:
            raise HTTPException(502 if r.status_code >= 500 else r.status_code,
                                f"PrusaLink {method} {path} → {r.status_code}: {r.text[:300]}")
        return r

    def file_path(self, name: str) -> str:
        return f"/api/v1/files/{quote(self.cfg['storage'])}/{quote(name)}"


def _check_name(name: str) -> str:
    name = name.strip().lstrip("/")
    if not _SAFE_NAME.match(name):
        raise HTTPException(400, "filename must be a plain .gcode/.bgcode name (letters, digits, . _ - space)")
    return name


async def _status(link: _Link) -> Dict[str, Any]:
    r = await link.req("GET", "/api/v1/status")
    return r.json()


async def _require_idle(link: _Link) -> Dict[str, Any]:
    st = await _status(link)
    state = (st.get("printer") or {}).get("state", "UNKNOWN")
    if state.upper() not in _IDLE_STATES:
        raise HTTPException(409, f"printer is {state}; finish/stop the current job first")
    return st


async def _upload(link: _Link, name: str, data: bytes, print_after: bool, overwrite: bool = True):
    headers = {
        "Content-Type": "application/octet-stream",
        "Print-After-Upload": "?1" if print_after else "?0",
        "Overwrite": "?1" if overwrite else "?0",
    }
    await link.req("PUT", link.file_path(name), content=data, headers=headers, timeout=600.0)


# ── Router ──────────────────────────────────────────────────────────────────

class ConfigIn(BaseModel):
    host: Optional[str] = None
    user: Optional[str] = None
    password: Optional[str] = None
    api_key: Optional[str] = None
    storage: Optional[str] = None


class PrintIn(BaseModel):
    slice_id: Optional[str] = None     # from POST /slice
    filename: Optional[str] = None     # file already on the printer
    print_after: bool = True


class GcodeIn(BaseModel):
    macro: Optional[str] = None
    lines: List[str] = []


def build_router(deps: dict) -> APIRouter:
    router = APIRouter()
    slicer_url = os.getenv("SLICER_URL", "http://slicer:7010").rstrip("/")
    graph = deps.get("graph_db")
    audit = deps.get("audit")

    async def _audit(action: str, subject: str, detail: str = ""):
        if audit and graph:
            try:
                await audit(graph, action=f"printer.{action}", subject=subject, detail=detail)
            except Exception:
                pass

    async def _slicer(method: str, path: str, timeout: float = 30.0, **kw) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=timeout) as c:
                r = await c.request(method, slicer_url + path, **kw)
        except httpx.HTTPError as exc:
            raise HTTPException(503, f"slicer service unreachable ({exc.__class__.__name__}); "
                                     "is the `slicer` container up?")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except Exception:
                detail = r.text
            raise HTTPException(r.status_code, detail)
        return r

    # ── Knowledge / config ──────────────────────────────────────────────
    @router.get("/profile")
    async def get_profile():
        return _profile()

    @router.put("/profile")
    async def put_profile(body: Dict[str, Any]):
        _PROFILE_PATH.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        await _audit("profile", "printer_profile.json")
        return {"ok": True}

    @router.get("/config")
    async def get_config():
        cfg = _config()
        return {
            "host": cfg["host"], "user": cfg["user"], "storage": cfg["storage"],
            "password_set": bool(cfg["password"]), "api_key_set": bool(cfg["api_key"]),
            "configured": bool(cfg["host"]), "slicer_url": slicer_url,
        }

    @router.post("/config")
    async def set_config(body: ConfigIn):
        cur = _read_json(_CONFIG_PATH, {})
        cur.update({k: v for k, v in body.model_dump().items() if v is not None})
        _CONFIG_PATH.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        return await get_config()

    # ── Printer state ───────────────────────────────────────────────────
    @router.get("/status")
    async def status():
        """Printer state, temps, and current job. Never 5xx when merely
        unconfigured/offline: returns {online: false, reason} so the UI can render."""
        try:
            link = _Link(_config())
            st = await _status(link)
        except HTTPException as exc:
            return {"online": False, "reason": exc.detail}
        job = None
        if st.get("job"):
            try:
                job = (await link.req("GET", "/api/v1/job", ok404=True)).json() or None
            except Exception:
                job = st.get("job")
        return {"online": True, **st, "job_detail": job}

    @router.get("/info")
    async def info():
        link = _Link(_config())
        out: Dict[str, Any] = {}
        for key, path in (("version", "/api/version"), ("info", "/api/v1/info"),
                          ("storage", "/api/v1/storage")):
            try:
                out[key] = (await link.req("GET", path, ok404=True)).json()
            except Exception as exc:
                out[key] = {"error": str(getattr(exc, "detail", exc))}
        return out

    @router.get("/files")
    async def files(path: str = ""):
        link = _Link(_config())
        r = await link.req("GET", f"/api/v1/files/{quote(link.cfg['storage'])}/{quote(path.strip('/'))}".rstrip("/"))
        return r.json()

    @router.delete("/files/{name}")
    async def delete_file(name: str):
        link = _Link(_config())
        await link.req("DELETE", link.file_path(_check_name(name)))
        await _audit("delete", name)
        return {"ok": True}

    # ── Slicing ─────────────────────────────────────────────────────────
    @router.get("/slicer/health")
    async def slicer_health():
        return (await _slicer("GET", "/health", timeout=90)).json()

    @router.get("/presets")
    async def presets(kind: str = "print", printer: str = "MINI", q: str = ""):
        return (await _slicer("GET", "/presets", params={"kind": kind, "printer": printer, "q": q})).json()

    @router.post("/model-info")
    async def model_info(file: UploadFile = File(...)):
        data = await file.read()
        r = await _slicer("POST", "/info", timeout=300,
                          files={"file": (file.filename, data, "application/octet-stream")})
        out = r.json()
        vol = (_profile().get("printer") or {}).get("build_volume_mm") or {"x": 180, "y": 180, "z": 180}
        for m in out.get("models", []):
            size = m.get("size_mm")
            if size:
                m["fits_build_volume"] = size[0] <= vol["x"] and size[1] <= vol["y"] and size[2] <= vol["z"]
        out["build_volume_mm"] = vol
        return out

    @router.post("/slice")
    async def slice_model(
        file: UploadFile = File(...),
        printer_preset: str = Form(""),
        print_preset: str = Form(""),
        filament_preset: str = Form(""),
        user_profile: str = Form(""),
        overrides: str = Form("{}"),
        binary_gcode: Optional[bool] = Form(None),
        scale: str = Form(""),
        rotate: float = Form(0.0),
        rotate_x: float = Form(0.0),
        rotate_y: float = Form(0.0),
        copies: int = Form(1),
        scale_to_fit: bool = Form(False),
        output_name: str = Form(""),
    ):
        d = _profile().get("defaults", {})
        data = await file.read()
        form = {
            "printer": printer_preset or d.get("printer_preset", "Original Prusa MINI & MINI+"),
            "print_preset": print_preset or d.get("print_preset", "0.20mm QUALITY @MINI"),
            "filament": filament_preset or d.get("filament_preset", "Prusament PLA"),
            "user_profile": user_profile or d.get("user_profile", ""),
            "overrides": overrides or "{}",
            "binary_gcode": str(d.get("binary_gcode", True) if binary_gcode is None else binary_gcode).lower(),
            "scale": scale, "rotate": str(rotate), "rotate_x": str(rotate_x), "rotate_y": str(rotate_y),
            "copies": str(copies), "scale_to_fit": str(scale_to_fit).lower(), "output_name": output_name,
        }
        r = await _slicer("POST", "/slice", timeout=900, data=form,
                          files={"file": (file.filename, data, "application/octet-stream")})
        res = r.json()
        await _audit("slice", res.get("filename", ""), json.dumps(res.get("meta", {}))[:500])
        return res

    # ── Printing / job control ──────────────────────────────────────────
    @router.post("/print")
    async def print_job(body: PrintIn):
        """Upload a sliced result to the printer (and start it), or start a file
        that is already on the printer's USB stick."""
        link = _Link(_config())
        if body.slice_id:
            if not re.fullmatch(r"[0-9a-f]{12}", body.slice_id):
                raise HTTPException(400, "bad slice_id")
            meta = (await _slicer("GET", f"/output/{body.slice_id}/result")).json()
            name = _check_name(body.filename or meta["filename"])
            if body.print_after:
                await _require_idle(link)
            data = (await _slicer("GET", f"/output/{body.slice_id}", timeout=300)).content
            await _upload(link, name, data, body.print_after)
            await _audit("print" if body.print_after else "upload", name)
            return {"ok": True, "filename": name, "started": body.print_after, "meta": meta.get("meta")}
        if body.filename:
            name = _check_name(body.filename)
            await _require_idle(link)
            await link.req("POST", link.file_path(name))
            await _audit("print", name)
            return {"ok": True, "filename": name, "started": True}
        raise HTTPException(400, "give slice_id or filename")

    @router.post("/upload")
    async def upload_gcode(file: UploadFile = File(...), print_after: bool = Form(False)):
        link = _Link(_config())
        name = _check_name(file.filename or "")
        if print_after:
            await _require_idle(link)
        await _upload(link, name, await file.read(), print_after)
        await _audit("print" if print_after else "upload", name)
        return {"ok": True, "filename": name, "started": print_after}

    async def _job_id(link: _Link) -> int:
        st = await _status(link)
        jid = (st.get("job") or {}).get("id")
        if jid is None:
            raise HTTPException(409, "no active job")
        return jid

    @router.post("/job/pause")
    async def pause():
        link = _Link(_config())
        await link.req("PUT", f"/api/v1/job/{await _job_id(link)}/pause")
        await _audit("pause", "job")
        return {"ok": True}

    @router.post("/job/resume")
    async def resume():
        link = _Link(_config())
        await link.req("PUT", f"/api/v1/job/{await _job_id(link)}/resume")
        await _audit("resume", "job")
        return {"ok": True}

    @router.post("/job/stop")
    async def stop():
        link = _Link(_config())
        await link.req("DELETE", f"/api/v1/job/{await _job_id(link)}")
        await _audit("stop", "job")
        return {"ok": True}

    # ── Macros (gcode run as a tiny print file) ─────────────────────────
    @router.get("/macros")
    async def macros():
        return _MACROS

    @router.post("/gcode")
    async def run_gcode(body: GcodeIn):
        if body.macro:
            if body.macro not in _MACROS:
                raise HTTPException(404, f"unknown macro; have {sorted(_MACROS)}")
            lines = _MACROS[body.macro]
        else:
            lines = [l.split(";")[0].strip() for l in body.lines]
            lines = [l for l in lines if l]
        if not lines:
            raise HTTPException(400, "give macro or lines")
        if len(lines) > 200:
            raise HTTPException(400, "max 200 lines")
        prof = (_profile().get("printer") or {})
        for l in lines:  # refuse temps above the printer's limits
            m = re.match(r"^M(104|109|140|190)\b.*?\bS(\d+)", l, re.I)
            if m:
                lim = prof.get("max_bed_temp_c", 100) if m.group(1) in ("140", "190") else prof.get("max_nozzle_temp_c", 280)
                if int(m.group(2)) > lim:
                    raise HTTPException(400, f"{l!r} exceeds the {lim} °C limit in printer_profile.json")
        link = _Link(_config())
        await _require_idle(link)
        data = ("; Runi Shell macro\n" + "\n".join(lines) + "\n").encode()
        await _upload(link, _MACRO_NAME, data, print_after=True)
        await _audit("gcode", body.macro or "custom", "\n".join(lines)[:500])
        return {"ok": True, "ran": lines,
                "note": "runs as a short print job named RUNI_MACRO.gcode on the printer"}

    return router
