from registry import ModuleManifest
from .routes  import build_router


def init(app, deps):
    return build_router(deps)


manifest = ModuleManifest(
    id="printer",
    label="3D Printer",
    icon="🖨️",
    version="1.0.0",
    prefix="/api/printer",
    kind="native",
    description="Prusa MINI+ via PrusaLink: status, slicing (PrusaSlicer), upload & print, job control.",
    init=init,
)
