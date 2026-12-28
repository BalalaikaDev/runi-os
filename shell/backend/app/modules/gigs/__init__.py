from registry import ModuleManifest
from .routes  import build_router


def init(app, deps):
    return build_router(deps)


manifest = ModuleManifest(
    id="gigs",
    label="Client Pipeline",
    icon="💼",
    version="2.0.0",
    prefix="/api/gigs",
    kind="native",
    description="Find, rank and follow up Power BI / Excel automation clients.",
    init=init,
)
