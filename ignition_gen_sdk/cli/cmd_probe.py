"""ign probe — run a Jython snippet in GATEWAY scope and print what it returns.

There is no REST endpoint that executes a script, so the probe borrows a
Perspective session: it writes a throwaway view whose label carries an
expression binding with a SCRIPT TRANSFORM (transforms run on the gateway,
and unlike view onStartup they fire in a headless session), mounts the view on
a throwaway page, renders it headless (``ign view validate`` internals), reads
the base64 result off the label, and ALWAYS removes the view and restores the
page-config in a ``finally`` — then scans.

NOT read-only: the snippet is arbitrary gateway-scope code and can write tags,
databases, files. It is a probe tool for questions like "what does
system.tag.browse return here", not a sandbox.
"""
from __future__ import annotations

import base64
import json
import re
import textwrap
import time
import uuid
from pathlib import Path
from typing import Annotated

import typer

from ..backends._fs_utils import _atomic_write
from ..backends.api_client import AuthMissingError
from ..backends.project_disk import ProjectDiskBackend, ProjectNotFoundError
from ..backends.scan_client import ScanClient, ScanWarning
from ..config import DEFAULT_STATE_DIR, Settings
from ..models.views.view import View
from ._errors import render_error

probe_app = typer.Typer(help="Run a gateway-scope Jython snippet through a throwaway view (CAN WRITE).")

_OPEN, _CLOSE = "IGNPROBE[", "]IGNPROBE"
_ATTEMPTS, _RETRY_S = 4, 3  # ponytail: fixed retry budget for route registration
_OUT_RE = re.compile(re.escape(_OPEN) + r"([A-Za-z0-9+/=]+)" + re.escape(_CLOSE))


def transform_code(script: str) -> str:
    """Script-transform body wrapping ``script`` as a function body (pure).

    The snippet may ``return`` a value and call ``log(...)``; both come back
    JSON-encoded (unicode() fallback for Java objects), base64 between
    sentinels so label whitespace handling cannot corrupt it.
    """
    body = textwrap.dedent(script).strip("\n").splitlines() or ["pass"]
    lines = [
        "import base64, traceback",
        "_lines = []",
        "def log(*args):",
        "\t_lines.append(u' '.join([unicode(a) for a in args]))",
        "def _probe():",
        *["\t" + line for line in body],
        "try:",
        "\t_out = {'ok': True, 'result': _probe()}",
        "except:",
        "\t_out = {'ok': False, 'error': traceback.format_exc()}",
        "_out['log'] = _lines",
        "try:",
        "\t_text = system.util.jsonEncode(_out)",
        "except:",
        "\t_out['result'] = unicode(_out.get('result'))",
        "\t_text = system.util.jsonEncode(_out)",
        f"return '{_OPEN}' + base64.b64encode(_text.encode('utf-8')) + '{_CLOSE}'",
    ]
    return "\n".join("\t" + line for line in lines)


def probe_view(script: str, custom: dict | None = None) -> View:
    """The throwaway view: one label whose text binding runs the snippet (pure).

    ``custom`` seeds view.custom, so the snippet can read ``self.view.custom.X``
    (e.g. catalogs a library function expects)."""
    return View.model_validate({
        "custom": custom or {}, "params": {}, "props": {},
        "root": {
            "type": "ia.container.flex", "meta": {"name": "root"},
            "props": {"direction": "column"},
            "children": [{
                "type": "ia.display.label", "meta": {"name": "Out"},
                "position": {"basis": "auto"}, "props": {"text": ""},
                "propConfig": {"props.text": {"binding": {
                    "type": "expr", "config": {"expression": "1"},
                    "transforms": [{"type": "script", "code": transform_code(script)}],
                }}},
            }],
        },
    })


def decode_output(visible_text: str) -> dict | None:
    """The probe's {ok, result|error, log} dict from the page text, or None (pure)."""
    m = _OUT_RE.search(visible_text or "")
    return json.loads(base64.b64decode(m.group(1)).decode("utf-8")) if m else None


