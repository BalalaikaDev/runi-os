"""3D printer module + slicer container. Never touches a real printer: only
read-only endpoints and a slice of a generated 20 mm cube."""
import struct

import pytest

from conftest import SHELL_API, get_json


def _cube_stl(size: float = 20.0) -> bytes:
    v = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]
    f = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
         (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    out = bytearray(b"\0" * 80 + struct.pack("<I", len(f)))
    for tri in f:
        out += struct.pack("<3f", 0, 0, 0)
        for i in tri:
            out += struct.pack("<3f", *(c * size for c in v[i]))
        out += b"\0\0"
    return bytes(out)


def test_printer_profile(client):
    d = get_json(client, SHELL_API, "/api/printer/profile")
    vol = d["printer"]["build_volume_mm"]
    assert vol["x"] > 0 and vol["z"] > 0
    assert d["defaults"]["print_preset"]


def test_printer_status_never_5xx(client):
    # Offline/unconfigured printers must report {online: false}, not error.
    d = get_json(client, SHELL_API, "/api/printer/status")
    assert isinstance(d.get("online"), bool), d


def test_slicer_presets(client):
    d = get_json(client, SHELL_API, "/api/printer/presets", params={"kind": "print"})
    assert any("@MINI" in p for p in d["presets"]), d


@pytest.mark.slow
def test_slice_cube(client):
    r = client.post(SHELL_API + "/api/printer/slice", timeout=300,
                    files={"file": ("cube.stl", _cube_stl(), "application/octet-stream")},
                    data={"binary_gcode": "false"})
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert d["filename"].endswith(".gcode")
    assert d["meta"].get("printer_model") == "MINI"
    assert float(d["meta"]["filament_g"]) > 0
