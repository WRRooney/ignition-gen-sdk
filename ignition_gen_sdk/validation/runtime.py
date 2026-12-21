"""Perspective RUNTIME validation (Playwright + system Chrome).

Drives a real headless browser against the gateway's Perspective client so a
view can be checked for RUNTIME render — the gap that made "open it in Designer"
a human-only gate. Captures: HTTP reachability, browser console/page
errors, Perspective component-error-boundary crashes (real bugs) vs
ia_qualityOverlay--error overlays (bad bound-data quality = a data signal),
login-wall detection, and a screenshot.

This module is the package home for the harness that began as
``scripts/perspective_validate.py`` (now a thin wrapper). It powers
``ign view validate``.

Playwright is an OPTIONAL dependency (``pip install -e '.[runtime]'`` +
``playwright install chrome``); the import is lazy so the rest of ign stays
usable without it. A missing dependency raises :class:`RuntimeValidationError`
with the install hint, never an opaque ImportError.
"""
from __future__ import annotations

import re

DEFAULT_BASE = "http://localhost:8088"


def default_base() -> str:
    """Gateway base URL from ``Settings().ignition_base_url`` (env/.env).

    Falls back to :data:`DEFAULT_BASE` when Settings cannot load (e.g. no API
    token configured) — the runtime harness is read-only and needs no token.
    """
    try:
        from ..config import Settings

        return Settings().ignition_base_url  # type: ignore[call-arg]
    except Exception:  # noqa: BLE001 - any Settings failure means "use default"
        return DEFAULT_BASE

# Real Perspective error DOM (verified live):
#   .component-error-boundary  — a component CRASHED (React error boundary). A BUG.
#   .ia_qualityOverlay--error  — bound DATA has bad/error quality. A data signal,
#                                not necessarily a view defect.
# (The old guess-y selectors .component-error/.view-error never matched — they
# produced a false "0 overlays" while the screenshot showed errors.)
_CRASH_SELECTOR = ".component-error-boundary"
_QUALITY_ERROR_SELECTOR = ".ia_qualityOverlay--error"
# Perspective replaces an unresolvable view with its own placeholder card
# ("View Not Found" / "No view configured for this page") and still serves
# HTTP 200 with zero crashes — so a bad ROUTE used to validate as OK (T-nav
# blind spot: a 5-segment URL against a 2-segment mount printed "OK:").
_VIEW_STATE_SELECTOR = ".ia_viewStateDisplay__primaryMessage"
# An IA symbol (ia.symbol.valve seen, 8.3.8) that never received its SVG layers:
# a normally sized component whose <svg> is empty and still visibility:hidden.
# Happens when the symbol requests its layers while the session is settling
# (cold session ~80%, warm ~30%); not a view defect.
_SYMBOL_EMPTY_JS = (
    "() => [...document.querySelectorAll('[data-component^=\"ia.symbol.\"] svg')]"
    ".filter(s => s.querySelectorAll('path,rect,polygon,circle').length === 0).length"
)
_VIEW_STATE_FAILURES = ("not found", "no view configured")

# Matched against the page's VISIBLE TEXT, never against page.content(): the
# Perspective client bundle ships the strings "username" and "password" inside
# its own JavaScript, so scanning the raw HTML reported a login wall on every
# healthy page and failed the whole validation with it.
_LOGIN_MARKERS = ("sign in", "log in to")
_EULA_LABELS = ("AGREE & CLOSE", "Agree & Close", "AGREE")


class RuntimeValidationError(Exception):
    """Raised when the runtime harness cannot run (e.g. Playwright not installed)."""


def client_url(
    base: str | None = None,
    *,
    project: str | None = None,
    page: str | None = None,
    client_path: str | None = None,
    url: str | None = None,
) -> str:
    """Resolve a Perspective client URL from one of three target forms (pure).

    Precedence: ``url`` (absolute) > ``client_path`` (path under base) >
    ``project`` (+ optional ``page``) → ``/data/perspective/client/<project>[/<page>]``.

    Raises :class:`ValueError` if no target is given (so the CLI can surface a
    clean message instead of rendering the gateway's default landing page).
    ``base`` defaults to :func:`default_base` (Settings/env) when omitted.
    """
    base = (base or default_base()).rstrip("/")
    if url:
        return url
    if client_path:
        return base + ("" if client_path.startswith("/") else "/") + client_path
    if project:
        path = f"/data/perspective/client/{project}"
        if page:
            path += "/" + page.lstrip("/")
        return base + path
    raise ValueError(
        "no validation target — pass one of --url, --client-path, or --project (+ optional --page)."
    )


