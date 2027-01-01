# Contributing to VAF

We love your input! We want to make contributing to VAF as easy and transparent as possible, whether it's:

- Reporting a bug
- Discussing the current state of the code
- Proposing new features
- Building your own tools and workflows
- Sharing what you built with the community (e.g., a YouTube tutorial or write-up)

## How to Contribute

For anything beyond a small fix, please open an issue first to discuss the change.

1.  **Fork and Clone**
    Fork the repo and clone it to your local machine:
    ```bash
    git clone https://github.com/YOUR-USERNAME/VAF.git
    cd VAF
    python -m venv venv
    source venv/bin/activate
    python -I scripts/install_lock.py          # the locked packages and the `vaf` command
    ```
    `python` has to be 3.10 to 3.13, on macOS 12 3.10 to 3.12 (see
    [Supported systems](../docs/setup/INSTALLATION_GUIDE.md#supported-systems-and-python-versions)). On Windows the venv is activated with
    `venv\Scripts\Activate.ps1` (PowerShell) or `venv\Scripts\activate.bat` (cmd.exe). Activate
    it in every new terminal, so that `pytest` and `vaf` below are the ones of this venv. The script
    installs what the installers install (see [Dependencies and the lock](#dependencies-and-the-lock)).
    For the **full runtime** (Docker memory stack + Web UI + tray), run `./install.sh` instead - it
    provisions Python, Node, Docker and the Web UI for you.

2.  **Create a Branch**
    Create a branch for your feature or fix:
    ```bash
    git checkout -b feature/amazing-feature
    # or
    git checkout -b fix/annoying-bug
    ```

3.  **Code & Test**
    Make your changes. We rely on the community to test their own code.
    - If you add functionality, **add tests**.
    - If you fix a bug, **add a regression test**.
    - **Continuous Integration (CI):** All pushes are automatically tested via GitHub Actions (Windows/Linux/Mac).
    - Run the same checks locally to save time:
      ```bash
      # Run the test suite (matches CI logic). On Linux and macOS it runs in a home folder
      # of its own, and it never connects to VAF's own ports, so a VAF running on this
      # machine is not touched.
      pytest tests/
      
      # Verify CLI startup (Smoke Test)
      vaf --version
      ```
    - **Browser tests:** the tests that drive a real Chromium need two things: the web
      dependencies (`cd web && npm ci`) and Playwright's Chromium, installed with the same
      Python that runs the checks (`python -m playwright install chromium`), because each
      Playwright version asks for its own browser build. `scripts/ci_check.sh` runs in a venv
      of its own built from `requirements.lock`, so install it there with that venv's Python
      (its path is on the `reusing ...` or `building ...` line of the gate's output).
      The tests find the browser in your account's cache even though the suite runs in a home
      folder of its own; a run that sets its own `XDG_CACHE_HOME` has to set
      `PLAYWRIGHT_BROWSERS_PATH` as well. On GitHub the job `own-interface` installs both and runs
      every browser test; the other jobs skip them. The tests of the WhatsApp bridge's script need
      Node.js 20, and one group of them its packages (`npm ci` in `vaf/whatsapp_node`); the job
      `whatsapp-bridge` has both. `pytest -rs` lists the skipped tests grouped
      by location and reason, with a count.
    - **Without a Chromium** the browser tests skip in a plain `pytest` run and fail where
      `VAF_REQUIRE_CHROMIUM=1` is set: in that job and in `scripts/ci_check.sh`. The failure names
      the install command. On a machine that cannot have one (Playwright needs Python 3.11), run
      `VAF_REQUIRE_CHROMIUM=0 scripts/ci_check.sh`: it warns, skips them, and the GitHub job is the
      first to run them.

4.  **Lint & Check**
    Run the same checks CI gates on before committing:
    ```bash
    # Ruff gate (these are the only rules that fail CI; everything else is warnings)
    ruff check . --select=E9,F63,F7,F82 --exclude vaf/tools/coder_templates

    # Doc links and license headers (both fail CI when broken)
    python scripts/check_doc_links.py
    python scripts/check_license_headers.py
    ```
    If your change touches the Web UI, also make sure it builds:
    ```bash
    cd web && npm install && npm run build
    ```
    Do not run a repo-wide formatter (`ruff format .` or `vaf automate format`): the codebase
    is not formatted that way, and you would produce a huge unrelated diff. If you use a
    formatter at all, apply it only to the files you touched.

5.  **Commit**
    Use descriptive commit messages. We prefer the [Conventional Commits](https://www.conventionalcommits.org/) specification (e.g., `feat: add new tool`, `fix: context overflow`).
    ```bash
    # Or let VAF generate it for you:
    vaf git commit --auto
    ```

6.  **Push & PR**
    Push your branch and open a Pull Request against `main`.
    ```bash
    git push origin feature/amazing-feature
    ```

## Dependencies and the lock

**Before you add a package**, check whether the standard library, a package VAF already has or
code in this repository does the job. If you need only a few lines of a library, write them, with
a test. Every package brings its own dependencies and has to be kept up to date on every machine
VAF runs on. The exception is security-critical code: cryptography, sign-in, TLS, and parsers for
complicated or untrusted formats (PDF, Office files, images, HTML) come from a maintained library.
Say in the pull request why the package is needed, how many further packages it pulls in and what
its licence is. The manifest, the lock with its hashes and the row in `docs/legal/THIRD_PARTY.md`
change in the same commit. For the web app the lock is `web/package-lock.json`, for the WhatsApp
bridge the one in `vaf/whatsapp_node/`.

`requirements.txt` (which includes `requirements-headless.txt`) states the ranges VAF
supports. `requirements.lock` is one hash-pinned resolution of it for every operating system
and Python version VAF supports (Linux, macOS and Windows, Python 3.10 to 3.13).
`requirements-headless.lock` is what a server installs: the same for `requirements-headless.txt`,
made from the first one (`-c requirements.lock`), so both name the same releases. The
installers, every push, the nightly full matrix, the release gate and `scripts/ci_check.sh`
install a lock with `pip install --require-hashes`, so a new upstream release cannot turn a push
red that your local checks passed. `scripts/ci_check.sh` builds a venv of its own from the lock, one per
checkout (cached under `~/.cache/vaf-ci/`, about 1.6 GB and a minute or two the first time;
the venv of a removed checkout, of an older lock, or of a checkout that has not run it for
three days is cleaned up by the next run of any checkout) and never
installs into your `venv/`. Each new checkout or worktree downloads the whole lock again,
about 0.5 GB on Linux: the lock is installed without pip's cache (see below). Its small pip
cache in `~/.cache/vaf-ci/pip` (the wheels of pip, setuptools and uv) is not pruned.

**When you change a requirements file**, regenerate both locks in the same commit, the main one
first, from the repository root, with the committed locks present (uv then keeps every pin that
still fits), in a throwaway venv with the uv the `lock-sync` job installs:

```bash
python -m pip install --require-hashes --force-reinstall -r .github/requirements/pip.lock
python -m pip install --require-hashes --force-reinstall -r .github/requirements/uv.lock
uv pip compile requirements.txt --config-file requirements-lock.toml --universal --generate-hashes --python-version 3.10 -o requirements.lock
uv pip compile requirements-headless.txt -c requirements.lock --config-file requirements-lock.toml --universal --generate-hashes --python-version 3.10 -o requirements-headless.lock
venv/bin/python scripts/check_requirements_lock.py   # every target must report 0 problems
venv/bin/python scripts/check_requirements_lock.py --requirements requirements-headless.txt requirements-headless.lock
```

The targets are the CI matrices and the systems VAF is installed on that no runner stands for:
Intel Macs, older macOS versions, Linux with an older C library and Linux on ARM64
(`USER_TARGETS` in the checker). A release without a wheel for one of them is a problem, because
the installer brings no compiler: keep an older release there with a line in
`requirements-lock.toml`. Only the Qt window may be missing on some older Linux targets
(`WITHOUT_A_FILE`); the installer takes the server's lock there.

The checker needs the `packaging` library, which the throwaway venv does not have; the
repository's `venv/` (or any Python with `packaging`) runs it. On Windows that venv's Python
is `venv\Scripts\python.exe` (`venv/Scripts/python.exe` in Git Bash).

The `lock-sync` job runs the same commands and fails when a result differs from the
committed lock. A diff cannot see a hand-edited hash (uv keeps the hashes a committed lock
already has for a pin it keeps), so the checker also compares every hash with what PyPI
publishes. `requirements-lock.toml` carries uv's settings: the releases for older and Intel Macs,
and one override for a package whose wheels declare their requirements inconsistently (the
comments there explain them).

The installers and every lane install a lock through `scripts/install_lock.py`, which also says
why each of its steps is there: pip comes by hash, the one release without a wheel is built with
the locked setuptools instead of one fetched unpinned, and the lock is installed without pip's
cache (pip trusts a wheel it built and cached past `--require-hashes`). With `--force`, as CI
runs it, every step reinstalls even a version that is already there (pip checks no hash for a
requirement it calls satisfied). Each CI lane first makes a fresh venv with `scripts/ci_venv.py` and
installs into that, never into the runner's own Python: a runner image ships packages of its
own there (pipx on the Windows runner), which the suite would run beside and the drift check
would report. `check_requirements_lock.py --drift` refuses a Python that is not such an
isolated venv, so run it by hand inside one as well (`scripts/ci_check.sh` already does).

Two more locks have their input beside them and the command in their header: `requirements-tray.lock`
(PyGObject for the tray icon on Linux and the tools that build it; made with `-c requirements.lock`,
so regenerate it after that one) and `docker/tts-multilang/requirements.lock` (the speech
container). `lock-sync` and `ci_check.sh` regenerate and check them too, each for the machines it
goes to (`lock_scope` in the checker). Regenerating keeps a pin that still fits; to raise the
packages in them, add `--upgrade` to the command.

The CI tools have small locks of their own in `.github/requirements/`: `pip.lock` (installed
first everywhere), `uv.lock` (regenerating the locks) and `publish.lock` (building and
checking the release artefacts). Each is generated from the `.in` file next to it with the
command in its header, and `lock-sync` checks them like `requirements.lock`. To raise pip,
edit `pip.in`; uv, `uv.in`; a build or upload tool, `publish.in`; then regenerate that lock.
Dependabot does not raise these: its pip support covers `.txt` files, and these are uv's
`.in`/`.lock` pairs, so they are refreshed by hand when a release is cut
(docs/setup/RELEASING.md).

**Moving a pin on purpose** (a security fix, a feature you need): add
`--upgrade-package <name>` to the first compile command above, or `--upgrade` for everything, run
the second one as it is, and review the diff.

**The newest versions** are tested daily by "VAF CI (newest dependencies)"
(`.github/workflows/ci-latest-deps.yml`): it installs what the ranges in `requirements.txt` allow
and runs the same suite, so you know what the next refresh of the lock will bring. It never blocks a push. When it is red, its job summary lists
the installed versions that differ from the lock: reproduce with the newer version, then fix
the code or cap the range (in `requirements*.txt`, `pyproject.toml` and
`docs/legal/THIRD_PARTY.md` alike), and refresh the lock as above. Every local gate installs
the lock too, so a test that depends on how the LOCKED release of a library behaves (rather
than on what the range allows) is visible only in that daily run. To reproduce it locally,
install the release the red job's summary names into a folder of its own and put that folder
first on `PYTHONPATH`, so it shadows the locked release for that one run (`--no-deps` keeps
every other package at its locked version). Use a venv of the red job's Python: each job of
the daily run resolves its own versions, and a newer release may not install on an older
Python (filelock 4.3.2 needs 3.11). Install into a new temporary folder every time, because
`pip install --target` does not replace a package already in its folder, so an older copy
there would be the one tested. The tests run only when the install succeeded (otherwise they
would test the locked release), and the last line removes that temporary folder either way:

```bash
newest="$(mktemp -d)"
venv/bin/python -m pip install --no-deps --target "$newest" <package>==<version> &&
  PYTHONPATH="$newest" venv/bin/python -m pytest -q <the red test files>
rm -rf "$newest"
```

Running the whole suite against the newest set locally would need a second venv (about
1.6 GB) and a second full run (2064 s measured on the CI's ubuntu 3.13), so the daily run is
the gate for this class, and
[RELEASING.md](../docs/setup/RELEASING.md) wants its last run green, or its red understood,
before a tag.

## When you change an HTTP route or a WebSocket message

The web server's wire is pinned by `tests/test_wire_contract_snapshot.py`: the OpenAPI spec of
every HTTP route (prose stripped, so a docstring edit does not count) and the message types of
the `/ws` socket on both sides, the server's handler and the web UI's listeners. The snapshot in
`tests/fixtures/wire_contract/` records what the code does today, known mismatches included. The
versioned `/ws` protocol is the registry beside it, `vaf/harness/ws_protocol.py` (the message
types on both sides, the protocol version and the error codes), documented in "Message Types" of
[WEBUI_WEBSOCKET_FLOW.md](../docs/web-ui/WEBUI_WEBSOCKET_FLOW.md#message-types). When you add,
remove or change a route, a request or response model or a message type on purpose:

1. Make the change. A new `/ws` message type is registered in `vaf/harness/ws_protocol.py`
   (`CLIENT_TYPES` for one the browser sends; `SERVER_OWN_TYPES` for a frame the server builds)
   and gets a line in its direction's subsection of the protocol doc; the server answers an
   unregistered type with an error and never dispatches it. Raise `PROTOCOL_VERSION` only for a
   break (a type or a field a client reads removed or renamed, a field whose meaning changed).
   A new field of a declared frame the page rebuilds field by field goes into its declaration
   with its value type (`VAF_LIVE_VIEW_FIELD_TYPES` in `vaf/core/progress.py` for a live view,
   `VAF_EVENT_FIELD_TYPES` in `vaf/core/agent_events.py` for a framework event,
   `SERVER_OWN_PAYLOAD_FIELD_TYPES` in `vaf/harness/ws_protocol.py` for a server frame; the
   grammar is in the protocol doc, "Value types") and is forwarded by `web/app/page.tsx` in the
   same change; `tests/test_live_view_wire_types.py` or `tests/test_frame_payload_fields.py`
   fails until it is. A field of a declared nested object goes into its shape
   (`VAF_LIVE_VIEW_SHAPE_TYPES` in `vaf/core/progress.py` for an object inside a live view, where
   `web/components/SubAgentWindow.tsx` reads it, `SERVER_OWN_SHAPE_TYPES` in
   `vaf/harness/ws_protocol.py` for one of a server frame), and the frame field that holds it
   is typed by the shape's name, from which `PAYLOAD_NESTED` is derived; the page reads it as
   `data.<field>?.<key>` (the generated frame type gives a nested field its shape or null). A
   nested field that holds a list of objects is typed `"<shape>[]"`, and a field of a shape that
   holds an object or a list is typed by its shape the same way (`SHAPE_NESTED`). A shape's field
   that some builder leaves out ends in `?` (`"bool?"`, `"history_file[]?"`), and only such a
   field: the guards compare the declaration with every literal that builds the shape. A frame's
   own field takes no `?`. TS2322 or
   TS2339 on a declared value (a number read as text) means the page reads another type than
   VAF declares: fix the value type where the field is declared, or widen the page's own type;
   never cast. A field of a room shape (the room view, a line,
   a member, a vote and the rest) is declared in its shape and named in the page's
   `DeclaredShape<'<shape>', {...}>` type (`RoomView`, `RoomMessage` and the others in
   `web/app/page.tsx`), because the page stores those objects whole. The page's listeners type
   their frames from the registry, so the web build names what is missing. TS2339
   ("Property 'x' does not exist on type ...") on a frame means the field is not declared for
   that type: declare it as above and run step 2. TS2339 on type `ShapeObject<"<shape>">` means
   the key is not in that shape's field set: add it to the shape in its table (above), build it
   in the shape's builder (the guard's failure names it) and, for a history message, read it in
   `historyMessage` (`web/components/chat/liveView.ts`). In `web/app/page.tsx` the type is
   printed expanded, starting `{ type: "<kind>"; }`, and in the voice listeners as
   `PayloadFrame<"<kind>">`; a read before the dispatch narrows the frame names `HandledFrame`
   (read the field inside its type's branch). TS2367 on a `data.type === '...'` head means the
   type is not a registered server message type (a type only the browser sends fails too); the
   TS2339 errors on type `never` inside that branch follow from it. TS2344 on a
   `DeclaredShape<'<shape>', ...>` means the page's type and the shape differ: a field is
   missing from the type, or the type names one the shape does not declare. TS18049 on a nested
   object means it may be null: read it as `data.<field>?.<key>`. TS18048 on a frame's list field,
   or on a field of a shape declared with a `?`, means it may be absent (TS2322 with
   `undefined` says the same of a value): read a list field as
   `(data.<field> ?? [])`, and a list inside one element (`m`, one history message of
   `data.messages`) as `(m.<field> ?? [])`; `m.<field>?.[0]` reads only its first item, for a
   reader that wants just that one.
2. Run `venv/bin/python scripts/wire_contract.py --write`. It rewrites both files and
   `web/lib/wsProtocol.ts` (the registry as TypeScript; never edit it by hand) and prints what
   changed (`BREAKING:` first when something left the wire: a route, a schema, a field of a
   schema, a parameter, a message type the handler dispatches on, a message the server no longer
   sends, an error code, a declared payload field, a declared nested field or shape nesting, a
   nested field whose container changed, a routing key, a removed or changed value type of a
   declared field, a field of a nested object that may now be missing, or a promised HTTP
   route, one of its fields or codes, and when the protocol version changed), a 12-character
   digest and the marker to add. Review
   `git diff tests/fixtures/wire_contract/` for the details of each change.
3. Add a line under `CHANGELOG.md [Unreleased]` that says what changed and contains the
   marker, ``wire contract `<digest>` ``. A removal goes under `### Breaking changes`
   and says who is affected and what to do.

The test fails until both files match the code and the changelog names their digest. Without
`--write`, the script checks, prints `wire contract unchanged, digest <digest>` when nothing
changed, and exits 1 on any difference. After a rebase onto another wire change the digest
changes again: run `--write` once more and update the digest in your line. When a newer FastAPI renders the
spec differently (the daily newest-dependencies run shows it first), regenerate together with
the lock bump.

## What protects interfaces of others

VAF is a backend, and its web interface is one client of it. People put web pages of their own on it
([BUILD_YOUR_OWN_UI.md](../docs/BUILD_YOUR_OWN_UI.md)) and build programs on the Python package
([EMBEDDING.md](../docs/EMBEDDING.md)). Their code is not in this repository: no test here sees it and
nobody here can repair it. So a change must not break it. Ask three questions about every change:

- **Does the framework still run alone?** `vaf/core`, `vaf/tools` and the names you import from `vaf` load
  nothing from `vaf.harness`, `vaf.api`, `vaf.tray` or `vaf.main`. A program built on the package has no
  web server, and an import of one would end it.
- **Can another interface do this too?** Whatever VAF's own page can do goes through a documented message
  or route, or through a public name of `vaf`. What only our page knows, nobody else can build.
- **Does an interface written earlier still work?** A new message or field is fine, because a page ignores
  what it does not know. Removing or renaming one, or giving it another meaning, breaks pages that are
  already in use: raise `PROTOCOL_VERSION` and say under `### Breaking changes` who is affected and what
  to do. Keys inside `config` are settings, not message fields: a change of whose they are or who may
  write them needs the line, not a new version.

The second question is for you and the review. These tests ask the other two:

| Test | What it proves | When it is red |
|---|---|---|
| `tests/test_wire_contract_snapshot.py` | no route, message or field changes without a line in the changelog | follow the three steps [above](#when-you-change-an-http-route-or-a-websocket-message) |
| `tests/test_build_your_own_ui_doc.py` | the page for builders names every message and field a chat page meets | correct `docs/BUILD_YOUR_OWN_UI.md`, or the change it caught |
| `tests/test_older_web_ui.py` | a page written for the current protocol version, and never changed since, still holds a whole conversation in a browser | the page is right: see below |
| `tests/test_own_web_ui.py` | the example and the smallest page of its README work, and a real run sends only declared fields | fix the server; change the example only when it was wrong |
| `tests/test_http_routes_promised.py` | the HTTP routes the page for builders names answer the fields and codes `HTTP_ROUTES` promises | send the old field too, or raise the version as above |
| `tests/test_ui_try.py` | `vaf server ui try`, the test server for builders, does what it prints, keeps to itself and leaves nothing behind | fix the server or the command; `vaf/harness/ui_try.py` says what is promised |
| `tests/test_engine_upward_calls_ratchet.py`, `tests/test_slim_base_import.py` | the framework answers, uses a tool, asks and publishes its events without VAF's own product | move what the engine needs into the framework, or let the product register it |

**Never adapt one of these tests only to make it green.** That hides what the change does to everybody
else. The page in `tests/fixtures/own_ui_protocol_1/` is therefore frozen, and a test pins its content.
When it stops working, either keep the message compatible (the old field or type as before, the new one
beside it), or raise the version as above and freeze a new page beside the old one. The old page stays:
from then on its test proves that it says it needs an update instead of misreading the messages. The
docstring of the test has the steps.

All of them run on every push in the job `own-interface` of `ci.yml`, which fails when one is skipped. It
does not block a merge by itself: the required checks are set in the repository's ruleset.

## PR Guidelines

### Before Submitting
- [ ] Target the `main` branch
- [ ] Test everything locally (`pytest tests/`)
- [ ] Run the Ruff gate and the doc-link/license-header checks (see "Lint & Check" above)
- [ ] Update `CHANGELOG.md` if this is a user-facing change
- [ ] **Verify CI/CD:** Ensure your local tests pass; GitHub Actions will run the same suite.
- [ ] Re-read your changes - ensure they are clean and well-thought-out
- [ ] **Sign off your commits** (`git commit -s`) - see [License & Contributor Terms](#license--contributor-terms) below
- [ ] **Web UI text:** If you add or change user-visible strings in the Web UI, use translation keys and update the locale files under `web/messages/` (see [docs/platform/I18N.md](docs/platform/I18N.md)).

### PR Description Template

```markdown
## Description
Brief description of what this PR does.

## Type of Change
- [ ] Bug fix
- [ ] New feature
- [ ] Breaking change
- [ ] Documentation update

## Testing
- [ ] I have tested this locally
- [ ] All existing tests pass
- [ ] I have added tests for new functionality

## Additional Notes
Any additional context or notes for reviewers.
```

### What We Look For
**Good PRs:**
- Clear, focused changes
- Comprehensive testing
- Good commit messages
- Self-reviewed code

**Avoid:**
- Massive PRs that change everything
- Untested code
- Formatting issues
- AI-generated code that wasn't reviewed

## Project Structure
```
vaf/
├── core/
│   ├── agent.py          # The Brain (Main Agent logic)
│   ├── context.py        # Context Management & Compression
│   ├── api_backend.py    # LLM Provider Integration
│   └── subagent_ipc.py   # Inter-Process Communication
├── cli/
│   ├── tui.py            # Terminal UI Implementation
│   └── cmd/              # All CLI Commands (run, generate, scaffold, etc.)
├── tools/                # Drop-in Tools (Plugin System / BaseTool)
├── workflows/
│   └── workflows/        # Pre-built Workflow Definitions (.py)
└── main.py               # Application Entry Point
```
### Key Areas for Contribution
- **CLI Commands:** `vaf/cli/cmd/`
- **Tools:** `vaf/tools/`
- **Core Logic:** `vaf/core/`
- **Workflows:** `vaf/workflows/workflows/`
- **Tests:** `tests/`

## Reporting Issues

### Bug Reports
Please include:
- VAF version (`vaf --version`)
- Python version (`python --version`)
- Operating system
- Steps to reproduce
- Expected vs actual behavior
- Error messages/logs

### Feature Requests
Please include:
- Clear description of the feature
- Use case/motivation
- Proposed implementation (if you have ideas)
- Willingness to contribute

## AI-Generated Code

We **welcome** AI-generated code (after all, this is an AI framework!), but with conditions:
1.  **You are responsible:** You must review, understand, and test any code generated by an AI.
2.  **No blind copy-paste:** Ensure the code fits the project's architecture and style.
3.  **Clean up:** Remove any AI artifacts (excessive comments, "Here is the code" text).

## Developing Tools & Workflows

### Creating New Tools
VAF uses a drop-in plugin system. To add a tool:
1.  Create a file in `vaf/tools/` (e.g., `my_tool.py`).
2.  Inherit from `BaseTool`.
3.  Define `name`, `description`, and `run()`.
4.  **Tip:** If your tool is only for the Coder agent, set `coder_only = True`.

### Creating Workflows
Create a python script in `vaf/workflows/workflows/` (e.g., `my_workflow.py`). Define the `WORKFLOW` dictionary with triggers and steps.

### Sharing What You Built
Built a tool or workflow you're proud of? Share it with the community - record a short YouTube walkthrough, write a blog post, or post a demo. Link it back here so others can learn from it. Showing how you use VAF is one of the most valuable contributions you can make.

## Style Guide

- **Python:** We support Python 3.10-3.13 (exactly the CI-tested range; the installers reject newer interpreters and provision a supported one via uv). Type hints are **mandatory**.
- **Docstrings:** Every class and function must have a Google-style docstring.
- **Naming:** `snake_case` for functions/variables, `PascalCase` for classes.
- **Imports:** Group standard libs, third-party libs, and local imports.

## License & Contributor Terms

VAF is **dual-licensed**: open source under the **GNU AGPL-3.0-or-later** and, separately,
under a **commercial license** sold by Veyllo GmbH (see [LICENSING.md](LICENSING.md) and
[COMMERCIAL.md](../docs/legal/COMMERCIAL.md)). For this dual model to work, every contribution must be
usable under **both** licenses - which is what the terms below establish.

**Opening a pull request (or otherwise submitting a patch or material) constitutes your
agreement to all three Contributor Terms below.** These terms are accepted by the act of
submitting - the commit sign-off in (3) is a *separate* record of origin and is **not**, by
itself, the instrument that conveys the grant in (2).

1. **Inbound license.** Your contribution is provided under the **AGPL-3.0-or-later**, the
   same license as the project.

2. **Commercial relicensing grant.** By submitting a contribution you **also** grant
   **Veyllo GmbH** an irrevocable, perpetual, worldwide, non-exclusive, royalty-free,
   sublicensable, and transferable license to use, reproduce, modify, distribute, and
   **relicense** your contribution under **any terms, including proprietary/commercial
   terms**, so that your contribution can be included in both the AGPL Community Edition and
   Veyllo GmbH's commercial/Enterprise offerings. This grant is what makes the dual-license
   model possible; without it, your code could not be shipped under the commercial license.
   This grant binds independently of, and in addition to, the sign-off in (3).

3. **Certificate of origin.** You certify that you wrote the contribution or otherwise have
   the right to submit it under the terms above, in line with the
   [Developer Certificate of Origin](https://developercertificate.org/). Sign off your
   commits to record this certification of origin:

   ```bash
   git commit -s -m "feat: ..."
   ```

   The `-s` flag adds a `Signed-off-by: Your Name <you@example.com>` line. (The DCO attests
   to origin only; your acceptance of terms 1 and 2 comes from submitting the contribution,
   not from the sign-off line.)

If you cannot make the commercial relicensing grant in (2) - for example, your contribution
includes third-party code under an incompatible license - say so explicitly in the PR so we
can handle it appropriately (e.g. keep it clearly attributed and AGPL-only, outside the
commercial offering).

---
**Thank you for building VAF with us!**