_PC = "com.inductiveautomation.perspective/page-config/config.json"


def _meta(p: Path) -> dict:
    return json.loads((p / "project.json").read_text(encoding="utf-8")) if (p / "project.json").is_file() else {}


def page_host(projects_root: Path, project: str) -> str:
    """The project whose page-config serves ``project``'s routes: itself, or the
    nearest ancestor owning one (an inheriting child project); the project
    itself when no project in the chain owns one (pure apart from reads)."""
    p, seen = project, set()
    while p and p not in seen:
        if (projects_root / p / _PC).is_file():
            return p
        seen.add(p)
        p = _meta(projects_root / p).get("parent") or ""
    return project


def run_project(projects_root: Path, project: str) -> str:
    """The project whose client renders the probe: ``project`` itself, or for
    an INHERITABLE (not runnable) project, a runnable child that inherits its
    page-config (no own page-config). ValueError when there is none."""
    if not _meta(projects_root / project).get("inheritable"):
        return project
    children = sorted(
        p.name for p in projects_root.iterdir()
        if (p / "project.json").is_file()
        and _meta(p).get("parent") == project and not _meta(p).get("inheritable")
        and not (p / _PC).is_file()
    )
    if not children:
        raise ValueError(
            f"{project!r} is inheritable (not runnable) and has no runnable child that "
            f"inherits its pages; pass a runnable --project.")
    return children[0]


def _scan(settings: Settings) -> None:
    try:
        with ScanClient(settings) as scan_client:
            scan_client.scan_projects()
    except ScanWarning as e:
        typer.echo(f"WARNING: gateway scan failed: {e}", err=True)


class ProbeError(Exception):
    """A probe that could not run or produced no output; ``code`` is the exit code."""

    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


def load_view_custom(spec: str) -> dict:
    """``--view-custom``: inline JSON object, or a file holding one; a view.json
    file contributes its ``custom`` block (pure apart from the read). ValueError."""
    path = Path(spec)
    text = path.read_text(encoding="utf-8") if not spec.lstrip().startswith("{") and path.is_file() else spec
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"--view-custom is neither a JSON object nor a readable file: {e}") from None
    if isinstance(data, dict) and "root" in data and isinstance(data.get("custom"), dict):
        data = data["custom"]  # a whole view.json
    if not isinstance(data, dict):
        raise ValueError("--view-custom must be a JSON object")
    return data


def run_probe(settings: Settings, script: str, project: str | None = None,
              out: Path = DEFAULT_STATE_DIR / "probe.png", custom: dict | None = None) -> dict:
    """Run ``script`` through a throwaway view; return its {ok, result|error, log}.

    ALWAYS deletes the view, restores the page-config byte-identical, and scans.
    Raises ProbeError (or ValueError for a bad project)."""
    from ..validation.runtime import RuntimeValidationError, client_url, validate

    view = probe_view(script, custom)
    project = project or settings.ignition_default_project
    backend = ProjectDiskBackend(settings)
    try:
        root = backend._project_page_config_dir(project, create=False).parents[2]
        client_project = run_project(root, project)
        # A child that inherits its page-config must not get one of its
        # own: it would shadow every inherited route. Host the view + page in the
        # ancestor that owns the page-config; the child's client still renders it.
        project = page_host(root, project)
        pc_dir = backend._project_page_config_dir(project, create=False)
        page_config = backend.read_page_config(project)
    except ProjectNotFoundError as e:
        raise ProbeError(str(e)) from None
    # raw bytes, so the restore is byte-identical (no git churn in the gateway repo)
    saved = {n: (pc_dir / n).read_bytes() for n in ("config.json", "resource.json") if (pc_dir / n).is_file()}

    token = uuid.uuid4().hex[:8]
    view_path, url = f"_ignProbe/p{token}", f"/_ign-probe-{token}"
    out.parent.mkdir(parents=True, exist_ok=True)
    result = None
    try:
        backend.write_view(project, view_path, view)
        backend.write_page_config(project, page_config.with_page(url, view_path))
        _scan(settings)
        target = client_url(settings.ignition_base_url, project=client_project, page=url)
        # the scan returns before the route registers (slower through an
        # inheriting child): re-render while Perspective says "View Not Found"
        for attempt in range(_ATTEMPTS):
            result = validate(target, str(out), steps=[("expect-text", _CLOSE)])
            if decode_output(result.get("visible_text", "")) is not None or not any(
                    "not found" in m.lower() for m in result.get("view_state_messages") or []):
                break
            time.sleep(_RETRY_S)
    except RuntimeValidationError as e:
        raise ProbeError(str(e), code=2) from None
    finally:
        try:
            backend.delete_view(project, view_path)
        except Exception as e:  # noqa: BLE001 - report, keep restoring
            typer.echo(f"WARNING: could not delete probe view {view_path}: {e}", err=True)
        if saved:
            for name, data in saved.items():
                _atomic_write(pc_dir / name, data.decode("utf-8"))
        elif (pc_dir / "config.json").is_file():
            backend.delete_page_config(project)
        _scan(settings)

    output = decode_output(result.get("visible_text", "")) if result else None
    if output is None:
        raise ProbeError(
            f"no probe output on the page (screenshot: {out}). The transform may have failed "
            f"to compile; check `ign logs --min-level ERROR`.")
    return output


