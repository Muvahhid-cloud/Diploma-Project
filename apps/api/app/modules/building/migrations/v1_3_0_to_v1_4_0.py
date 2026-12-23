"""BuildingModel 1.3.0 → 1.4.0 (additive, plan import §6.7-6.9): the `column` and `chimney`
element types.

No 1.3.0 document can contain either, so an upgrade changes only the version; geometry,
materials, properties and relationships are untouched (checked by the geometry fingerprint).
"""

import copy
from typing import Any

FROM_VERSION = "1.3.0"
TO_VERSION = "1.4.0"


def upgrade(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["schema_version"] = TO_VERSION
    return out
