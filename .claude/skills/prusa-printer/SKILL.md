---
name: prusa-printer
description: >-
  Slice, print and control the operator's Prusa MINI 3D printer through the Runi Shell
  `printer` module (PrusaLink + a PrusaSlicer container). Use whenever a task involves 3D
  printing: "slice this STL/3MF", "print this", "will it fit on the printer", "how long /
  how much filament", "preheat / cool down / home the printer", "pause/stop the print",
  "what's the printer doing", choosing layer height / infill / supports / filament, or
  updating what Claude knows about the printer (filaments on hand, nozzle, bed sheet,
  firmware). Also for debugging the printer module or slicer container.
---

# Prusa MINI: slice and print

Everything goes through the shell backend: `http://localhost:8002/api/printer/…`
(or `:3001/api/printer/…` via nginx). Full endpoint list: `docs/kb/printer.md`.

## 0. Know the printer first

`curl -s localhost:8002/api/printer/profile`: build volume, nozzle, firmware, bed sheet,
filaments on hand, default presets, the operator's notes. Respect it. If a field you need
is `null`, ask the operator, then save the answer to `printer_profile.json` (or
`PUT /profile`) so the next chat knows it.

If `/status` says `online:false`, the stack isn't up or the printer isn't configured or
reachable. From a cloud session the LAN printer isn't reachable at all: say so.

## 1. Check the model

```bash
curl -s -F file=@part.stl localhost:8002/api/printer/model-info
```
Look at `size_mm`, `fits_build_volume`, `manifold`. If it doesn't fit, propose
rotate / scale / `scale_to_fit` / splitting. Don't silently rescale a functional part.

## 2. Slice

```bash
curl -s -F file=@part.stl \
  -F print_preset="0.20mm QUALITY @MINI" -F filament_preset="Prusament PLA" \
  -F overrides='{"fill_density":"20%","support_material":1,"support_material_auto":1}' \
  localhost:8002/api/printer/slice
```
Pick presets from the request and the profile: strength → more perimeters/infill; detail
→ 0.10/0.15 mm; speed → 0.20 SPEED/0.25 DRAFT. Overhangs >45° → supports; small footprint
or PETG/ASA warping → `brim_width`. Use a filament that's on hand. Preset names come from
`/presets?kind=print|filament&q=…`.
Report back: print time, filament g/m, layer height, infill, supports, any warnings.

## 3. Print — needs the operator's explicit OK

Starting a print, heating, or moving the printer is physical and unattended-risky. Before
`POST /print` (with `print_after:true`), `/gcode`, or `/job/stop`, get a clear yes in the
current conversation, and remind them to clear the bed and load the right filament.
An earlier general instruction does not count as approval for a new print.

```bash
curl -s -XPOST -H 'content-type: application/json' \
  -d '{"slice_id":"<id from slice>","print_after":true}' localhost:8002/api/printer/print
```
`print_after:false` just uploads it to the USB stick. `/print` refuses with 409 unless
the printer is idle.

## 4. Watch / control

- `GET /status`: state, nozzle/bed temps, `job.progress`, `time_remaining` (seconds).
- `POST /job/pause | /job/resume | /job/stop`.
- `POST /gcode {"macro":"preheat_pla"}` (home, preheat_petg, preheat_asa, cooldown,
  park, disable_motors) or `{"lines":[...]}`. This runs as a tiny print job, so only when
  idle. Temps above the profile limits are refused.

## Updating the knowledge

When the operator tells you something lasting (new filament spool, swapped nozzle,
firmware version, the right Z/temps for a material, a failed print and its cause), add
it to `printer_profile.json` (`filaments_on_hand`, `printer.*`, `notes`) and commit with
`Printer: …`. Docs/architecture changes go in `docs/kb/printer.md`.
