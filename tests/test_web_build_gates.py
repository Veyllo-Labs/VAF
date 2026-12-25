# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The frontend has to be built by SOMETHING before a user gets it.

For a long time nothing in the pipeline installed or built web/: remote CI was
Python-only, and the local gate ran `npm run build` against whatever
node_modules happened to be on the developer's disk. A Next minor bump entered
the lock, every gate stayed green against a months-old copy, and the first
computer to resolve that lock was a user's Mac - where the build failed on a
type error and the app never came up (v0.1.0a24).

Three separate things had to be true for that to happen, so three things are
pinned here. None of them is provable by running the app; they are properties of
the configuration, which is why they are static assertions.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent
_CI = _REPO / ".github" / "workflows" / "ci.yml"
_RELEASE = _REPO / ".github" / "workflows" / "release.yml"
_TSCONFIG = _REPO / "web" / "tsconfig.json"
_NEXT_CONFIG = _REPO / "web" / "next.config.js"


def test_ci_builds_the_frontend_on_all_three_operating_systems():
    """npm resolves optional and platform-gated packages differently per OS, so a
    green Linux install proves nothing about a Mac - which is exactly how this
    shipped. The job must also use `npm ci`: `npm install` would paper over a
    lock that disagrees with package.json instead of failing on it."""
    ci = _CI.read_text(encoding="utf-8")
    assert "web-build:" in ci, "the frontend build job is gone from CI"
    job = ci.split("web-build:", 1)[1].split("\n  lock-sync:", 1)[0]
    for os_name in ("ubuntu-latest", "macos-latest", "windows-latest"):
        assert os_name in job, f"the web build no longer runs on {os_name}"
    assert "npm ci" in job, "the web build stopped installing from the committed lock"
    assert "npm run build" in job, "the web job installs but no longer builds"
    assert "fail-fast: false" in job, \
        "one red platform would hide the others - the point is to see all three"


def test_the_production_type_check_excludes_files_no_runner_runs():
    """web/ has no test runner, and its one __tests__ file cannot resolve
    @testing-library/react or the jest globals. Next 16.2 filtered such
    diagnostics away inside its own checker; 16.3 runs the tsc CLI, which does
    not - so the file went from invisible to fatal without anyone editing it."""
    cfg = json.loads(_TSCONFIG.read_text(encoding="utf-8"))
    exclude = cfg.get("exclude", [])
    assert "**/__tests__/**" in exclude, "test directories are back inside the build's type check"
    assert "**/*.test.tsx" in exclude and "**/*.test.ts" in exclude, \
        "a *.test.* file outside __tests__ would break the production build again"


def test_the_updater_knows_what_a_build_rewrites():
    """Files the frontend tooling regenerates must be listed as self-churn, or
    the update pre-check reads them as user edits and aborts every future
    update. That deadlock has now happened twice: package-lock.json on a7, and
    next-env.d.ts on a24 (Next 16.3 adds a root-params reference to it)."""
    src = (_REPO / "vaf" / "cli" / "cmd" / "update.py").read_text(encoding="utf-8")
    block = src.split("_SELF_CHURN_PATHS = (", 1)[1].split("\n)", 1)[0]
    for path in ("web/package-lock.json", "web/next-env.d.ts"):
        assert f'"{path}"' in block, f"{path} is no longer treated as self-churn"


def test_the_local_gate_refuses_a_stale_node_modules():
    """The gate that said OK while the tree was stale. It now compares what is
    installed against what is locked, and it must not go back to building
    whatever happens to be on disk."""
    gate = (_REPO / "scripts" / "ci_check.sh").read_text(encoding="utf-8")
    # Anchored on the stage NAME, not its number: inserting a stage renumbers every
    # one after it, and an anchor that carries the count turns that into a red test
    # about nothing (it did, when stage 0 was added).
    assert "Web build ===" in gate, "the web build stage is gone from the local gate"
    web_stage = gate.split("Web build ===", 1)[1]
    assert "node_modules/.package-lock.json" in web_stage, \
        "the local web build no longer checks the installed tree against the lock"
    assert re.search(r"npm run build", web_stage), "the local web build stage is gone"
    assert "git status --porcelain -- web/" in web_stage, \
        "the local gate no longer notices a build that dirties tracked files"


