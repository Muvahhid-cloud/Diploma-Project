"""Geometry fingerprint of a BuildingModel (docs/building-model.md §8.1).

`geometry_sha256` hashes the levels and elements with all type metadata removed (`type_ref`,
`ceiling_assembly_ref`, the model's `types` / `assemblies`) and without document-level fields
(id, schema and engine versions, metadata, design record). Two models with the same fingerprint
have the same geometry, materials, properties and relationships — the golden files use it to
prove that schema upgrades and type assignment never change what is built or rendered.

K3 (1.2.0): a window's `size_class` is classification metadata (derived from its dimensions)
and is removed; appearance colors are removed only when null, so a model without appearance
intent fingerprints exactly as before while a colored model does not. 1.4.0: a roof's
`high_side` likewise (null on every non-shed roof); 1.5.0: a stair's `landing_depth` (null on
every straight stair); a window's `guard` (null on every unguarded window); a wall's
plinth band and a roof's gable material (null unless a composition asks for them); 1.6.0:
a roof's `role` (null on every roof but a roof band) and `gable_end` (null on every roof
but a hip against a wall); 1.7.0: a roof's `notches` and `cheeks` (empty and null on every roof
without a gable or dormer through it), a window's `shutter_color` (null without shutters), a
ground slab's `base` (null on the ground) and a stair's `outside` (false inside).
"""

import hashlib
import json
from typing import Any

from app.modules.building.model import BuildingModel

TYPE_METADATA_FIELDS = frozenset({"type_ref", "ceiling_assembly_ref", "size_class"})
# Optional fields that are null on every model built before they existed: removed when null
# (1.4.0: a roof's `high_side` is set on shed roofs only; 1.5.0: a stair's `landing_depth` on
# half-turn stairs only).
NULLABLE_APPEARANCE_FIELDS = frozenset(
    {
        "finish_left_color",
        "finish_right_color",
        "high_side",
        "landing_depth",
        "guard",
        "fascia_material_id",
        "plinth_height",
        "plinth_material_id",
        "gable_material_id",
        "role",
        "gable_end",
        "notches",
        "cheeks",
        "shutter_color",
        "base",
        "outside",
    }
)


def _strip(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            k: _strip(v)
            for k, v in node.items()
            if k not in TYPE_METADATA_FIELDS
            and not (k in NULLABLE_APPEARANCE_FIELDS and (v in (None, []) or v is False))
        }
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def geometry_document(model: BuildingModel) -> dict[str, Any]:
    doc = model.model_dump(mode="json", include={"levels", "elements"})
    stripped: dict[str, Any] = _strip(doc)
    return stripped


def geometry_sha256(model: BuildingModel) -> str:
    text = json.dumps(geometry_document(model), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
