"""
Graph Doctor module — read-only health checks on the shared Neo4j graph.

Looks for the places where the graph stops keeping the platform's promises:
  • identity    one thing stored as several nodes (id recipes / labels disagree)
  • provenance  findings with no source, tool or date
  • schema      labels MERGEd by id without a uniqueness constraint
  • leftovers   properties older code wrote and newer code no longer reads

It never writes to the graph: every query runs in a READ_ACCESS session.
"""
from registry import ModuleManifest

from .routes  import build_router
from .service import DoctorService


def init(app, deps):
    service = DoctorService(deps)
    return build_router(service)


manifest = ModuleManifest(
    id="doctor",
    label="Graph Doctor",
    icon="🩺",
    version="0.1.0",
    prefix="/api/doctor",
    kind="native",
    description="Read-only health checks on the investigation graph: split identities, "
                "unsourced findings, missing constraints.",
    init=init,
)