def test_the_release_gate_builds_the_frontend_before_publishing():
    """The push-time job above is not a required status check, so a red frontend can
    reach main and from there a tag. The release gate was Python-only, which left a
    hole the size of the original incident: a tag could be released, published to
    PyPI and offered to `vaf update` without the frontend having been built
    anywhere. A published PyPI version cannot be withdrawn and reused, so this is
    the last point at which the mistake is still free.
    """
    release = _RELEASE.read_text(encoding="utf-8")
    assert "release-web-build:" in release, "the release gate no longer builds the frontend"
    job = release.split("release-web-build:", 1)[1].split("\n  gate-and-release:", 1)[0]
    for os_name in ("ubuntu-latest", "macos-latest", "windows-latest"):
        assert os_name in job, f"the release web build no longer runs on {os_name}"
    assert "npm ci" in job, "the release web build stopped installing from the committed lock"
    assert "npm run build" in job, "the release job installs but no longer builds"

    # The build has to GATE the release, not merely run beside it.
    gate = release.split("\n  gate-and-release:", 1)[1].split("\n  publish-pypi:", 1)[0]
    assert re.search(r"needs:\s*release-web-build", gate), (
        "gate-and-release does not depend on the frontend build, so a red build would "
        "not stop the release"
    )


def _config_for(phase: str) -> dict:
    """web/next.config.js as node builds it for one phase (the file exports a function)."""
    # The path goes in as an argument, not inside the script: a Windows path's
    # backslashes would be read as escapes in a JS string literal.
    script = (
        "const f = require(process.argv[1]);"
        "const c = typeof f === 'function' ? f(process.argv[2]) : f;"
        "Promise.resolve(c.rewrites ? c.rewrites() : null).then((rw) =>"
        " console.log(JSON.stringify({output: c.output || null,"
        "unoptimized: (c.images || {}).unoptimized, rewrites: rw,"
        "agentUpgrade: (c.experimental || {}).agentUpgrade === undefined"
        " ? 'unset' : (c.experimental || {}).agentUpgrade})));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(_NEXT_CONFIG), phase],
        cwd=_NEXT_CONFIG.parent, capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, f"node could not evaluate web/next.config.js: {out.stderr}"
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_build_is_a_static_export_and_the_dev_server_relays_the_api():
    """`next build` writes a static export that VAF's own server serves (no Node process at
    runtime): `output: 'export'` and no rewrites, which an export cannot have. `next dev`
    relays /api and /sounds to the backend. The Next server's own pieces are gone.
    MUTATIONS: drop `output`; give the build phase the rewrites again - red."""
    build = _config_for("phase-production-build")
    assert build["output"] == "export" and build["rewrites"] is None
    dev = _config_for("phase-development-server")
    assert dev["output"] is None
    sources = sorted(rule["source"] for rule in dev["rewrites"])
    assert sources == ["/api/:path*", "/sounds/:path*"]
    assert all(rule["destination"].startswith("http://127.0.0.1:8001/") for rule in dev["rewrites"])
    for gone in ("proxy.ts", "middleware.ts", "app/api", "lib/csp.ts", "public/sounds"):
        assert not (_REPO / "web" / gone).exists(), gone
    package = json.loads((_REPO / "web" / "package.json").read_text(encoding="utf-8"))
    assert "start" not in package["scripts"], "`next start` cannot serve a static export"


def test_the_dev_server_listens_on_this_machine_only():
    """The development server relays /api to the backend, which takes what a relay on this
    machine sends for this machine's own and asks no sign-in: on every address, `next dev`'s
    default, it gave the account list to a device on the network (measured). So every script that
    starts it names 127.0.0.1, nothing else in the repo starts it, and the documents that show how
    to run it say why. MUTATIONS: take `-H 127.0.0.1` out of `dev` or `dev:insecure`; start
    `next dev` in a shell script - red."""
    scripts = json.loads((_REPO / "web" / "package.json").read_text(encoding="utf-8"))["scripts"]
    starts = {name: run for name, run in scripts.items() if "next dev" in run}
    assert {"dev", "dev:insecure"} <= set(starts)
    for name, run in starts.items():
        assert run.endswith("next dev -H 127.0.0.1"), (name, run)
    tracked = subprocess.run(["git", "ls-files"], cwd=_REPO, capture_output=True, text=True)
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    lines = [(name, line.strip()) for name in tracked.stdout.splitlines()
             if name.endswith((".sh", ".bat", ".cmd", ".ps1", ".yml", ".yaml", ".command"))
             or "Dockerfile" in name
             for line in (_REPO / name).read_text(encoding="utf-8", errors="replace").splitlines()
             if re.search(r"next dev|npm run dev", line)]
    assert lines == [("vaf.sh", 'NEXT_PIDS=$(pgrep -f "next dev" 2>/dev/null || true)')], lines
    for name in ("docs/web-ui/WEB_UI.md", "web/README.md", "docs/BUILD_YOUR_OWN_UI.md"):
        text = " ".join((_REPO / name).read_text(encoding="utf-8").split())
        assert "on this machine only" in text or "on 127.0.0.1 only" in text, name


def test_the_advice_to_listen_everywhere_names_its_exception():
    """The sandbox browser reaches a server on this machine only when it listens on 0.0.0.0, so
    three tool descriptions tell the agent to start one that way. Each says in the same breath
    never to do it with a server that passes requests on to VAF. MUTATION: take the half
    sentence out of one of them - red."""
    found = 0
    for name in ("render_check.py", "coder.py"):
        text = (_REPO / "vaf" / "tools" / name).read_text(encoding="utf-8")
        flat = re.sub(r'"\s*\n\s*"', "", text)         # a description is written in pieces
        for advice in re.finditer(r"only if (?:the (?:dev )?server|it) listens on 0\.0\.0\.0", flat):
            found += 1
            assert re.search(r"passes requests on to VAF", flat[advice.end():advice.end() + 330]), (
                name, flat[advice.start():advice.end() + 120])
    assert found == 3, found


def test_no_page_needs_a_server_at_runtime():
    """A static export has no request: a page that reads headers() or cookies(), or a route
    handler, fails the build or the request. The layout used to read headers() for the nonce
    the backend now stamps."""
    hits = []
    for path in (_REPO / "web" / "app").rglob("*"):
        if path.suffix not in (".ts", ".tsx") or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"from ['\"]next/headers['\"]", text) or path.name in ("route.ts", "route.tsx"):
            hits.append(path.relative_to(_REPO).as_posix())
    assert hits == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_next_config_keeps_the_optimizer_off_and_the_build_reminder_out():
    """Two settings in web/next.config.js are security and availability decisions,
    and both are one edit away from being undone without anyone noticing.

    The image optimizer: a static export cannot have one, and the backend serves the
    export's files as they are, without a session for an asset.

    The upgrade reminder of Next.js 16.4: under a coding agent's environment it
    fetches the npm advisory list during `next build` and stops the build with exit 1
    while the installed Next.js has an open advisory. VAF builds the web interface at
    start with the environment it was started from, so that stop leaves the web UI
    down until someone rebuilds by hand.

    The config is evaluated by node rather than read as text: a comment or a second
    `images` key would fool a text match, the object node builds cannot be fooled.
    """
    cfg = _config_for("phase-production-build")
    assert cfg["unoptimized"] is True, (
        "images.unoptimized is no longer true: a static export has no image optimizer"
    )
    assert cfg["agentUpgrade"] is False, (
        f"experimental.agentUpgrade is {cfg['agentUpgrade']!r}, not false: Next.js 16.4's "
        "upgrade reminder can stop `next build` with exit 1 under an agent's environment, "
        "and VAF's start-time build would leave the web UI down"
    )


