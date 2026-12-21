"""ViewDiskSerializer — emits view.json content (flat, no envelope).

Mirrors the udt_disk.py pattern (flat model_dump pass-through), NOT
the tag_disk.py pattern (which wraps in 'usr' envelope — tag-specific).

``exclude_none=True`` strips Pydantic FIELDS whose value is
None — it does NOT strip nested dict entries with None values. So
``View.params={"TankNo": None}`` correctly serializes to JSON ``null``.
That is intentional for declared properties (a param/custom key must
exist even with no value), but NOT for ``position``/``props.style``, where the
Designer deletes unset keys on save — see _NULL_STRIPPED_SUBTREES.
"""
from __future__ import annotations

from typing import Any

from ..models.views.view import View


# Subtrees the Designer strips nulls from on save. A null INSIDE position or
# props.style is an unset layout or style value: the Designer deletes the key
# outright, so emitting it produces a phantom diff on every round-trip.
# Everywhere else a null is kept. That includes the rest of props: the Designer
# saves component-schema nulls there (ia.chart.xy series column width/height,
# axis grid minDistance, ia.display.* desiredHigh/value), and dropping them
# changes the component's defaults. Declared custom/params nulls stay too.
_NULL_STRIPPED_SUBTREES = ("position", "props.style")


def _drop_nulls(node: Any) -> Any:
    """Recursively drop dict entries whose value is None."""
    if isinstance(node, dict):
        return {k: _drop_nulls(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [_drop_nulls(v) for v in node]
    return node


def _sorted_keys(node: Any) -> Any:
    """Recursive ASCII key sort — Designer/gateway serialize view.json with
    all object keys sorted (verified across Designer-written views). Keeps
    ign writes git-diff-minimal against Designer-saved files.

    Doubles as the null-strip pass for `position` and `props.style`, for the
    same diff-minimal reason (see _NULL_STRIPPED_SUBTREES)."""
    if isinstance(node, dict):
        out = {}
        for k in sorted(node):
            v = _sorted_keys(node[k])
            if k == "position":
                v = _drop_nulls(v)
            elif k == "props" and isinstance(v, dict) and "style" in v:
                v = dict(v, style=_drop_nulls(v["style"]))
            out[k] = v
        return out
    if isinstance(node, list):
        return [_sorted_keys(v) for v in node]
    return node


def view_to_disk(view: View) -> dict:
    """Produce the full view.json content (model emit, Designer key order)."""
    return _sorted_keys(view.model_dump(exclude_none=True, mode="json"))
