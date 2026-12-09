# 3D printer — Prusa MINI via PrusaLink

_Added 2026-12-09._ Module id `printer` (shell tab "3D Printer") + `slicer` container.

## The printer (source of truth: `shell/backend/app/modules/printer/printer_profile.json`)

Read that JSON (or `GET /api/printer/profile`) before any print job: it holds the
confirmed model/firmware, build volume, nozzle, bed sheet, filaments on hand, default
presets and the operator's notes. `null` fields are not yet confirmed: ask, then fill them in.

Known Original Prusa MINI/MINI+ facts (vendor bundle `PrusaResearch.ini` 1.11.12):
- Build volume **180 × 180 × 180 mm** (`bed_shape 0x0,180x0,180x180,0x180`); keep ~3 mm
  margin for skirt/brim. Single extruder, Bowden, 0.4 mm nozzle stock.
- Vendor printer presets: `Original Prusa MINI & MINI+` (+ `0.25/0.6/0.8 nozzle`, and
  `… Input Shaper` variants which need input-shaper firmware).
- Print presets `@MINI`: 0.05/0.07 ULTRADETAIL, 0.10 DETAIL, 0.15 QUALITY/SPEED,
  0.20 QUALITY/SPEED, 0.25 DRAFT. Default here: `0.20mm QUALITY @MINI`.
- Filaments: generic names (`Prusament PLA`, `Generic PLA`, `Generic PETG`…) and
  `… @MINI` variants. `GET /api/printer/presets?kind=filament&q=PETG` lists them.
- Gcode starts with `M862.3 P "MINI"` (firmware model check) — slice only with MINI presets.
- Vendor default is binary gcode (`.bgcode`, firmware ≥ 5.1). Older firmware: `binary_gcode=false`.

## Architecture

```
shell-backend /api/printer/*  ──HTTP──▶  printer (PrusaLink, LAN, Digest auth "maker")
        │
        └──HTTP──▶  slicer:7010 (internal)  PrusaSlicer 2.7.2 CLI, Ubuntu 24.04 apt
```

- `slicer/` — `app.py` FastAPI wrapper, `Dockerfile`, `profiles/` (user-exported
  PrusaSlicer `.ini` configs, gitignored, mounted RO at `/profiles`). The 2.7 CLI cannot
  load a system preset by name, so `app.py` flattens vendor presets (resolves `inherits`)
  into ini files and passes them with `--load` (printer → print → filament → user
  profile → overrides). Outputs kept 7 days in volume `slicer_data`.
- Connection: env `PRUSALINK_HOST/USER/PASSWORD/API_KEY` (`.env`), overridable at
  runtime via `POST /api/printer/config` → `printer_config.json` (gitignored).
  The printer's password is on its screen: Settings → Network → PrusaLink.
- PrusaLink has no raw-gcode endpoint on the MINI; `POST /gcode` uploads a tiny
  `RUNI_MACRO.gcode` and prints it. Temps above the profile's limits are refused.
- Every slice/print/pause/stop/macro writes an `AuditLog` node (`printer.*`).

## Endpoints (`/api/printer/…`)

| Method | Path | Purpose |
|---|---|---|
| GET/PUT | `/profile` | printer knowledge JSON |
| GET/POST | `/config` | PrusaLink connection (secrets write-only) |
| GET | `/status` | state, temps, job progress; `{online:false, reason}` when unreachable |
| GET | `/info` | `/api/version`, `/api/v1/info`, `/api/v1/storage` |
| GET | `/files` | USB listing · `DELETE /files/{name}` |
| GET | `/slicer/health`, `/presets?kind=print|filament|printer&q=` | slicer info / preset names |
| POST | `/model-info` (multipart `file`) | size, volume, manifold, `fits_build_volume` |
| POST | `/slice` (multipart) | `file` + `print_preset`, `filament_preset`, `printer_preset`, `user_profile`, `overrides` (JSON of PrusaSlicer keys), `binary_gcode`, `scale`, `rotate`, `rotate_x`, `rotate_y`, `copies`, `scale_to_fit`, `output_name` → `{id, filename, meta{print_time, filament_g, filament_mm, …}, model, warnings}` |
| POST | `/print` | `{slice_id, print_after}` upload a slice (and start) · `{filename}` start a file already on USB. Refuses (409) unless idle |
| POST | `/upload` | multipart gcode upload, optional `print_after` |
| POST | `/job/pause`, `/job/resume`, `/job/stop` | current job |
| GET/POST | `/macros`, `/gcode` | `{macro: home|preheat_pla|preheat_petg|preheat_asa|cooldown|park|disable_motors}` or `{lines: [...]}` |

Useful overrides keys: `fill_density` ("20%"), `fill_pattern`, `perimeters`,
`top_solid_layers`, `bottom_solid_layers`, `support_material` (1), `support_material_auto`,
`support_material_buildplate_only`, `brim_width`, `temperature`, `bed_temperature`,
`first_layer_temperature`, `first_layer_bed_temperature`, `layer_height`.

## Status / caveats

- Verified 2026-12-09 in a cloud sandbox: slicer image builds and slices MINI presets;
  the module's flow (status → slice → upload/print → pause/stop → macros) was tested
  against a mock PrusaLink. **Not yet tested against the real printer** (Digest auth,
  real state names, USB path) — first real run should be read-only (`/status`, `/info`, `/files`).
- Cloud Claude sessions can't reach the LAN printer; control only works from the
  stack on the operator's PC (or a cloud session attached to that computer).
