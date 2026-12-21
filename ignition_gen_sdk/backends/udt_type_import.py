"""UDT type writes through the gateway's tags/import edit path.

A disk write plus ``/scan/config`` cannot change a loaded type chain: members
added to (or moved up into) a parent never reach the child types and their
instances live, and deleting and re-adding the children fails with "Node id
... already exists and is not a folder" until a gateway restart.
``tags/import`` runs the same edit path as the Designer and applies it live.

Gateway behavior this module plans around (verified 2026-12-15):

* Importing a parent that gained a member a child already defines renames
  the child's copy to ``<name>_duplicate_<n>``. Importing the child with its
  intended (override-only) body afterwards removes the copy, so types are sent
  parent first, each with the ``Overwrite`` policy.
* In an import body, an override of an inherited UdtInstance member must say
  ``"tagType": "UdtInstance"``. ``AtomicTag`` is dropped silently, although the
  gateway itself writes the override to disk as ``AtomicTag`` (the shape
  ``udts.json`` and the models use), so overrides are rewritten on the way out,
  including ones nested in folders and inside inherited UdtInstance members.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from typing import Any

DUPLICATE_MARK = "_duplicate_"
POLICY = "Overwrite"


def order_parent_first(types: list[dict], folder: str) -> list[dict]:
    """Types ordered so every type comes after its parent when both are in ``types``."""
    by_key = {f"{folder}/{t['name']}" if folder else t["name"]: t for t in types}
    out: list[dict] = []
    seen: set[str] = set()

    def visit(key: str, stack: tuple[str, ...] = ()) -> None:
        if key in seen:
            return
        if key in stack:
            raise ValueError(f"UDT typeId cycle: {' -> '.join(stack + (key,))}")
        parent = by_key[key].get("typeId")
        if parent in by_key:
            visit(parent, stack + (key,))
        seen.add(key)
        out.append(by_key[key])

    for key in by_key:
        visit(key)
    return out


def _is_bare_override(member: dict) -> bool:
    """An inherited-member override: no kind-defining keys of its own."""
    return (
        member.get("tagType") == "AtomicTag"
        and not any(k in member for k in ("typeId", "valueSource", "dataType"))
    )


def _members(t: dict | None) -> dict[str, dict]:
    return {m.get("name"): m for m in (t or {}).get("tags") or [] if isinstance(m, dict)}


def inherited_members(
    type_id: str | None, lookup: Callable[[str], dict | None], path: tuple[str, ...] = ()
) -> dict[str, dict]:
    """Every member a type inherits (inside folder ``path``): its ancestors' members,
    nearest ancestor winning."""
    chain: list[dict] = []
    seen: set[str] = set()
    while type_id and type_id not in seen:
        seen.add(type_id)
        parent = lookup(type_id)
        if parent is None:
            break
        chain.append(parent)
        type_id = parent.get("typeId")
    out: dict[str, dict] = {}
    for t in reversed(chain):
        for folder in path:
            t = _members(t).get(folder)
        for name, m in _members(t).items():
            if name in out and _is_bare_override(m):
                continue  # an override does not change the member's kind
            out[name] = m
    return out


def to_import_shape(t: dict, lookup: Callable[[str], dict | None]) -> dict:
    """``t`` with bare overrides of inherited UdtInstance members re-kinded for import."""
    t = copy.deepcopy(t)
    _rekind(t.get("tags") or [], t.get("typeId"), (), lookup)
    return t


def _rekind(
    members: list, type_id: str | None, path: tuple[str, ...], lookup: Callable[[str], dict | None]
) -> None:
    """Re-kind bare overrides in ``members``, recursing into folders and UdtInstances."""
    inherited = inherited_members(type_id, lookup, path)
    for m in members:
        base = inherited.get(m.get("name")) or {}
        if base.get("tagType") == "UdtInstance" and _is_bare_override(m):
            m["tagType"] = "UdtInstance"
        if not m.get("tags"):
            continue
        instance_of = m.get("typeId") or base.get("typeId")
        if m["tagType"] == "UdtInstance" and instance_of:
            _rekind(m["tags"], instance_of, (), lookup)
        elif m["tagType"] == "Folder":
            _rekind(m["tags"], type_id, path + (m["name"],), lookup)


def plan(types: list[dict], folder: str, lookup: Callable[[str], dict | None]) -> list[dict]:
    """The import bodies (one type each), parent first, in import shape.

    ``lookup(typeId)`` returns a type definition by its ``_types_``-relative
    path; types in ``types`` take precedence over whatever it finds.
    """
    in_file = {f"{folder}/{t['name']}" if folder else t["name"]: t for t in types}

    def resolve(type_id: str) -> dict | None:
        return in_file.get(type_id) or lookup(type_id)

    return [to_import_shape(t, resolve) for t in order_parent_first(types, folder)]


def find_duplicates(node: Any, path: str = "") -> list[str]:
    """Paths of every ``*_duplicate_<n>`` tag anywhere under an export node."""
    found: list[str] = []
    if isinstance(node, dict):
        name = str(node.get("name", ""))
        here = f"{path}/{name}" if path and name else (name or path)
        if DUPLICATE_MARK in name:
            found.append(here)
        for child in node.get("tags") or []:
            found.extend(find_duplicates(child, here))
    elif isinstance(node, list):
        for child in node:
            found.extend(find_duplicates(child, path))
    return found


def iter_bodies(bodies: Iterable[dict]) -> Iterable[dict]:
    """The tags/import body for each planned type."""
    for t in bodies:
        yield {"tags": [t]}
