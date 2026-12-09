# Your own PrusaSlicer profiles

Drop `.ini` files exported from the PrusaSlicer GUI here
(**File → Export → Export Config…**, with your printer/print/filament selected).
They are mounted read-only into the `slicer` container at `/profiles` and can be
applied on top of the vendor presets with `user_profile=<name>.ini` on
`POST /api/printer/slice`. Everything here except this README is gitignored.