def _is_view_state_failure(message: str) -> bool:
    """True when a Perspective view-state placeholder means the view did NOT render (pure)."""
    text = (message or "").strip().lower()
    return any(marker in text for marker in _VIEW_STATE_FAILURES)


def verdict(result: dict) -> tuple[bool, list[str]]:
    """Classify a :func:`validate` result into (ok, reasons) (pure).

    A view FAILS validation (ok=False) on a real defect: a component crash
    (error boundary), a view-state placeholder, or an HTTP error. Bad data QUALITY
    overlays are reported as a non-fatal WARNING (a data signal, not a view
    defect — they may reflect a tag's live quality, not the view). An HTTP
    status >= 400 also fails. A NEGATIVE crash count (the harness set -1 because
    the crash-boundary selector threw) is treated as a FAILURE, not a pass — an
    inconclusive crash check must never read as "clean" (the silent false
    negative this guard exists to prevent).
    """
    reasons: list[str] = []
    status = result.get("http_status")
    if status is not None and status >= 400:
        reasons.append(f"http_status={status}")
    # PRESENT-and-None means the probe threw; ABSENT means a caller built the
    # result dict without that key at all, which is not evidence of anything.
    states = result.get("view_state_messages", [])
    if "view_state_messages" in result and states is None:
        reasons.append(
            "view-state probe errored (inconclusive — could not read the "
            "view-state placeholder; treat as not-validated)"
        )
        states = []
    msgs = [m for m in states if _is_view_state_failure(m)]
    if msgs:
        reasons.append(
            "Perspective rendered a view-state placeholder instead of the view "
            f"({'; '.join(sorted(set(msgs)))}) — the route or view path did not resolve"
        )
    crashes = result.get("component_crashes", 0)
    if isinstance(crashes, int) and crashes < 0:
        reasons.append(
            "crash detector errored (inconclusive — could not count "
            "component-error boundaries; treat as not-validated)"
        )
    elif isinstance(crashes, int) and crashes > 0:
        comps = result.get("crashed_components") or []
        detail = f" ({', '.join(c for c in comps if c)})" if any(comps) else ""
        reasons.append(f"{crashes} component crash(es){detail}")
    reasons.extend(f"step failed: {f}" for f in result.get("step_failures") or [])
    return (len(reasons) == 0, reasons)


def warnings(result: dict) -> list[str]:
    """Non-fatal signals worth surfacing (pure) — distinct from :func:`verdict` failures."""
    out: list[str] = []
    q = result.get("quality_error_overlays", 0)
    if isinstance(q, int) and q < 0:
        out.append("quality-overlay detector errored (could not count .ia_qualityOverlay--error)")
    elif isinstance(q, int) and q > 0:
        out.append(
            f"{q} data-quality error overlay(s) — bound tag(s) report bad quality "
            f"(a DATA signal, not necessarily a view defect)"
        )
    ce = result.get("console_errors") or []
    if ce:
        out.append(f"{len(ce)} browser console error(s)")
    se = result.get("symbol_svg_empty", 0)
    if isinstance(se, int) and se > 0:
        out.append(
            f"{se} IA symbol(s) rendered EMPTY (ia.symbol.* svg with no shapes) — the "
            f"8.3 symbol-library race on a settling session, not a view defect; the same "
            f"view renders on a warm session (memory reference-ia-symbol-valve-cold-session)"
        )
    if result.get("login_wall"):
        # A WARNING, never a failure. An anonymous Perspective session offers a
        # "Sign in" affordance of its own, and any page that edits credentials
        # has a password box on it, so the pair is not evidence of a wall. A
        # real one renders no view at all, which view_state_messages catches
        # unambiguously.
        out.append(
            "possible login wall (a password field and sign-in text are both "
            "present) — check the screenshot if the view looks empty"
        )
    return out


_MODIFIERS = {"ctrl": "Control", "shift": "Shift"}
_SHOT_NAME_RE = r"[A-Za-z0-9._-]{1,64}"
# '@<x>,<y>' at the end of a click selector: px (or %) from the element's top-left.
_OFFSET_RE = re.compile(r"@(\d+(?:\.\d+)?%?),(\d+(?:\.\d+)?%?)$")