# ── the PyPI package ships the export this run built ──────────────────────────────────────

_PUBLISH_TEST = _REPO / ".github" / "workflows" / "publish-testpypi.yml"
_STAGE_RUN = "python3 scripts/stage_web_ui.py"
_CHECK_RUN = "python scripts/stage_web_ui.py --check-dist dist"


def _jobs(path: Path) -> dict:
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


def _index(steps: list, predicate, what: str) -> int:
    found = [i for i, step in enumerate(steps) if predicate(step)]
    assert len(found) == 1, f"expected one step that {what}, found {len(found)}"
    return found[0]


def _runs_text(step) -> str:
    return str(step.get("run", ""))


def _uses(step, action: str) -> bool:
    return str(step.get("uses", "")).split("@", 1)[0] == action


def _assert_stages_and_uploads(steps: list, *, linux_only: bool, where: str) -> None:
    built = _index(steps, lambda s: _runs_text(s).strip() == "npm run build", "builds")
    stage = _index(steps, lambda s: _runs_text(s).strip() == _STAGE_RUN, "stages")
    upload = _index(steps, lambda s: _uses(s, "actions/upload-artifact"), "uploads")
    assert built < stage < upload, f"{where}: build, then stage, then upload"
    artifact = steps[upload]["with"]
    assert artifact == {"name": "web-ui", "path": "vaf/web_ui", "if-no-files-found": "error"}, \
        f"{where}: an artifact that may be missing would let the publish job build without it"
    if linux_only:
        dirty = _index(steps, lambda s: "git status --porcelain -- web/" in _runs_text(s),
                       "checks the tree")
        assert dirty < stage, f"{where}: stage only an export that left the tree clean"
        for i in (stage, upload):
            assert steps[i].get("if") == "runner.os == 'Linux'", f"{where}: one leg uploads"


