"""Tests for the runtime-validation helpers + `ign view validate` CLI.

The harness core (validate()) drives a real headless browser, so it is NOT
exercised here; instead the PURE logic (client_url URL resolution, verdict
classification, warnings) is tested directly, and the CLI command is tested
with validate() mocked — covering target resolution, exit codes (0 ok / 1 fail
/ 2 missing-dep), and warning surfacing without launching a browser.

Test IDs:
  - test_client_url_project / _project_page / _client_path / _url / _none_raises / _base_strip
  - test_verdict_clean_ok / _crash_fails / _login_wall_warns / _http_error_fails
  - test_warnings_quality_overlay / _console_errors / _clean_empty
  - test_validate_cmd_no_target_exits_1
  - test_validate_cmd_clean_exits_0
  - test_validate_cmd_crash_exits_1
  - test_validate_cmd_missing_playwright_exits_2
  - test_validate_cmd_quality_overlay_warns_exit_0
  - test_validate_cmd_help
"""
from __future__ import annotations

from conftest import GATEWAY_URL

import unittest
from unittest.mock import patch


def _runner():
    from typer.testing import CliRunner
    return CliRunner()


class TestClientUrl(unittest.TestCase):
    def test_client_url_project(self):
        from ignition_gen_sdk.validation.runtime import client_url
        self.assertEqual(
            client_url(GATEWAY_URL, project="Demo"),
            f"{GATEWAY_URL}/data/perspective/client/Demo",
        )

    def test_client_url_project_page(self):
        from ignition_gen_sdk.validation.runtime import client_url
        self.assertEqual(
            client_url(GATEWAY_URL, project="Demo", page="pid"),
            f"{GATEWAY_URL}/data/perspective/client/Demo/pid",
        )

    def test_client_url_client_path(self):
        from ignition_gen_sdk.validation.runtime import client_url
        self.assertEqual(
            client_url(GATEWAY_URL, client_path="/data/perspective/client/X/y"),
            f"{GATEWAY_URL}/data/perspective/client/X/y",
        )

    def test_client_url_url(self):
        from ignition_gen_sdk.validation.runtime import client_url
        # Absolute --url wins over everything.
        self.assertEqual(
            client_url(GATEWAY_URL, project="Ignored", url=f"{GATEWAY_URL}/abs"),
            f"{GATEWAY_URL}/abs",
        )

    def test_client_url_none_raises(self):
        from ignition_gen_sdk.validation.runtime import client_url
        with self.assertRaises(ValueError):
            client_url(GATEWAY_URL)

    def test_client_url_base_strip(self):
        from ignition_gen_sdk.validation.runtime import client_url
        # Trailing slash on base must not produce a double slash.
        self.assertEqual(
            client_url(f"{GATEWAY_URL}/", project="P"),
            f"{GATEWAY_URL}/data/perspective/client/P",
        )