# A ':' followed by one of these (lowercase, then end / '(' / another css token)
# continues the selector, so it never starts a qualifier or text.
_PSEUDO_RE = re.compile(
    r"(?:active|any-link|checked|default|defined|disabled|empty|enabled|first-child|first-of-type"
    r"|focus|focus-visible|focus-within|hover|in-range|indeterminate|invalid|last-child|last-of-type"
    r"|link|only-child|only-of-type|optional|out-of-range|placeholder-shown|read-only|read-write"
    r"|required|root|scope|target|valid|visited|visible|has|is|not|where|lang|dir|nth-child"
    r"|nth-last-child|nth-of-type|nth-last-of-type|has-text|text|text-is|text-matches"
    r"|left-of|right-of|above|below|near)(?=$|[(:.\[#\s>+~,])")


def _top_colons(rest: str) -> list[int]:
    """Indexes of every ':' outside brackets, parens and quotes (pure)."""
    out, depth, quote = [], 0, ""
    for i, ch in enumerate(rest):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in "[(":
            depth += 1
        elif ch in "])":
            depth -= 1
        elif ch == ":" and depth == 0:
            out.append(i)
    return out


def _split_css(rest: str) -> tuple[str, str]:
    """Split ``<css>:<text>`` at the first top-level ':', so attribute
    selectors may hold colons (pure)."""
    colons = [i for i in _top_colons(rest) if not _PSEUDO_RE.match(rest, i + 1)]
    if not colons:
        raise ValueError(f"step needs '<css>:<text>', got {rest!r}")
    return rest[:colons[0]], rest[colons[0] + 1:]


def parse_step(spec: str) -> tuple:
    """Parse one ``--step`` spec into a tuple (pure). Raises ValueError.

    ``click:<css>[:ctrl|shift]`` -> ("click", css, modifiers)
    ``click:<css>@<x>,<y>[:ctrl|shift]`` -> ("click", css, modifiers, (x, y))  click that
                                    point of the first match: px from its top-left, or
                                    '5%' of its width/height (str); ':ctrl@x,y' also works
    ``type:<css>:<text>``        -> ("type", css, text)  click, select all, key text, Tab
    ``expect-text:<text>``       -> ("expect-text", text)
    ``shot:<name>``              -> ("shot", name)
    ``hover:<css>``              -> ("hover", css)
    ``press:<key>[:<css>]``      -> ("press", key, css or "")  key per Playwright, e.g. Enter, Control+a
    ``time:<label>:<css>[:<q>]`` -> ("time", label, css, cls, text)  q = ``.<class>`` or text;
                                    the LAST top-level ':' not followed by a lowercase
                                    pseudo-class name (_PSEUDO_RE) starts q, so
                                    li:first-child and .x:has-text("A") stay css
    ``wait:<css>[:<q>]``         -> ("wait", css, cls, text)  until visible (q as for time);
                                    timeout is a failure
    ``wait:<ms>``                -> ("wait", ms)  fixed pause
    """
    import re

    kind, sep, rest = spec.partition(":")
    if not sep or not rest:
        raise ValueError(f"bad --step {spec!r}: expected '<kind>:<arg>'")
    if kind == "click":
        css, mods, pos = rest, [], None
        for _ in range(2):  # '@x,y:ctrl' or ':ctrl@x,y'
            if pos is None and (m := _OFFSET_RE.search(css)):
                css, pos = css[: m.start()], tuple(v if v.endswith("%") else float(v) for v in m.groups())
            for name, key in _MODIFIERS.items():
                if not mods and css.endswith(":" + name):
                    css, mods = css[: -len(name) - 1], [key]
        if not css:
            raise ValueError(f"bad --step {spec!r}: empty selector")
        return ("click", css, mods) if pos is None else ("click", css, mods, pos)
    if kind == "type":
        css, text = _split_css(rest)
        if not css:
            raise ValueError(f"bad --step {spec!r}: empty selector")
        return ("type", css, text)
    if kind == "expect-text":
        return ("expect-text", rest)
    if kind == "shot":
        if not re.fullmatch(_SHOT_NAME_RE, rest):
            raise ValueError(f"bad --step {spec!r}: shot name must be 1-64 of A-Z a-z 0-9 . _ -")
        return ("shot", rest)
    if kind == "hover":
        return ("hover", rest)
    if kind == "press":
        key, _, css = rest.partition(":")
        if not key:
            raise ValueError(f"bad --step {spec!r}: empty key")
        return ("press", key, css)
    if kind == "time":
        label, _, rest = rest.partition(":")
        if not re.fullmatch(_SHOT_NAME_RE, label):
            raise ValueError(f"bad --step {spec!r}: time label must be 1-64 of A-Z a-z 0-9 . _ -")
        return ("time", label, *_match_spec(spec, rest, "time:<label>:"))
    if kind == "wait":
        if rest.isdigit():
            return ("wait", int(rest))
        return ("wait", *_match_spec(spec, rest, "wait:"))
    raise ValueError(
        f"bad --step {spec!r}: kind must be click, type, hover, press, expect-text, shot, time or wait")