def _assert_publish_job(job: dict, where: str) -> None:
    steps = job["steps"]
    fetch = _index(steps, lambda s: _uses(s, "actions/download-artifact"), "fetches")
    assert steps[fetch]["with"] == {"name": "web-ui", "path": "vaf/web_ui"}, where
    build = _index(steps, lambda s: "python -m build --no-isolation" in _runs_text(s), "builds")
    check = _index(steps, lambda s: _runs_text(s).strip() == _CHECK_RUN, "checks the dist")
    upload = _index(steps, lambda s: _uses(s, "pypa/gh-action-pypi-publish"), "publishes")
    assert fetch < build < check < upload, \
        f"{where}: fetch, build, check, then upload: never upload a dist that was not checked"
    for step in steps:
        assert not _uses(step, "actions/setup-node"), f"{where}: no Node next to the upload token"
        assert "npm" not in _runs_text(step), f"{where}: no npm next to the upload token"


def test_the_release_stages_the_export_it_built_for_the_package():
    """release-web-build stages its Linux export after the dirty-tree check and hands it over;
    publish-pypi fetches it before the build, checks the dist after it and before the upload,
    and runs no npm in the job that holds the upload token. MUTATIONS: remove the download
    step; put `npm ci` into publish-pypi; move --check-dist after the publish action; drop
    `if-no-files-found: error` - red."""
    jobs = _jobs(_RELEASE)
    _assert_stages_and_uploads(jobs["release-web-build"]["steps"], linux_only=True,
                               where="release-web-build")
    publish = jobs["publish-pypi"]
    assert publish["needs"] == "gate-and-release"
    assert publish["permissions"].get("id-token") == "write"
    _assert_publish_job(publish, "publish-pypi")


def test_the_testpypi_rehearsal_ships_the_interface_the_same_way():
    jobs = _jobs(_PUBLISH_TEST)
    bundle = jobs["web-bundle"]
    assert bundle["permissions"] == {"contents": "read"}, "the build job holds no upload token"
    steps = bundle["steps"]
    assert any(_runs_text(s).strip() == "npm ci" for s in steps)
    _assert_stages_and_uploads(steps, linux_only=False, where="web-bundle")
    publish = jobs["publish-testpypi"]
    assert publish["needs"] == "web-bundle"
    _assert_publish_job(publish, "publish-testpypi")


def test_every_push_checks_the_export_against_the_staging_rules():
    steps = _jobs(_CI)["web-build"]["steps"]
    dirty = _index(steps, lambda s: "git status --porcelain -- web/" in _runs_text(s),
                   "checks the tree")
    stage = _index(steps, lambda s: _runs_text(s).strip().startswith(_STAGE_RUN), "stages")
    assert dirty < stage and steps[stage].get("if") == "runner.os == 'Linux'"
    assert '--target "$RUNNER_TEMP/web_ui"' in steps[stage]["run"], \
        "a push never stages into the checkout's package"
