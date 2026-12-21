"""ign probe run: the throwaway view/page are ALWAYS cleaned up, the page-config
comes back byte-identical, and the output round-trips through the label."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from ignition_gen_sdk.cli import app
from ignition_gen_sdk.cli.cmd_probe import decode_output, probe_view, transform_code

PC = "com.inductiveautomation.perspective/page-config"
PC_JSON = '{\n  "pages": {\n    "/": {\n      "viewPath": "Home"\n    }\n  }\n}'


def _label(out: dict) -> str:
    return "junk IGNPROBE[" + base64.b64encode(json.dumps(out).encode()).decode() + "]IGNPROBE junk"


@pytest.fixture
def gw(tmp_path, monkeypatch):
    proj = tmp_path / "projects" / "Demo"
    (proj / PC).mkdir(parents=True)
    (proj / "project.json").write_text('{"parent": ""}')
    (proj / PC / "config.json").write_text(PC_JSON)
    (proj / PC / "resource.json").write_text('{"keep": "me"}')
    monkeypatch.setenv("IGNITION_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("IGNITION_API_TOKEN", "k:s")
    monkeypatch.setenv("IGNITION_PROJECT", "Demo")
    with patch("ignition_gen_sdk.cli.cmd_probe.ScanClient") as scan:
        yield proj, scan


def _run(tmp_path, script="return 1", **validate_kw):
    f = tmp_path / "s.py"
    f.write_text(script)
    with patch("ignition_gen_sdk.validation.runtime.validate", **validate_kw) as v:
        res = CliRunner().invoke(app, ["probe", "run", "--script", str(f), "--out", str(tmp_path / "p.png")])
    return res, v


def _assert_clean(proj: Path):
    assert not (proj / "com.inductiveautomation.perspective/views/_ignProbe").exists()
    assert (proj / PC / "config.json").read_text() == PC_JSON
    assert (proj / PC / "resource.json").read_text() == '{"keep": "me"}'


def test_transform_wraps_body_and_view_validates():
    code = transform_code("    x = 1\n    return x\n")
    assert "\t\tx = 1\n\t\treturn x" in code  # dedented, then nested under _probe
    assert probe_view("return 1").root.children[0].type == "ia.display.label"


def test_decode_output():
    assert decode_output(_label({"ok": True, "result": [1]})) == {"ok": True, "result": [1]}
    assert decode_output("nothing here") is None


def test_run_prints_log_and_result_then_cleans_up(gw, tmp_path):
    proj, scan = gw
    seen = {}

    def fake_validate(url, out, steps):
        cfg = json.loads((proj / PC / "config.json").read_text())
        seen["url"], seen["pages"] = url, cfg["pages"]
        return {"visible_text": _label({"ok": True, "result": {"a": 1}, "log": ["hi"]})}

    res, _ = _run(tmp_path, side_effect=fake_validate)
    assert res.exit_code == 0, res.output
    assert "log: hi" in res.output and '"a": 1' in res.output
    probe_url = [u for u in seen["pages"] if u != "/"][0]
    assert seen["url"].endswith("/data/perspective/client/Demo" + probe_url)
    assert "/" in seen["pages"]  # existing routes kept while probing
    _assert_clean(proj)
    assert scan.return_value.__enter__.return_value.scan_projects.call_count == 2


def test_run_cleans_up_when_render_raises(gw, tmp_path):
    proj, _ = gw
    res, _ = _run(tmp_path, side_effect=KeyError("boom"))
    assert res.exit_code != 0
    _assert_clean(proj)


def test_run_script_error_exits_1(gw, tmp_path):
    proj, _ = gw
    res, _ = _run(tmp_path, return_value={"visible_text": _label({"ok": False, "error": "Traceback: x", "log": []})})
    assert res.exit_code == 1 and "Traceback: x" in res.output
    _assert_clean(proj)


def test_child_inheriting_page_config_hosts_in_parent_renders_through_child(gw, tmp_path):
    parent, _ = gw
    child = parent.parent / "Kid"
    (child / "com.inductiveautomation.perspective").mkdir(parents=True)
    (child / "project.json").write_text('{"parent": "Demo"}')
    seen = {}

    def fake_validate(url, out, steps):
        seen["url"] = url
        seen["pages"] = json.loads((parent / PC / "config.json").read_text())["pages"]
        return {"visible_text": _label({"ok": True, "result": 1, "log": []})}

    f = tmp_path / "s.py"
    f.write_text("return 1")
    with patch("ignition_gen_sdk.validation.runtime.validate", side_effect=fake_validate):
        res = CliRunner().invoke(app, ["probe", "run", "--script", str(f), "--project", "Kid",
                                       "--out", str(tmp_path / "p.png")])
    assert res.exit_code == 0, res.output
    probe_url = [u for u in seen["pages"] if u != "/"][0]  # page mounted in the parent
    assert seen["url"].endswith("/data/perspective/client/Kid" + probe_url)  # rendered through the child
    assert not (child / PC).exists()  # the child never got a shadowing page-config
    _assert_clean(parent)


def test_page_host_walks_to_owner(tmp_path):
    from ignition_gen_sdk.cli.cmd_probe import page_host
    for name, parent in (("A", ""), ("B", "A"), ("C", "B"), ("Lone", "")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "project.json").write_text(json.dumps({"parent": parent}))
    (tmp_path / "A" / PC).mkdir(parents=True)
    (tmp_path / "A" / PC / "config.json").write_text(PC_JSON)
    assert page_host(tmp_path, "C") == "A"
    assert page_host(tmp_path, "A") == "A"
    assert page_host(tmp_path, "Lone") == "Lone"


def test_inheritable_project_renders_through_runnable_child(gw, tmp_path):
    proj, _ = gw
    (proj / "project.json").write_text('{"parent": "", "inheritable": true}')
    for name, meta in (("Child", '{"parent": "Demo"}'), ("Other", '{"parent": "X"}')):
        (proj.parent / name).mkdir()
        (proj.parent / name / "project.json").write_text(meta)
    res, v = _run(tmp_path, return_value={"visible_text": _label({"ok": True, "result": 1, "log": []})})
    assert res.exit_code == 0, res.output
    assert "/data/perspective/client/Child/_ign-probe-" in v.call_args.args[0]
    _assert_clean(proj)


def test_help_warns_it_can_write():
    res = CliRunner().invoke(app, ["probe", "run", "--help"])
    assert res.exit_code == 0 and "NOT read-only" in res.output


def test_load_view_custom_json_file_and_view_json(tmp_path):
    from ignition_gen_sdk.cli.cmd_probe import load_view_custom
    assert load_view_custom('{"catalog": {"a": 1}}') == {"catalog": {"a": 1}}
    f = tmp_path / "c.json"
    f.write_text('{"x": [1]}')
    assert load_view_custom(str(f)) == {"x": [1]}
    f.write_text('{"custom": {"cat": 2}, "params": {}, "root": {"type": "ia.container.flex"}}')
    assert load_view_custom(str(f)) == {"cat": 2}
    for bad in ("[1]", "nope.json", "{bad"):
        with pytest.raises(ValueError):
            load_view_custom(bad)


def test_view_custom_seeds_probe_view(gw, tmp_path):
    proj, _ = gw
    seen = {}

    def fake_validate(url, out, steps):
        views = proj / "com.inductiveautomation.perspective/views/_ignProbe"
        seen["custom"] = json.loads(next(views.rglob("view.json")).read_text())["custom"]
        return {"visible_text": _label({"ok": True, "result": 1, "log": []})}

    f = tmp_path / "s.py"
    f.write_text("return self.view.custom.cat")
    with patch("ignition_gen_sdk.validation.runtime.validate", side_effect=fake_validate):
        res = CliRunner().invoke(app, ["probe", "run", "--script", str(f), "--out", str(tmp_path / "p.png"),
                                       "--view-custom", '{"cat": {"k": 1}}'])
    assert res.exit_code == 0, res.output
    assert seen["custom"] == {"cat": {"k": 1}}
    _assert_clean(proj)


def test_bad_view_custom_exits_1_before_writing(gw, tmp_path):
    f = tmp_path / "s.py"
    f.write_text("return 1")
    with patch("ignition_gen_sdk.validation.runtime.validate") as v:
        res = CliRunner().invoke(app, ["probe", "run", "--script", str(f), "--view-custom", "[1]"])
    assert res.exit_code == 1
    v.assert_not_called()
