"""BuildingModel 1.4.0 → 1.5.0 (additive, layout plan families): half-turn stairs
(`stair_type: half_turn` with `dimensions.landing_depth`).

No 1.4.0 document can contain one, so an upgrade changes only the version; geometry, materials,
properties and relationships are untouched (checked by the geometry fingerprint).
"""

import copy
from typing import Any

FROM_VERSION = "1.4.0"
TO_VERSION = "1.5.0"


def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["schema_version"] = TO_VERSION
    return out