def _match_spec(spec: str, rest: str, head: str) -> tuple[str, str, str]:
    """``<css>[:.<class>|:<text>]`` -> (css, cls, text); the LAST top-level ':'
    not followed by a pseudo-class (_PSEUDO_RE) starts the qualifier (pure). Raises ValueError."""
    colons = [i for i in _top_colons(rest) if not _PSEUDO_RE.match(rest, i + 1)]
    css, q = (rest[:colons[-1]], rest[colons[-1] + 1:]) if colons else (rest, "")
    if not css or (q.startswith(".") and len(q) == 1):
        raise ValueError(f"bad --step {spec!r}: expected '{head}<css>[:.<class>|:<text>]'")
    return css, q[1:] if q.startswith(".") else "", "" if q.startswith(".") else q


def _click_position(loc, pos: tuple, timeout_ms: int) -> dict:
    """Playwright position for a parsed offset; '%' values scale by the box."""
    if any(isinstance(v, str) for v in pos):
        loc.wait_for(state="visible", timeout=timeout_ms)
        box = loc.bounding_box() or {"width": 0, "height": 0}
    xy = [float(v[:-1]) / 100 * box[d] if isinstance(v, str) else v
          for v, d in zip(pos, ("width", "height"))]
    return {"x": xy[0], "y": xy[1]}


def _wait_match(page, css: str, cls: str, text: str, timeout_ms: int) -> str:
    """Wait until css (and the class / text) is visible; '' or what failed."""
    loc = page.locator(css)
    if cls:
        loc = loc.and_(page.locator(f".{cls}"))
    if text:
        loc = loc.filter(has_text=text)
    try:
        loc.first.wait_for(state="visible", timeout=timeout_ms)
        return ""
    except Exception:  # noqa: BLE001 - Playwright timeout
        want = f"{css}" + (f" .{cls}" if cls else "") + (f" {text!r}" if text else "")
        return f"{want} not matched within {timeout_ms} ms"


def _run_steps(page, steps: list[tuple], shot_dir: str, timeout_ms: int) -> tuple[list[str], list[str], dict]:
    """Run parsed steps in order. Returns (failures, screenshots, timings).
    A failed step is recorded and the rest still run, so one bad selector
    does not hide the others. A ``time`` step measures from the end of the
    previous action (click/type/hover/press; else the start of the steps)
    until its locator is visible; timings maps label -> ms."""
    import os
    import time

    failures: list[str] = []
    shots: list[str] = []
    timings: dict[str, int] = {}
    mark = time.monotonic()
    for i, step in enumerate(steps):
        kind = step[0]
        # The 500 ms settle after an action would pad a timing; skip it when one follows.
        settle = 0 if i + 1 < len(steps) and steps[i + 1][0] == "time" else 500
        try:
            if kind == "click":
                loc = page.locator(step[1]).first
                kw = {"position": _click_position(loc, step[3], timeout_ms)} if len(step) > 3 else {}
                loc.click(modifiers=step[2], timeout=timeout_ms, **kw)
                mark = time.monotonic()
                page.wait_for_timeout(settle)  # Perspective round-trip
            elif kind == "type":
                # Do what a user does: Perspective fields commit on a real blur, and a
                # numeric entry field is a readonly input until clicked. fill()+blur()
                # leaves the prop unchanged, so click, select all, key the text, Tab.
                page.locator(step[1]).first.click(timeout=timeout_ms)
                page.keyboard.press("Control+a")
                page.keyboard.press("Backspace")
                page.keyboard.type(step[2])
                page.keyboard.press("Tab")
                mark = time.monotonic()
                page.wait_for_timeout(settle)
            elif kind == "hover":
                page.locator(step[1]).first.hover(timeout=timeout_ms)
                mark = time.monotonic()
                page.wait_for_timeout(settle)
            elif kind == "press":
                if step[2]:
                    page.locator(step[2]).first.press(step[1], timeout=timeout_ms)
                else:
                    page.keyboard.press(step[1])  # whatever has focus
                mark = time.monotonic()
                page.wait_for_timeout(settle)
            elif kind == "time":
                miss = _wait_match(page, *step[2:], timeout_ms)
                if miss:
                    failures.append(f"time:{step[1]}: {miss}")
                else:
                    timings[step[1]] = round((time.monotonic() - mark) * 1000)
            elif kind == "wait":
                if len(step) == 2:
                    page.wait_for_timeout(step[1])
                elif miss := _wait_match(page, *step[1:], timeout_ms):
                    failures.append(f"wait: {miss}")
            elif kind == "expect-text":
                if not _wait_for_text(page, step[1], timeout_ms):
                    failures.append(f"expect-text: {step[1]!r} not found")
            elif kind == "shot":
                path = os.path.join(shot_dir, f"{step[1]}.png")
                page.screenshot(path=path, full_page=True)
                shots.append(path)
        except Exception as e:  # noqa: BLE001 - a Playwright timeout/selector error is a step failure
            failures.append(f"{kind}:{step[1]}: {str(e).splitlines()[0] if str(e) else type(e).__name__}")
    return failures, shots, timings


