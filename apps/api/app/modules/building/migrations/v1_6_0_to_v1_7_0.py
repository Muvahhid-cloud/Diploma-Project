"""BuildingModel 1.6.0 → 1.7.0 (additive, richer shell roofs): openings in a pitched roof for a
gable or dormer (`roof.properties.notches`) and a dormer's derived side walls (`cheeks`).

No 1.6.0 document can contain one, so an upgrade changes only the version; geometry, materials,
properties and relationships are untouched (checked by the geometry fingerprint).
"""

import copy
from typing import Any

FROM_VERSION = "1.6.0"
TO_VERSION = "1.7.0"


def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["schema_version"] = TO_VERSION
    return out