class TestVerdict(unittest.TestCase):
    def test_verdict_clean_ok(self):
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict(
            {"http_status": 200, "login_wall": False, "component_crashes": 0,
             "quality_error_overlays": 0}
        )
        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_verdict_crash_fails(self):
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict(
            {"http_status": 200, "component_crashes": 3,
             "crashed_components": ["ia.display.icon", None]}
        )
        self.assertFalse(ok)
        self.assertTrue(any("crash" in r for r in reasons))
        self.assertTrue(any("ia.display.icon" in r for r in reasons))

    def test_verdict_login_wall_warns_but_does_not_fail(self):
        # A login wall is a WARNING, not a failure. An anonymous Perspective
        # session offers its own "Sign in" affordance, and any page that edits
        # credentials has a password box on it, so the pair is not evidence of
        # a wall -- it made every user-management page fail validation. A real
        # wall renders no view at all, which view_state_messages catches.
        from ignition_gen_sdk.validation.runtime import verdict, warnings

        payload = {"http_status": 200, "login_wall": True, "component_crashes": 0}
        ok, reasons = verdict(payload)
        self.assertTrue(ok, msg=reasons)
        self.assertTrue(any("login wall" in w for w in warnings(payload)))

    def test_verdict_http_error_fails(self):
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict({"http_status": 404, "component_crashes": 0})
        self.assertFalse(ok)
        self.assertTrue(any("404" in r for r in reasons))

    def test_verdict_quality_overlay_not_a_failure(self):
        from ignition_gen_sdk.validation.runtime import verdict
        # Bad data quality is a SIGNAL, not a view defect → still ok.
        ok, _ = verdict(
            {"http_status": 200, "component_crashes": 0, "quality_error_overlays": 12}
        )
        self.assertTrue(ok)

    def test_verdict_view_not_found_fails(self):
        # A URL the router cannot resolve renders Perspective's own placeholder
        # card: HTTP 200, zero crashes, zero overlays — used to print "OK:".
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict({
            "http_status": 200, "component_crashes": 0, "quality_error_overlays": 0,
            "view_state_messages": ["View Not Found"],
        })
        self.assertFalse(ok)
        self.assertTrue(any("did not resolve" in r for r in reasons))

    def test_verdict_benign_view_state_message_ok(self):
        # Transient/benign placeholders (e.g. "Loading...") are not failures.
        from ignition_gen_sdk.validation.runtime import verdict
        ok, _ = verdict({
            "http_status": 200, "component_crashes": 0,
            "view_state_messages": ["Loading..."],
        })
        self.assertTrue(ok)

    def test_verdict_negative_crashes_inconclusive_fails(self):
        # Harness sets -1 when the crash-boundary selector threw. An
        # inconclusive crash check must FAIL, never silently read as "clean".
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict({"http_status": 200, "component_crashes": -1})
        self.assertFalse(ok)
        self.assertTrue(any("inconclusive" in r for r in reasons))


class TestWarnings(unittest.TestCase):
    def test_warnings_quality_overlay(self):
        from ignition_gen_sdk.validation.runtime import warnings
        w = warnings({"quality_error_overlays": 12})
        self.assertTrue(any("quality" in x for x in w))

    def test_warnings_console_errors(self):
        from ignition_gen_sdk.validation.runtime import warnings
        w = warnings({"console_errors": ["boom", "bang"]})
        self.assertTrue(any("console" in x for x in w))

    def test_warnings_clean_empty(self):
        from ignition_gen_sdk.validation.runtime import warnings
        self.assertEqual(warnings({"quality_error_overlays": 0, "console_errors": []}), [])

    def test_warnings_negative_quality_detector_errored(self):
        from ignition_gen_sdk.validation.runtime import warnings
        w = warnings({"quality_error_overlays": -1})
        self.assertTrue(any("detector errored" in x for x in w))

    def test_warnings_symbol_svg_empty_named_not_fatal(self):
        # An empty ia.symbol.* svg is the IA session-settle race,
        # reported by name so it is not chased as a view defect; never a failure.
        from ignition_gen_sdk.validation.runtime import verdict, warnings
        payload = dict(_CLEAN, symbol_svg_empty=6)
        w = warnings(payload)
        self.assertTrue(any("EMPTY" in x and "not a view defect" in x for x in w))
        self.assertTrue(verdict(payload)[0])
        self.assertEqual(warnings(dict(_CLEAN, symbol_svg_empty=0)), [])


_CLEAN = {
    "url": f"{GATEWAY_URL}/data/perspective/client/Demo",
    "http_status": 200, "login_wall": False, "component_crashes": 0,
    "quality_error_overlays": 0, "crashed_components": [],
    "console_errors": [], "page_errors": [], "screenshot": "/tmp/x.png",
    "visible_text_sample": "hello",
}


