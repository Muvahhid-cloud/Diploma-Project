"""BuildingModel 1.5.0 → 1.6.0 (additive, S1 shell): roof bands (`roof.properties.role:
band`, a skirt roof hung on the walls) and hip roofs with one gable end against a wall
(`gable_end`).

No 1.5.0 document can contain one, so an upgrade changes only the version; geometry, materials,
properties and relationships are untouched (checked by the geometry fingerprint).
"""

import copy
from typing import Any

FROM_VERSION = "1.5.0"
TO_VERSION = "1.6.0"


def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["schema_version"] = TO_VERSION
    return out
