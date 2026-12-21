"""udt-type --backend api planning: parent-first order, override re-kinding,
duplicate detection (gateway behavior verified live 2026-12-15)."""
from __future__ import annotations

import pytest

from ignition_gen_sdk.backends import udt_type_import as uti


def nav(name, enabled=None):
    m = {"name": name, "tagType": "UdtInstance", "typeId": "Nav/" + name}
    if enabled is not None:
        m["enabled"] = enabled
    return m


BASE = {"name": "Base", "tagType": "UdtType", "tags": [nav("Popup", False), nav("Slideout", False)]}
SUB = {"name": "Sub", "tagType": "UdtType", "typeId": "Kit/Base",
    "tags": [{"name": "Slideout", "tagType": "AtomicTag", "enabled": True}]}
LEAF = {"name": "Leaf", "tagType": "UdtType", "typeId": "Kit/Sub",
    "tags": [{"name": "Popup", "tagType": "AtomicTag", "enabled": True},
        {"name": "Count", "tagType": "AtomicTag", "enabled": True}]}


def no_disk(_type_id):
    return None


def test_parent_first_regardless_of_file_order():
    out = uti.plan([LEAF, SUB, BASE], "Kit", no_disk)
    assert [t["name"] for t in out] == ["Base", "Sub", "Leaf"]


def test_bare_override_of_inherited_udt_instance_is_rekinded():
    out = {t["name"]: t for t in uti.plan([BASE, SUB, LEAF], "Kit", no_disk)}
    assert out["Sub"]["tags"] == [{"name": "Slideout", "tagType": "UdtInstance", "enabled": True}]
    # grandparent member through a parent override; a non-inherited member stays as written
    assert [m["tagType"] for m in out["Leaf"]["tags"]] == ["UdtInstance", "AtomicTag"]
    # input not mutated (the disk shape stays AtomicTag)
    assert SUB["tags"][0]["tagType"] == "AtomicTag"


def test_parent_resolved_from_disk_when_not_in_file():
    disk = {"Kit/Base": BASE}
    out = uti.plan([SUB], "Kit", disk.get)
    assert out[0]["tags"][0]["tagType"] == "UdtInstance"


def test_atomic_member_override_untouched():
    base = {"name": "Base", "tagType": "UdtType",
        "tags": [{"name": "Value", "tagType": "AtomicTag", "valueSource": "memory", "dataType": "Int4"}]}
    sub = {"name": "Sub", "tagType": "UdtType", "typeId": "Kit/Base",
        "tags": [{"name": "Value", "tagType": "AtomicTag", "value": 3}]}
    assert uti.plan([base, sub], "Kit", no_disk)[1]["tags"][0]["tagType"] == "AtomicTag"


def test_cycle_rejected():
    a = {"name": "A", "tagType": "UdtType", "typeId": "Kit/B"}
    b = {"name": "B", "tagType": "UdtType", "typeId": "Kit/A"}
    with pytest.raises(ValueError, match="cycle"):
        uti.plan([a, b], "Kit", no_disk)


def test_find_duplicates_walks_export():
    export = {"name": "Kit", "tagType": "Folder", "tags": [
        {"name": "Sub", "tags": [{"name": "Popup"}, {"name": "Popup_duplicate_1"}]},
        {"name": "Base", "tags": [{"name": "Popup"}]},
    ]}
    assert uti.find_duplicates(export) == ["Kit/Sub/Popup_duplicate_1"]
    assert uti.find_duplicates({"name": "Kit", "tags": []}) == []


def test_nested_bare_overrides_are_rekinded():
    """Overrides inside a folder, and inside an inherited UdtInstance, are re-kinded too
    (the Analog/Alarm/High/Reset shape the gateway writes to disk as AtomicTag)."""
    alarm = {"name": "Analog", "tagType": "UdtType",
        "tags": [nav("Reset"), {"name": "Active", "tagType": "AtomicTag", "valueSource": "opc"}]}
    base = {"name": "Base", "tagType": "UdtType", "tags": [
        {"name": "Alarm", "tagType": "Folder", "tags": [
            {"name": "High", "tagType": "UdtInstance", "typeId": "Alarm/Analog"},
            {"name": "Note", "tagType": "AtomicTag", "valueSource": "memory"}]}]}
    sub = {"name": "Sub", "tagType": "UdtType", "typeId": "Kit/Base", "tags": [
        {"name": "Alarm", "tagType": "Folder", "tags": [
            {"name": "High", "tagType": "AtomicTag", "enabled": True, "tags": [
                {"name": "Reset", "tagType": "AtomicTag", "enabled": False},
                {"name": "Active", "tagType": "AtomicTag", "value": 1}]},
            {"name": "Note", "tagType": "AtomicTag", "value": "x"}]}]}
    out = uti.plan([base, sub], "Kit", {"Alarm/Analog": alarm}.get)[1]
    folder = out["tags"][0]
    assert folder["tagType"] == "Folder"
    high, note = folder["tags"]
    assert high["tagType"] == "UdtInstance"
    assert [m["tagType"] for m in high["tags"]] == ["UdtInstance", "AtomicTag"]
    assert note["tagType"] == "AtomicTag"
    assert sub["tags"][0]["tags"][0]["tagType"] == "AtomicTag"  # input not mutated