class TestValidateCmd(unittest.TestCase):
    def test_validate_cmd_no_target_exits_1(self):
        from ignition_gen_sdk.cli import app
        res = _runner().invoke(app, ["view", "validate"])
        self.assertEqual(res.exit_code, 1)

    def test_validate_cmd_clean_exits_0(self):
        from ignition_gen_sdk.cli import app
        with patch("ignition_gen_sdk.validation.runtime.validate", return_value=dict(_CLEAN)):
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("OK:", res.output)

    def test_validate_cmd_crash_exits_1(self):
        from ignition_gen_sdk.cli import app
        crashed = dict(_CLEAN, component_crashes=3, crashed_components=["ia.display.icon"])
        with patch("ignition_gen_sdk.validation.runtime.validate", return_value=crashed):
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo", "--page", "pid"])
        self.assertEqual(res.exit_code, 1, res.output)
        self.assertIn("FAIL", res.output)

    def test_validate_cmd_missing_playwright_exits_2(self):
        from ignition_gen_sdk.cli import app
        from ignition_gen_sdk.validation.runtime import RuntimeValidationError
        with patch(
            "ignition_gen_sdk.validation.runtime.validate",
            side_effect=RuntimeValidationError("Playwright is required ... pip install -e '.[runtime]'"),
        ):
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo"])
        self.assertEqual(res.exit_code, 2, res.output)

    def test_validate_cmd_quality_overlay_warns_exit_0(self):
        from ignition_gen_sdk.cli import app
        noisy = dict(_CLEAN, quality_error_overlays=12)
        with patch("ignition_gen_sdk.validation.runtime.validate", return_value=noisy):
            res = _runner().invoke(app, ["view", "validate", "--client-path", "/data/perspective/client/Demo/pid"])
        self.assertEqual(res.exit_code, 0, res.output)
        # Quality overlays warn but do not fail.
        self.assertIn("WARNING", res.output)
        self.assertIn("OK:", res.output)

    def test_validate_cmd_help(self):
        from ignition_gen_sdk.cli import app
        res = _runner().invoke(app, ["view", "validate", "--help"])
        self.assertEqual(res.exit_code, 0)
        self.assertIn("--project", res.output)
        self.assertIn("--page", res.output)

    def test_validate_cmd_help_shows_runtime_extra(self):
        # Rich markup silently strips '[runtime]' from --help
        # (it parses the brackets as a style tag) unless escaped → a fresh user
        # is told to `pip install -e '.'` (no extra → no Playwright → verb fails).
        # The docstring escapes it (\\[) so help must render the literal extra.
        from ignition_gen_sdk.cli import app
        res = _runner().invoke(app, ["view", "validate", "--help"])
        self.assertIn("[runtime]", res.output)
        # And the --project/--page → --client-path shorthand the clean-room user wanted.
        self.assertIn("shorthand", res.output)