@probe_app.command("run")
def run_cmd(
    script: Annotated[
        Path, typer.Option("--script", help="Jython file: a function BODY (may `return` and call `log(...)`).")
    ],
    project: Annotated[
        str | None,
        typer.Option("--project", help="Project that hosts the throwaway view + page "
                     "(default IGNITION_PROJECT). A child that inherits its page-config "
                     "hosts the probe in the ancestor that owns it and renders "
                     "through the child. An inheritable project renders through a runnable child."),
    ] = None,
    out: Annotated[
        Path, typer.Option("--out", help="Screenshot output path.")
    ] = DEFAULT_STATE_DIR / "probe.png",
    view_custom: Annotated[
        str | None,
        typer.Option("--view-custom", help="Seed the probe view's view.custom: a JSON object, a file "
                     "holding one, or a view.json file (its custom block). The snippet reads "
                     "self.view.custom.<name>."),
    ] = None,
) -> None:
    """Run a Jython snippet in GATEWAY scope and print its return value + log lines.

    WARNING: NOT read-only. The snippet is arbitrary gateway-scope code and can
    write tags, databases and files. Use it to ask the gateway questions
    (e.g. `return [str(r['fullPath']) for r in system.tag.browse('[default]')]`).

    Writes a throwaway view + page in --project (or, when --project inherits
    its page-config, in the ancestor that owns it), renders it headless
    through --project's client (a runnable child when --project is
    inheritable), then
    ALWAYS deletes the view, restores the page-config exactly, and scans.
    Return plain Python data; Java objects fall back to unicode(). Needs the
    'runtime' extra (Playwright).
    """
    try:
        text = script.read_text(encoding="utf-8")
        custom = load_view_custom(view_custom) if view_custom else None
    except (OSError, ValueError) as e:
        render_error(ValueError(f"bad input: {e}"), no_color=False)
        raise typer.Exit(code=1) from None
    try:
        settings = Settings()  # type: ignore[call-arg]
    except (FileNotFoundError, ValueError):
        render_error(AuthMissingError("check that IGNITION_API_TOKEN is set"), no_color=False)
        raise typer.Exit(code=1) from None
    try:
        output = run_probe(settings, text, project, out, custom)
    except (ProbeError, ValueError) as e:
        render_error(e, no_color=False)
        raise typer.Exit(code=getattr(e, "code", 1)) from None
    for line in output.get("log") or []:
        typer.echo(f"log: {line}")
    if not output.get("ok"):
        typer.echo(output.get("error", "probe failed"), err=True)
        raise typer.Exit(code=1)
    value = output.get("result")
    typer.echo(value if isinstance(value, str) else json.dumps(value, indent=2))