def _wait_for_text(page, text: str, timeout_ms: int) -> bool:
    """Poll the visible text until ``text`` appears or the timeout passes."""
    for _ in range(max(1, timeout_ms // 500)):
        try:
            if text in page.inner_text("body"):
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)
    return False


def login_url(target_url: str) -> str:
    """The Perspective login route for a client URL (pure).

    ``<base>/data/perspective/client/<project>[/...]`` ->
    ``<base>/data/perspective/login/<project>``; the gateway redirects that to
    its IdP form and back to the client once signed in.
    """
    from urllib.parse import urlsplit

    parts = urlsplit(target_url)
    marker = "/data/perspective/client/"
    if marker not in parts.path:
        raise ValueError(f"--login needs a Perspective client URL, got {target_url!r}")
    project = parts.path.split(marker, 1)[1].split("/", 1)[0]
    if not project:
        raise ValueError(f"--login: no project in {target_url!r}")
    return f"{parts.scheme}://{parts.netloc}/data/perspective/login/{project}"


def _login(page, target_url: str, user: str, password: str, timeout_ms: int) -> None:
    """Sign in through the gateway IdP form (username, CONTINUE, password,
    CONTINUE). Credentials are never put in an error message."""
    page.goto(login_url(target_url), wait_until="networkidle", timeout=timeout_ms)
    page.fill("input[name=username]", user, timeout=timeout_ms)
    page.get_by_text("CONTINUE", exact=True).click(timeout=timeout_ms)
    page.locator("input[name=password]").wait_for(state="visible", timeout=timeout_ms)
    page.fill("input[name=password]", password, timeout=timeout_ms)
    page.get_by_text("CONTINUE", exact=True).click(timeout=timeout_ms)
    try:
        page.wait_for_url(lambda u: "/idp/" not in u, timeout=timeout_ms)
    except Exception:
        raise RuntimeValidationError(
            "--login: still on the IdP form after submitting; check "
            "IGNITION_VALIDATE_USER / IGNITION_VALIDATE_PASSWORD."
        ) from None


def validate(
    target_url: str,
    out_png: str = "/tmp/perspective.png",
    *,
    timeout_ms: int = 30000,
    hydrate_ms: int = 3000,
    connect_timeout_ms: int = 15000,
    steps: list[tuple] | None = None,
    login: tuple[str, str] | None = None,
) -> dict:
    """Render ``target_url`` in headless Chrome and report runtime health.

    Returns a dict with: url, http_status, console_errors, page_errors,
    eula_dismissed, login_wall, component_crashes, quality_error_overlays,
    crashed_components, visible_text_sample, visible_text, screenshot, and
    with ``steps`` (see :func:`parse_step`): step_failures, step_screenshots, step_timings.

    ``login`` = (user, password): sign in through the IdP form first.

    Raises :class:`RuntimeValidationError` if Playwright is not installed.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:  # optional dep not installed
        raise RuntimeValidationError(
            "Playwright is required for runtime validation but is not installed. "
            "Install it with: pip install -e '.[runtime]' && playwright install chrome"
        ) from e

    result: dict = {"url": target_url, "console_errors": [], "page_errors": []}
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1400, "height": 900})
        page.on(
            "console",
            lambda m: result["console_errors"].append(m.text) if m.type == "error" else None,
        )
        page.on("pageerror", lambda e: result["page_errors"].append(str(e)))
        if login:
            _login(page, target_url, login[0], login[1], timeout_ms)
        resp = page.goto(target_url, wait_until="networkidle", timeout=timeout_ms)
        result["http_status"] = resp.status if resp else None
        page.wait_for_timeout(hydrate_ms)
        # Dismiss the Maker "Personal Use Only" EULA modal (overlays every Maker
        # client load and would otherwise occlude the view).
        result["eula_dismissed"] = False
        for label in _EULA_LABELS:
            try:
                btn = page.get_by_text(label, exact=False).first
                if btn.count() > 0:
                    btn.click(timeout=2000)
                    result["eula_dismissed"] = True
                    break
            except Exception:
                pass
        # Wait (briefly) for the Perspective session to report CONNECTED
        # ("Connected: <gateway>" appears once the WebSocket session establishes;
        # note a "No Connection to Gateway" string can co-exist as a default/
        # status element, so detect the POSITIVE "connected:" signal). NOTE
        # even a connected headless session does NOT fire view onStartup
        # — onStartup-driven view.custom.* (nav menu, KPI tiles) never populate
        # headlessly. So `connected` is informational; it does NOT imply
        # onStartup ran. Verify onStartup-driven views in a real browser.
        result["connected"] = False
        for _ in range(max(1, int(connect_timeout_ms / 500))):
            try:
                txt = page.inner_text("body").lower()
            except Exception:
                txt = ""
            if "connected:" in txt:
                result["connected"] = True
                break
            page.wait_for_timeout(500)
        # Let bindings settle.
        page.wait_for_timeout(hydrate_ms)
        if steps:
            import os

            result["step_failures"], result["step_screenshots"], result["step_timings"] = _run_steps(
                page, steps, os.path.dirname(os.path.abspath(out_png)), connect_timeout_ms)
        try:
            visible = page.inner_text("body").lower()
        except Exception:
            visible = ""
        # A real login wall also puts a password box on the page; requiring
        # both keeps a view that merely says "Sign in to continue" in a label
        # from being read as one.
        try:
            password_box = page.locator("input[type=password]").count()
        except Exception:
            password_box = 0
        # Reported, never fatal. An anonymous Perspective session legitimately
        # offers a "Sign in" affordance, and any page that EDITS credentials
        # has a password box on it, so the two together are not evidence of a
        # wall. A real one shows up as an absent view or a view-state message,
        # which are checked separately and are unambiguous.
        result["login_wall"] = bool(password_box) and any(
            m in visible for m in _LOGIN_MARKERS)
        try:
            result["component_crashes"] = page.locator(_CRASH_SELECTOR).count()
        except Exception:
            result["component_crashes"] = -1
        try:
            result["quality_error_overlays"] = page.locator(_QUALITY_ERROR_SELECTOR).count()
        except Exception:
            result["quality_error_overlays"] = -1
        try:
            result["view_state_messages"] = [
                t.strip() for t in page.locator(_VIEW_STATE_SELECTOR).all_inner_texts() if t.strip()
            ]
        except Exception:
            # None, not [] — an empty list means "checked, nothing wrong",
            # which would print OK: for a page that may have rendered a "View
            # Not Found" placeholder. The crash and quality probes above use -1
            # for the same reason, and verdict() already fails on those.
            result["view_state_messages"] = None
        try:
            result["crashed_components"] = sorted(set(page.eval_on_selector_all(
                _CRASH_SELECTOR,
                "els => els.map(e => e.getAttribute('data-component'))",
            )))
        except Exception:
            result["crashed_components"] = []
        try:
            result["visible_text"] = page.inner_text("body")
        except Exception:
            result["visible_text"] = ""
        result["visible_text_sample"] = result["visible_text"][:400]
        # IA symbol race (ia.symbol.valve, 8.3.8): a symbol that requested its
        # SVG layers while the session was still settling keeps an EMPTY,
        # visibility:hidden <svg> forever. Not a view defect -- the same view
        # renders on a warm session -- so it is reported by name, not folded
        # into the verdict. See memory reference-ia-symbol-valve-cold-session.
        try:
            result["symbol_svg_empty"] = page.evaluate(_SYMBOL_EMPTY_JS)
        except Exception:
            result["symbol_svg_empty"] = -1
        page.screenshot(path=out_png, full_page=True)
        result["screenshot"] = out_png
        browser.close()
    return result