class TestSteps(unittest.TestCase):
    def test_parse_step_kinds(self):
        from ignition_gen_sdk.validation.runtime import parse_step
        self.assertEqual(parse_step("click:.row"), ("click", ".row", []))
        self.assertEqual(parse_step("click:li:nth-child(2):ctrl"), ("click", "li:nth-child(2)", ["Control"]))
        self.assertEqual(parse_step("click:.row:shift"), ("click", ".row", ["Shift"]))
        self.assertEqual(parse_step("click:.row@4,14"), ("click", ".row", [], (4.0, 14.0)))
        self.assertEqual(parse_step("click:.row@5%,50%:ctrl"), ("click", ".row", ["Control"], ("5%", "50%")))
        self.assertEqual(parse_step("click:.row:shift@2.5,3"), ("click", ".row", ["Shift"], (2.5, 3.0)))
        self.assertEqual(parse_step('click:li:nth-child(2)@0,0'), ("click", "li:nth-child(2)", [], (0.0, 0.0)))
        self.assertEqual(parse_step('click:[data-p="a[1].0"]@60,26:ctrl'),
                         ("click", '[data-p="a[1].0"]', ["Control"], (60.0, 26.0)))
        self.assertEqual(parse_step('click:[title="a@1,2"]'), ("click", '[title="a@1,2"]', []))
        self.assertEqual(parse_step('type:[data-x="a:b"] input:12:30'), ("type", '[data-x="a:b"] input', "12:30"))
        self.assertEqual(parse_step("expect-text:Motor: running"), ("expect-text", "Motor: running"))
        self.assertEqual(parse_step("shot:after-click"), ("shot", "after-click"))
        self.assertEqual(parse_step("hover:.row:hover"), ("hover", ".row:hover"))
        self.assertEqual(parse_step("press:Enter"), ("press", "Enter", ""))
        self.assertEqual(parse_step("press:Control+a:input.x"), ("press", "Control+a", "input.x"))

    def test_parse_step_rejects(self):
        from ignition_gen_sdk.validation.runtime import parse_step
        for bad in ("click", "click:", "hover:", "press:", "press::.x", "drag:.x", "type:.x", "shot:../evil", "click::ctrl", "click:@4,4", "click:@4,4:ctrl"):
            with self.assertRaises(ValueError, msg=bad):
                parse_step(bad)

    def test_verdict_fails_on_step_failure(self):
        from ignition_gen_sdk.validation.runtime import verdict
        ok, reasons = verdict(dict(_CLEAN, step_failures=["expect-text: 'x' not found"]))
        self.assertFalse(ok)
        self.assertIn("step failed", reasons[0])

    def test_run_steps_in_order_records_failures_and_shots(self):
        from unittest.mock import MagicMock

        from ignition_gen_sdk.validation.runtime import _run_steps
        page = MagicMock()
        page.inner_text.return_value = "hello world"
        page.locator.return_value.first.click.side_effect = [None, None, Exception("Timeout 15000ms\nmore")]
        failures, shots, _ = _run_steps(page, [
            ("click", ".a", ["Control"]), ("type", "input", "42"), ("expect-text", "hello"),
            ("expect-text", "absent"), ("shot", "s1"), ("hover", ".h"), ("press", "Enter", ""),
            ("press", "Tab", "input"), ("click", ".b", []),
        ], "/tmp/out", 1000)
        page.locator.return_value.first.hover.assert_called_once_with(timeout=1000)
        page.keyboard.press.assert_called_with("Enter")
        page.locator.return_value.first.press.assert_called_once_with("Tab", timeout=1000)
        self.assertEqual(shots, ["/tmp/out/s1.png"])
        self.assertEqual(failures, ["expect-text: 'absent' not found", "click:.b: Timeout 15000ms"])
        page.locator.return_value.first.click.assert_any_call(modifiers=["Control"], timeout=1000)

    def test_click_offset_px_and_percent(self):
        from unittest.mock import MagicMock

        from ignition_gen_sdk.validation.runtime import _run_steps
        page = MagicMock()
        loc = page.locator.return_value.first
        loc.bounding_box.return_value = {"x": 10, "y": 20, "width": 200, "height": 28}
        failures, _, _ = _run_steps(page, [
            ("click", ".r", [], (4.0, 14.0)), ("click", ".r", ["Shift"], ("5%", "50%")),
            ("click", ".r", [], ("100%", 2.0))], "/tmp/out", 1000)
        self.assertEqual(failures, [])
        self.assertEqual(loc.click.call_args_list[0].kwargs, {"modifiers": [], "timeout": 1000, "position": {"x": 4.0, "y": 14.0}})
        self.assertEqual(loc.click.call_args_list[1].kwargs["position"], {"x": 10.0, "y": 14.0})
        self.assertEqual(loc.click.call_args_list[1].kwargs["modifiers"], ["Shift"])
        self.assertEqual(loc.click.call_args_list[2].kwargs["position"], {"x": 200.0, "y": 2.0})

    def test_type_keys_like_a_user_so_perspective_commits(self):
        from unittest.mock import MagicMock, call

        from ignition_gen_sdk.validation.runtime import _run_steps
        page = MagicMock()
        failures, _, _ = _run_steps(page, [("type", ".ne", "42")], "/tmp/out", 1000)
        self.assertEqual(failures, [])
        page.locator.return_value.first.click.assert_called_once_with(timeout=1000)
        self.assertEqual(page.keyboard.mock_calls, [
            call.press("Control+a"), call.press("Backspace"), call.type("42"), call.press("Tab")])

    def test_parse_wait_step(self):
        from ignition_gen_sdk.validation.runtime import parse_step
        self.assertEqual(parse_step("wait:750"), ("wait", 750))
        self.assertEqual(parse_step("wait:.panel"), ("wait", ".panel", "", ""))
        self.assertEqual(parse_step("wait:li:first-child:.on"), ("wait", "li:first-child", "on", ""))
        self.assertEqual(parse_step('wait:[data-x="a:b"]:Saved'), ("wait", '[data-x="a:b"]', "", "Saved"))
        for bad in ("wait:", "wait:.a:."):
            with self.assertRaises(ValueError, msg=bad):
                parse_step(bad)

    def test_parse_pseudo_class_selectors_stay_css(self):
        from ignition_gen_sdk.validation.runtime import parse_step
        self.assertEqual(parse_step("wait:li:first-child"), ("wait", "li:first-child", "", ""))
        self.assertEqual(parse_step('wait:.x:has-text("A")'), ("wait", '.x:has-text("A")', "", ""))
        self.assertEqual(parse_step('wait:.x:has-text("A"):.on'), ("wait", '.x:has-text("A")', "on", ""))
        self.assertEqual(parse_step("wait:.a:hover .b:not(.c):Done"), ("wait", ".a:hover .b:not(.c)", "", "Done"))
        self.assertEqual(parse_step("wait:.x:visible"), ("wait", ".x:visible", "", ""))
        self.assertEqual(parse_step("wait:.x:Active"), ("wait", ".x", "", "Active"))  # capitalized = text
        self.assertEqual(parse_step("wait:.x:hovering"), ("wait", ".x", "", "hovering"))
        self.assertEqual(parse_step("time:t:li:nth-child(2)"), ("time", "t", "li:nth-child(2)", "", ""))
        self.assertEqual(parse_step('time:t:.x:has-text("A"):Saved'), ("time", "t", '.x:has-text("A")', "", "Saved"))
        self.assertEqual(parse_step("type:li:first-child input:12:30"), ("type", "li:first-child input", "12:30"))

    def test_run_steps_wait(self):
        from unittest.mock import MagicMock

        from ignition_gen_sdk.validation.runtime import _run_steps
        page = MagicMock()
        loc = page.locator.return_value
        loc.and_.return_value.first.wait_for.side_effect = Exception("Timeout")
        failures, _, _ = _run_steps(page, [
            ("wait", 250), ("wait", ".p", "", "Done"), ("wait", ".r", "on", ""),
        ], "/tmp/out", 1000)
        page.wait_for_timeout.assert_called_once_with(250)
        loc.filter.return_value.first.wait_for.assert_called_once_with(state="visible", timeout=1000)
        self.assertEqual(failures, ["wait: .r .on not matched within 1000 ms"])

    def test_parse_time_step(self):
        from ignition_gen_sdk.validation.runtime import parse_step
        self.assertEqual(parse_step("time:open:.panel"), ("time", "open", ".panel", "", ""))
        self.assertEqual(parse_step("time:sel:li:first-child:.selected"), ("time", "sel", "li:first-child", "selected", ""))
        self.assertEqual(parse_step('time:t1:[data-x="a:b"]:Saved'), ("time", "t1", '[data-x="a:b"]', "", "Saved"))
        for bad in ("time:", "time:x", "time:x:", "time:../x:.a", "time:x:.a:."):
            with self.assertRaises(ValueError, msg=bad):
                parse_step(bad)

    def test_run_steps_time_measures_and_fails_on_timeout(self):
        from unittest.mock import MagicMock

        from ignition_gen_sdk.validation.runtime import _run_steps
        page = MagicMock()
        loc = page.locator.return_value
        loc.and_.return_value.first.wait_for.side_effect = Exception("Timeout")
        failures, _, timings = _run_steps(page, [
            ("click", ".a", []), ("time", "open", ".p", "", "Done"), ("time", "sel", ".r", "on", ""),
        ], "/tmp/out", 1000)
        page.wait_for_timeout.assert_called_once_with(0)  # no settle pad before a timing
        loc.filter.assert_called_once_with(has_text="Done")
        loc.filter.return_value.first.wait_for.assert_called_once_with(state="visible", timeout=1000)
        self.assertEqual(list(timings), ["open"])
        self.assertIsInstance(timings["open"], int)
        self.assertEqual(failures, ["time:sel: .r .on not matched within 1000 ms"])

    def test_validate_cmd_prints_timings(self):
        from ignition_gen_sdk.cli import app
        with patch("ignition_gen_sdk.validation.runtime.validate",
                   return_value=dict(_CLEAN, step_timings={"open": 123})):
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo", "--step", "time:open:.p"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("open: 123 ms", res.output)
        self.assertIn('"step_timings"', res.output)

    def test_validate_cmd_bad_step_exits_1(self):
        from ignition_gen_sdk.cli import app
        res = _runner().invoke(app, ["view", "validate", "--project", "Demo", "--step", "drag:.x"])
        self.assertEqual(res.exit_code, 1, res.output)

    def test_validate_cmd_passes_parsed_steps(self):
        from ignition_gen_sdk.cli import app
        with patch("ignition_gen_sdk.validation.runtime.validate", return_value=dict(_CLEAN)) as v:
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo",
                                         "--step", "click:.a", "--step", "shot:one"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(v.call_args.kwargs["steps"], [("click", ".a", []), ("shot", "one")])
        self.assertIsNone(v.call_args.kwargs["login"])


