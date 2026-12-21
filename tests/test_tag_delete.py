"""Tests for DiskBackend.delete_tag + ign tag delete CLI.

All tests are self-contained using tmp_path / tempfile — no dependency on
existing gateway files. Tests mirror test_view_delete.py structure.

Test IDs:
  - test_delete_tag_removes_dir
  - test_delete_tag_nonexistent_raises
  - test_delete_cmd_dry_run
  - test_delete_cmd_missing_path_exits_1
  - test_delete_cmd_layer_guard_rejects_traversal
  - test_delete_cmd_help
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def _runner():
    from typer.testing import CliRunner
    return CliRunner()


def _settings_with_root(root: Path):
    """Build a Settings whose ignition_data_root is a temp directory."""
    with patch.dict(os.environ, {"IGNITION_API_TOKEN": "test:dummy-for-delete-tests"}, clear=False):
        from ignition_gen_sdk.config import Settings
        return Settings(ignition_data_root=root)


def _write_dummy_tag_def(root: Path, provider: str, path: str) -> Path:
    """Write a minimal tag-definition dir so delete_tag has something to find."""
    tag_def_root = root / "config" / "resources" / "core" / "ignition" / "tag-definition"
    dest = tag_def_root / provider
    for seg in path.split("/"):
        if seg:
            dest = dest / seg
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "tags.json").write_text(json.dumps({"name": "root", "tagType": "Provider", "tags": []}))
    (dest / "unary-resource.json").write_text(json.dumps({"scope": "G", "version": 1, "files": ["tags.json"]}))
    return dest


class TestDeleteTagRemovesDir(unittest.TestCase):
    """delete_tag removes the tag-definition directory from disk."""

    def test_delete_tag_removes_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings_with_root(root)
            from ignition_gen_sdk.backends.disk_backend import DiskBackend
            backend = DiskBackend(settings)

            # Write a real tag definition then delete it
            from ignition_gen_sdk.models.tags.enums.tag_type import TagType
            from ignition_gen_sdk.models.tags.tag import Tag
            tag = Tag(name="TestFolder", tagType=TagType.FOLDER)
            dest = backend.write_tags("default", "Smoke/TestDeleteDir", [tag])
            self.assertTrue(dest.is_dir(), "write_tags should have created the directory")

            backend.delete_tag("default", "Smoke/TestDeleteDir")
            self.assertFalse(dest.exists(), "delete_tag should have removed the directory")


class TestDeleteTagNonexistentRaises(unittest.TestCase):
    """delete_tag raises TagNotFoundError on a path that does not exist."""

    def test_delete_tag_nonexistent_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings_with_root(root)
            from ignition_gen_sdk.backends.disk_backend import DiskBackend, TagNotFoundError
            backend = DiskBackend(settings)
            with self.assertRaises((TagNotFoundError, FileNotFoundError)):
                backend.delete_tag("default", "Does/NotExist")


class TestDeleteCmdDryRun(unittest.TestCase):
    """CLI --dry-run prints target path and does NOT remove anything."""

    def test_delete_cmd_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = _write_dummy_tag_def(root, "default", "Smoke/DryRunTest")
            self.assertTrue(dest.is_dir(), "Setup: tag-def dir should exist")
            try:
                from ignition_gen_sdk.cli import app
                result = _runner().invoke(
                    app,
                    ["tag", "delete",
                     "--provider", "default",
                     "--path", "Smoke/DryRunTest",
                     "--dry-run",
                     "--no-scan"],
                )
                self.assertEqual(result.exit_code, 0, msg=result.output)
                self.assertIn("Smoke/DryRunTest", result.output,
                              "dry-run output should mention the target path")
                self.assertIn("Would delete", result.output,
                              "dry-run output should say 'Would delete'")
                self.assertTrue(dest.is_dir(),
                                "dry-run must not remove the directory")
            finally:
                import shutil
                if dest.exists():
                    shutil.rmtree(dest)


class TestDeleteCmdMissingPathExits1(unittest.TestCase):
    """CLI with a path that does not exist exits code 1 with 'not found' in output."""

    def test_delete_cmd_missing_path_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ,
                            {"IGNITION_API_TOKEN": "test:dummy-for-delete-tests",
                             "IGNITION_DATA_DIR": str(root)},
                            clear=False):
                from ignition_gen_sdk.cli import app
                result = _runner().invoke(
                    app,
                    ["tag", "delete",
                     "--provider", "default",
                     "--path", "Does/NotExist/AtAll",
                     "--no-scan"],
                )
            self.assertEqual(result.exit_code, 1, msg=result.output)
            combined = (result.output or "") + (getattr(result, "stderr", "") or "")
            self.assertTrue(
                "not found" in combined.lower() or "does not exist" in combined.lower(),
                f"Expected 'not found' in output. Got: {combined!r}"
            )


class TestDeleteCmdLayerGuardRejectsTraversal(unittest.TestCase):
    """CLI layer guard: path traversal segments raise ValueError, exit 1."""

    def test_delete_cmd_layer_guard_rejects_traversal(self):
        with tempfile.TemporaryDirectory():
            # Use dry-run so no Settings/IO needed — the layer guard fires in _encode_segment
            from ignition_gen_sdk.cli import app
            result = _runner().invoke(
                app,
                ["tag", "delete",
                 "--provider", "default",
                 "--path", "../etc/passwd",
                 "--dry-run",
                 "--no-scan"],
            )
            self.assertEqual(result.exit_code, 1, msg=result.output)
            combined = (result.output or "") + (getattr(result, "stderr", "") or "")
            self.assertTrue(
                "invalid" in combined.lower()
                or "traversal" in combined.lower()
                or "forbidden" in combined.lower()
                or "error" in combined.lower(),
                f"Expected error message about invalid path. Got: {combined!r}"
            )


class TestDeleteCmdHelp(unittest.TestCase):
    """ign tag delete --help exits 0 and mentions 'delete'."""

    def test_delete_cmd_help(self):
        from ignition_gen_sdk.cli import app
        result = _runner().invoke(app, ["tag", "delete", "--help"])
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertIn("delete", result.output.lower())
        # Should mention --provider and --path
        self.assertIn("provider", result.output.lower())
        self.assertIn("path", result.output.lower())


class TestDeleteCmdDryRunKindType(unittest.TestCase):
    """CLI --kind type --dry-run targets tag-type-definition, not tag-definition."""

    def test_delete_cmd_dry_run_kind_type(self):
        from ignition_gen_sdk.cli import app
        result = _runner().invoke(
            app,
            ["tag", "delete",
             "--provider", "default",
             "--path", "Reports",
             "--kind", "type",
             "--dry-run",
             "--no-scan"],
        )
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertIn("tag-type-definition/default/Reports", result.output)
        self.assertNotIn("tag-definition/default/Reports", result.output)


def _write_dummy_udt_type_def(root: Path, provider: str, path: str) -> Path:
    """Write a minimal tag-type-definition dir so delete_udt_type has something to find."""
    type_def_root = root / "config" / "resources" / "core" / "ignition" / "tag-type-definition"
    dest = type_def_root / provider
    for seg in path.split("/"):
        if seg:
            dest = dest / seg
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "udts.json").write_text(
        json.dumps([{"name": "Dummy", "tagType": "UdtType", "typeId": "_Global", "tags": []}])
    )
    (dest / "unary-resource.json").write_text(json.dumps({"scope": "G", "version": 1, "files": ["udts.json"]}))
    return dest


class TestDeleteUdtType(unittest.TestCase):
    """DiskBackend.delete_udt_type removes a tag-type-definition dir; raises when absent."""

    def test_delete_udt_type_removes_dir_and_raises_for_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = _settings_with_root(root)
            from ignition_gen_sdk.backends.disk_backend import DiskBackend, TagNotFoundError
            backend = DiskBackend(settings)

            dest = _write_dummy_udt_type_def(root, "default", "Smoke/TestDeleteUdtType")
            self.assertTrue(dest.is_dir(), "Setup: tag-type-definition dir should exist")

            backend.delete_udt_type("default", "Smoke/TestDeleteUdtType")
            self.assertFalse(dest.exists(), "delete_udt_type should have removed the directory")

            with self.assertRaises((TagNotFoundError, FileNotFoundError)):
                backend.delete_udt_type("default", "Does/NotExist")


def _write_folder(root: Path, tags: list, udts: list | None = None) -> Path:
    """A SCADA/Area folder holding tags.json (+ udts.json) and its sidecar."""
    dest = root / "config" / "resources" / "core" / "ignition" / "tag-definition" / "SCADA" / "Area"
    dest.mkdir(parents=True)
    (dest / "tags.json").write_text(json.dumps(tags))
    files = ["tags.json"]
    if udts is not None:
        (dest / "udts.json").write_text(json.dumps(udts))
        files.append("udts.json")
    (dest / "unary-resource.json").write_text(json.dumps({"scope": "G", "version": 1, "files": files}))
    return dest


def _atomic(name: str) -> dict:
    return {"name": name, "tagType": "AtomicTag", "valueSource": "memory"}


def _run_name_delete(root: Path, *args):
    with patch.dict(os.environ,
                    {"IGNITION_API_TOKEN": "test:dummy-for-delete-tests",
                     "IGNITION_DATA_DIR": str(root)},
                    clear=False):
        from ignition_gen_sdk.cli import app
        return _runner().invoke(
            app, ["tag", "delete", "--provider", "SCADA", "--path", "Area", "--no-scan", *args]
        )


class TestDeleteByName(unittest.TestCase):
    """ign tag delete --name drops matching entries and keeps siblings."""

    def test_single_name_keeps_siblings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = _write_folder(root, [_atomic("Keep"), _atomic("Gone"), _atomic("Also")])
            r = _run_name_delete(root, "--name", "gone")  # case-insensitive
            self.assertEqual(r.exit_code, 0, msg=r.output)
            self.assertIn("Deleted: Area/Gone", r.output)
            names = [t["name"] for t in json.loads((dest / "tags.json").read_text())]
            self.assertEqual(names, ["Keep", "Also"])

    def test_wildcard_spans_both_files_and_empties_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = _write_folder(
                root,
                [_atomic("Pump 1 Speed"), _atomic("Level")],
                [{"name": "Pump 1", "tagType": "UdtInstance", "typeId": "Motor"}],
            )
            r = _run_name_delete(root, "--name", "Pump*")
            self.assertEqual(r.exit_code, 0, msg=r.output)
            self.assertFalse((dest / "udts.json").exists())
            self.assertEqual([t["name"] for t in json.loads((dest / "tags.json").read_text())], ["Level"])
            self.assertEqual(json.loads((dest / "unary-resource.json").read_text())["files"], ["tags.json"])

    def test_star_leaves_dataless_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = _write_folder(root, [_atomic("A"), _atomic("B")])
            r = _run_name_delete(root, "--name", "*")
            self.assertEqual(r.exit_code, 0, msg=r.output)
            self.assertTrue(dest.is_dir())
            self.assertEqual(sorted(p.name for p in dest.iterdir()), ["unary-resource.json"])
            self.assertEqual(json.loads((dest / "unary-resource.json").read_text())["files"], [])

    def test_dry_run_and_no_match_write_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dest = _write_folder(root, [_atomic("A"), _atomic("B")])
            before = (dest / "tags.json").read_text()
            r = _run_name_delete(root, "--name", "A", "--dry-run")
            self.assertEqual(r.exit_code, 0, msg=r.output)
            self.assertIn("Would delete: Area/A", r.output)
            r = _run_name_delete(root, "--name", "Z*")
            self.assertEqual(r.exit_code, 1, msg=r.output)
            self.assertEqual((dest / "tags.json").read_text(), before)


class TestDeleteLive(unittest.TestCase):
    """--backend api: system.tag.deleteTags through a probe (mocked here)."""

    def _invoke(self, *args, result=None, ok=True):
        from ignition_gen_sdk.cli import app
        out = {"ok": ok, "result": result, "log": [], "error": "Traceback: boom"}
        with patch.dict(os.environ, {"IGNITION_API_TOKEN": "k:s"}), \
                patch("ignition_gen_sdk.cli.cmd_probe.run_probe", return_value=out) as rp:
            res = _runner().invoke(app, ["tag", "delete", "--backend", "api", *args])
        return res, rp

    def test_root_and_script(self):
        from ignition_gen_sdk.cli.cmd_tag import live_delete_script, live_tag_root
        self.assertEqual(live_tag_root("SCADA", "/A/B/", "instance"), "[SCADA]A/B")
        self.assertEqual(live_tag_root("SCADA", "UserDefined", "type"), "[SCADA]_types_/UserDefined")
        code = live_delete_script("[p]x'y", ["A*"], False)
        self.assertNotIn("x'y", code)  # inputs travel base64-encoded
        self.assertIn("system.tag.deleteTags(paths)", code)

    def test_deletes_and_reports(self):
        res, rp = self._invoke("--provider", "SCADA", "--path", "Scratch", "--kind", "type",
                               result={"paths": ["[SCADA]_types_/Scratch"], "good": [True], "quality": ["Good"]})
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("Deleted: [SCADA]_types_/Scratch", res.output)

    def test_type_path_takes_types_prefix_too(self):
        from ignition_gen_sdk.cli.cmd_tag import types_relative
        self.assertEqual(types_relative("_types_/A/B"), "A/B")
        self.assertEqual(types_relative("/A/_types_/"), "A/_types_")
        from ignition_gen_sdk.cli import app
        for path in ("Scratch", "_types_/Scratch"):
            res = _runner().invoke(app, ["tag", "delete", "--provider", "SCADA", "--path", path,
                                         "--kind", "type", "--dry-run"])
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertIn("tag-type-definition/SCADA/Scratch/", res.output)

    def test_bad_quality_exits_1(self):
        res, _ = self._invoke("--provider", "p", "--path", "A", "--name", "x*",
                              result={"paths": ["[p]A/x1"], "good": [False], "quality": ["Bad_NotFound"]})
        self.assertEqual(res.exit_code, 1)
        self.assertIn("FAILED: [p]A/x1 (Bad_NotFound)", res.output)

    def test_nothing_matched_exits_1(self):
        res, _ = self._invoke("--provider", "p", "--path", "A", result={"paths": []})
        self.assertEqual(res.exit_code, 1)

    def test_dry_run_lists(self):
        res, rp = self._invoke("--provider", "p", "--path", "A", "--dry-run", result={"paths": ["[p]A"]})
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("Would delete: [p]A", res.output)
        self.assertIn("'dryRun'", rp.call_args.args[1])

    def test_script_error_exits_1(self):
        res, _ = self._invoke("--provider", "p", "--path", "A", ok=False)
        self.assertEqual(res.exit_code, 1)

    def test_refuses_provider_root(self):
        res, rp = self._invoke("--provider", "p", "--path", "/")
        self.assertEqual(res.exit_code, 1)
        rp.assert_not_called()


class TestCleanupMarker(unittest.TestCase):
    """ign tag cleanup-marker removes ONLY a bare empty marker."""

    MARKER = {"scope": "G", "version": 1, "restricted": False, "overridable": True,
              "files": [], "attributes": {"config": {}}}

    def _folder(self, root: Path, marker: dict, extra: str | None = None) -> Path:
        d = root / "config/resources/core/ignition/tag-type-definition/SCADA/UserDefined"
        d.mkdir(parents=True)
        (d / "unary-resource.json").write_text(json.dumps(marker, indent=2))
        if extra == "Example":
            (d / extra).mkdir()
        elif extra:
            (d / extra).write_text("[]")
        return d

    def _run(self, root: Path, *args):
        from ignition_gen_sdk.cli import app
        env = {"IGNITION_API_TOKEN": "k:s", "IGNITION_DATA_DIR": str(root)}
        with patch.dict(os.environ, env), patch("ignition_gen_sdk.cli.cmd_tag.ScanClient") as scan:
            res = _runner().invoke(app, ["tag", "cleanup-marker", "--provider", "SCADA", "--path", "UserDefined", *args])
        return res, scan

    def test_removes_marker_keeps_subfolder_and_scans(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(Path(tmp), self.MARKER, extra="Example")
            res, scan = self._run(Path(tmp))
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertFalse((d / "unary-resource.json").exists())
            self.assertTrue((d / "Example").is_dir())
            scan.return_value.__enter__.return_value.scan_config.assert_called_once()

    def test_empty_folder_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(Path(tmp), self.MARKER)
            res, _ = self._run(Path(tmp))
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertFalse(d.exists())

    def test_dry_run_keeps_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self._folder(Path(tmp), self.MARKER)
            res, scan = self._run(Path(tmp), "--dry-run")
            self.assertEqual(res.exit_code, 0, res.output)
            self.assertIn("Would delete", res.output)
            self.assertTrue((d / "unary-resource.json").exists())
            scan.assert_not_called()

    def test_refuses_non_empty_marker_and_data_files(self):
        for marker, extra in ((dict(self.MARKER, files=["udts.json"]), None),
                              (self.MARKER, "udts.json"),
                              (dict(self.MARKER, attributes={"config": {"x": 1}}), None)):
            with tempfile.TemporaryDirectory() as tmp:
                d = self._folder(Path(tmp), marker, extra=extra)
                res, _ = self._run(Path(tmp))
                self.assertEqual(res.exit_code, 1, (marker, extra, res.output))
                self.assertTrue((d / "unary-resource.json").exists())

    def test_missing_marker_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            res, _ = self._run(Path(tmp))
            self.assertEqual(res.exit_code, 1)