class TestLogin(unittest.TestCase):
    def test_login_url(self):
        from ignition_gen_sdk.validation.runtime import login_url
        self.assertEqual(login_url(f"{GATEWAY_URL}/data/perspective/client/Demo/pid/x"),
                         f"{GATEWAY_URL}/data/perspective/login/Demo")
        with self.assertRaises(ValueError):
            login_url(f"{GATEWAY_URL}/web/home")

    def test_login_missing_vars_exits_1_naming_vars(self):
        import os

        from ignition_gen_sdk.cli import app
        env = {"IGNITION_API_TOKEN": "k:s", "IGNITION_VALIDATE_USER": "bob"}
        with patch.dict(os.environ, env), patch("ignition_gen_sdk.validation.runtime.validate") as v:
            os.environ.pop("IGNITION_VALIDATE_PASSWORD", None)
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo", "--login"])
        self.assertEqual(res.exit_code, 1, res.output)
        self.assertIn("IGNITION_VALIDATE_PASSWORD", res.output)
        v.assert_not_called()

    def test_login_creds_reach_validate_but_not_output(self):
        import os

        from ignition_gen_sdk.cli import app
        env = {"IGNITION_API_TOKEN": "k:s", "IGNITION_VALIDATE_USER": "bob",
               "IGNITION_VALIDATE_PASSWORD": "hunter2-secret"}
        with patch.dict(os.environ, env), \
                patch("ignition_gen_sdk.validation.runtime.validate", return_value=dict(_CLEAN)) as v:
            res = _runner().invoke(app, ["view", "validate", "--project", "Demo", "--login"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(v.call_args.kwargs["login"], ("bob", "hunter2-secret"))
        self.assertNotIn("hunter2-secret", res.output)

    def test_login_flow_fills_form_and_hides_password_on_failure(self):
        from unittest.mock import MagicMock

        from ignition_gen_sdk.validation.runtime import RuntimeValidationError, _login
        page = MagicMock()
        page.wait_for_url.side_effect = Exception("timeout")
        with self.assertRaises(RuntimeValidationError) as ctx:
            _login(page, f"{GATEWAY_URL}/data/perspective/client/Demo", "bob", "hunter2-secret", 1000)
        self.assertNotIn("hunter2-secret", str(ctx.exception))
        page.goto.assert_called_once()
        self.assertIn("/data/perspective/login/Demo", page.goto.call_args.args[0])
        filled = [c.args for c in page.fill.call_args_list]
        self.assertEqual(filled, [("input[name=username]", "bob"), ("input[name=password]", "hunter2-secret")])


if __name__ == "__main__":
    unittest.main()
