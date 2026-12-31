# Releasing VAF

VAF is distributed over two channels, and every release feeds both:

- **Source checkouts** (desktop/server installs): a git checkout updated in
  place via `vaf update`, which targets the latest **published GitHub Release**
  (a git tag `v<version>`).
- **The PyPI package** (library embedders, and anyone who wants the server
  without Node.js): the same tag also builds and publishes the sdist+wheel to
  PyPI, so `pip install --pre vaf` serves the release. The package carries the
  web interface already built (`vaf/web_ui`, see "The web interface in the
  package" below). pip installs update via `pip install -U --pre vaf`, never via
  `vaf update` (the self-updater refuses non-source layouts).

Cutting a release is therefore the act that makes a new version available to
all clients on both channels.

A source checkout can also be updated from the Web UI (Settings -> Advanced ->
Update and Repair), which spawns the same `vaf update` as a detached process
rather than reimplementing any of it. Everything below therefore applies to
that path too, with one exception: an install that is a source tree but not a
git checkout is refused there and sent to a terminal, because adopting it means
a `git reset --hard` and `vaf update` asks about that in a prompt an unattended
run would answer by itself.

On both paths the restart keeps the kind of VAF that was running. The running
VAF records itself (`~/.vaf/instance.json`, see `vaf/core/instance.py`); the
updater reads that record before the stop, stops that process, and after the
checkout swap starts it again in the same mode, so a windowed desktop app comes
back with its window and tray icon and a headless `vaf start` service stays
headless. Server mode leaves both ends to systemd. The one thing refused is an
interactive `vaf run` session hosting the dashboard, because nobody but the
person at that terminal can start it again.

Because the spawned updater outlives the server that started it, every run also
records how it ENDED in `~/.vaf/update_result.json` (outcome `succeeded`,
`rolled_back`, `recover_needed`, or `failed` for aborts that changed nothing,
plus versions, a finish timestamp, the reason as text and, for a download that failed, as a code). A rollback restarts
the OLD version and clears the in-progress breadcrumb, which from the outside
is indistinguishable from "nothing ever happened" - the result file is what
lets the Web UI (via `last_result` on `GET /api/system/update`) report the
failure instead of waiting forever. The file is cleared when a run begins
and written exactly once at its exit; readers must stay tolerant, since the new
version reads a result the old version wrote (and vice versa).

## Versioning

- Single source of truth: `vaf/version.py` (`__version__`).
- Everything that shows or reports a version derives from it: the CLI (`vaf --version`), the About screen, the backend APIs (`GET /api/version` and the FastAPI app versions), and the MCP handshake. Never hardcode a version string; the web UI fetches `/api/version`.
- Semantic Versioning `MAJOR.MINOR.PATCH`; prereleases use PEP 440 suffixes
  (`a0`, `b1`, `rc1`). Example: `0.1.0a0`.
- The git tag is the version with a `v` prefix: `__version__ = "0.1.0"` → tag `v0.1.0`.
- A tag whose version is exactly `X.Y.Z` is published as a normal release; a tag
  with a prerelease suffix is published as a GitHub *prerelease*.

### Prereleases and `vaf update`

`vaf update` reads the releases **list** (not `/releases/latest`, which excludes prereleases) and
picks the newest **eligible** release. Eligibility defaults to **auto**: a build that is itself a
prerelease (e.g. `0.1.0a0`) tracks prereleases, while a stable build tracks stable releases only.
Override per install with the `update_include_prereleases` config key (`null` = auto, `true` =
always, `false` = stable-only) or per command with `vaf update --pre` / `--stable`. So during the
alpha, clients running `0.1.0aN` see and install newer `aN` releases automatically - without
waiting for a stable `X.Y.Z`.

### When the new version does not support the installed Python

Before it stops VAF or changes anything, `vaf update` compares the Python of the installation
(`venv`) with `requires-python` in the target version's `pyproject.toml`
(`unsupported_python_range` in `vaf/core/update_check.py`). Outside that range it refuses: VAF
goes on running, no file, branch or tag of the checkout changes, and the message names the
Python it found, the range the new version needs and the commands to type. The same reason
stands in `~/.vaf/update_result.json` (outcome `failed`), so the window in the Web UI shows it.
`--tag` is checked the same way, and `--dry-run` shows it as a warning.

The commands stop VAF, put the new version's files in place, run its installer and start VAF:

```bash
vaf stop                              # Windows: .\run_vaf.bat stop
git fetch origin --tags --force
git checkout v<version>
./install.sh                          # Windows: .\install.bat, server: ./install.sh --server
vaf tray                              # Windows: .\run_vaf.bat; server or no screen: vaf start
```

Where `git` is not on `PATH` (the portable one of the Windows installer), the commands name its
full path.

It has to be the new version's installer. An installer replaces a `venv` outside its own Python
range, and the range of the version that is already installed holds the Python it runs on. The
installer also drops the web interface built for the version before; settings, chats and memory
stay. So a release that narrows `requires-python` has to narrow the range in `install.sh`,
`install.ps1` and `scripts/setup_mac.sh` in the same change
(`tests/test_installer_python_gate.py`).

A git checkout reads the file from what git fetched; a dry run and a ZIP install, which may not
fetch into the folder, ask GitHub. A range that is missing or cannot be read never blocks an
update. The check belongs to the version that is installed when the update starts, so
0.1.0a38 and older do not have it (see the
[installation guide](INSTALLATION_GUIDE.md#everyday-commands)).

### The packages are checked before VAF stops

An update installs exactly the package versions of the target release. The order of a run:

1. Fetch the tag into a ref of the updater's own, which goes again at once. No branch, tag or file
   of the checkout changes.
2. Write the release's `requirements.lock`, `requirements-headless.lock`,
   `.github/requirements/pip.lock` and `scripts/install_lock.py` into a temporary folder in the
   venv, and run that script with `--check`: it downloads every package that is not installed yet
   and compares its checksum. VAF goes on running, which on a slow connection can take long.
3. Look whether the checkout is still the one the run began with, write the breadcrumb and stop VAF.
4. Set the local tag to what was fetched, check out that commit, and install the packages from the
   same folder and its download cache, so no file is loaded twice. pip still asks the package index
   for its lists, so this step needs the connection too; without it the run goes back. The folder is removed at the end,
   also after a failure; one that a killed run left behind goes a day later.
5. Web packages (`npm ci`), migrations, version check and start.

A failure in the first two steps ends the run with the outcome `failed`: VAF was never stopped
and nothing changed. A downloaded archive that was becoming a git checkout loses the `.git` folder
of that run again; where the run was killed and could not do that, the next `vaf update` begins the
conversion again. Such a `.git` folder has no branch, and its index is empty or holds exactly the
release the cut off run had fetched. Every other `.git` belongs to a person: files staged there end
the run like local changes, a branch without a commit ends it too, and neither `origin` nor a file
is changed. A leftover `index.lock` also ends the run before the stop. Only one updater runs at a time: it holds `~/.vaf/update.lock` from its start to
its end. A failure after the stop goes back to the old commit and installs that commit's
lock; when that is not possible (no connection), VAF starts again all the same and the message and
the result name the commands that finish it (`by_hand` in the result: `reason`, `commands`,
`folder`, `powershell`, `solve_first` when they help only once the cause in `reason` is gone;
`error` holds the same as text). The same holds for `vaf update --recover`.

A converted archive has no version to go back to. When its run fails after the stop, VAF stays
stopped, the outcome is `recover_needed` and `by_hand` names what finishes the update:
`vaf update --tag <version>` before the new files are there, afterwards the package step and
`vaf update --recover`, which then installs the rest and starts VAF. A killed run writes no
outcome; the next `vaf update` goes on, or names the command that does. A run that finds the newest
version in place but the breadcrumb of a cut off run beside it says so instead of "Already up to
date".

The result carries an `error_code` for an interface that says the reason in the person's own
language, or `null`: `package_checksum` (a file did not match), `package_unavailable` (no file of
a package for this system and Python) or `package_download` (nothing could be loaded). They are
the exit codes 3, 4 and 5 of `install_lock.py`; npm's `EINTEGRITY` is a `package_checksum` too,
while any other failure of npm stays a warning.

The version that is installed runs the script of the version it goes to. So the options `--set`,
`--root`, `--project`, `--cache-dir` and `--check`, the exit codes and the last line of
`scripts/install_lock.py` keep their meaning, and `requirements.lock` and the script keep their
place. A release from before the script (0.1.0a39 and older) is installed with the script of the
running version and its own `requirements.lock`; without a lock for servers, a server gets the full
one. `requirements.txt` and `requirements-headless.txt` keep their place too and stay installable:
earlier versions read them.

### Recovering or pinning a version

- **Resume an interrupted update.** Each update writes a breadcrumb before it
  mutates anything; if it is interrupted (power loss, killed mid-checkout),
  `vaf update --recover` restores the previous version and its packages. If the recovery checkout
  is itself blocked (e.g. by colliding local files), it stops and keeps the
  breadcrumb so you can resolve the conflict and re-run it - it never reports
  success while the tree is in a mixed state.
- **Pin to a specific release.** `vaf update --tag v<version>` updates to that tag
  instead of the latest. Pinning to an older release is a downgrade - the updater
  warns before proceeding.
- **Preview only.** `vaf update --dry-run` prints the planned steps and the
  rollback anchor without changing anything.
  When the installation already runs the newest release it says so, plans
  nothing and points to `vaf update --dry-run --tag v<version>`, which previews
  a specific release.
  Changes the updater itself made to `web/package-lock.json` or
  `web/next-env.d.ts` show as the first planned step; a real update restores
  them only once it is confirmed. With other local changes to tracked files the
  plan leaves that step out and warns instead, because the real update stops
  before it.

## Backward-compatibility rules

- Do not break the public surface (`from vaf import Agent`, `BaseTool`, documented
  config keys) without a `MAJOR` bump and a deprecation note. See
  [../ARCHITECTURE.md](../ARCHITECTURE.md).
- Config migrations are **additive only**: a migration may add keys, never remove
  or rename a key that an older version still reads (a client may roll back). Add
  migrations in `vaf/core/migrations.py`.
- DB schema changes follow the same additive rule. A new **column** on an existing
  model needs no migration - the schema reconcile in `vaf/memory/database.py` adds
  any missing column automatically on the next start (and during `vaf update`). A
  non-additive change (a new index, a rename, a backfill) goes in
  `vaf/memory/db_migrations.py` as an idempotent ordered migration. Changing the
  embedding model to a different **dimension** is a breaking change with no in-place
  migration: the reconcile detects and loudly reports the mismatch, and the memory
  store must be re-embedded/reset. A SAME-dimension model change is invisible to that
  check and equally breaking for retrieval; the per-row `embedding_model` stamp is the
  detector there, and the reembed startup hook migrates the store automatically
  (`vaf/memory/reembed.py`) while queries stay on the old model until it completes.

## Cutting a release

1. Make sure `main` is green in CI and everything intended for the release is merged.
   CI, the release gate and the installers install `requirements.lock`, so what is tested is
   what users get, and a package's fix reaches them only with a release that carries it.
   **Refresh the lock as part of every release**: run the two compile commands of
   [CONTRIBUTING.md](../../.github/CONTRIBUTING.md#dependencies-and-the-lock), the first with
   `--upgrade-package <name>` for every package that has a security release (or `--upgrade`),
   run the checker on both locks, and let CI test the result. Look whether each line of
   `constraint-dependencies` in `requirements-lock.toml` is still needed: it holds a package at an
   older release for some Macs, also when a newer one is out, and no `--upgrade-package` moves it.
   Delete the line, run both compile commands, the first with `--upgrade-package <that package>`
   (without it the old release stays in the lock), and run the checker on both locks. When that
   reports a problem, put the line back and compile both again.
   The daily "VAF CI (newest
   dependencies)" run (`.github/workflows/ci-latest-deps.yml`) shows what such a refresh will
   bring, and it tests what somebody who installs VAF with pip gets: its last run should be
   green, or its red understood (its job summary lists the versions that moved), before you
   tag.
   A security release of a package that cannot wait for the next version is a patch release
   of its own: the same two commands with only that `--upgrade-package`, the checker, a
   `CHANGELOG.md` line, then this list from the top.
   The CI tool locks in `.github/requirements/` (pip, uv, and the build and upload tools
   of the publish jobs) are refreshed here, by whoever cuts the release: Dependabot's pip
   support covers `.txt` files and does not read uv's `.in`/`.lock` pairs, so nothing else
   proposes their security releases. `lock-sync` installs uv from `uv.lock` before it
   compiles anything, and uv's output changes between releases, so the order matters. In a
   throwaway venv, from the repository root:
   - Raise the `==` pins of `pip.in` and `uv.in` when a newer release is out, and
     regenerate `pip.lock` and `uv.lock` with the command in each header.
   - Install pip and uv from the new locks with the two `pip install` lines of
     [CONTRIBUTING.md](../../.github/CONTRIBUTING.md#dependencies-and-the-lock).
   - With that uv, regenerate all seven locks: `requirements.lock` and then
     `requirements-headless.lock` with the commands from CONTRIBUTING; after them
     `requirements-tray.lock` and `docker/tts-multilang/requirements.lock`, each with `--upgrade`
     added to the command in its header, because without it uv keeps every pin that still fits.
     What the tray icon's lock shares with `requirements.lock` stays at the version there. A new
     PyGObject, pycairo or build tool needs one build on a Linux desktop
     (`venv/bin/python -I scripts/install_lock.py --set tray`), a new version in the speech
     container a build of the image and one spoken sentence. Then `pip.lock` and `uv.lock` again (the new uv may write them differently), and `publish.lock` with `--upgrade` added to
     the command in its header. Run the checker, review the diff and commit it.
   - Tag only once `lock-sync` is green on that commit. The green check at the start of
     this step speaks for the commit before it.
2. Bump `vaf/version.py` (the single source of truth) to the new version, and bump
   `web/package.json` to the npm/semver spelling of the same version
   (e.g. `0.1.0a0` -> `0.1.0-alpha.0`, `0.1.0` -> `0.1.0`). The release workflow fails
   the build if the two disagree, so they must stay in lockstep.
   The npm spelling appears in a THIRD place: `web/package-lock.json` carries it
   twice, at the top level and in `packages[""]`. Edit those two fields rather
   than running `npm install` to do it - the installer rewrites the whole lock,
   which is what deadlocked the updater in 0.1.0a7 to a13.
   `tests/test_json_validity.py::test_npm_manifest_agrees_with_its_lockfile`
   fails when the manifest and its lock disagree, so a forgotten lock is caught
   locally rather than in CI.
   Then run `venv/bin/python scripts/bump_version.py --check`. It changes nothing and warns when
   the model prices were last checked more than 30 days ago, or when a model VAF offers is past
   or within 30 days of its shutdown. On a warning, compare `vaf/core/model_catalog.py` with the
   pages its docstring names before the release goes out.
   A fourth place is not a version but moves with one: `web/lib/changelog.ts`
   needs an entry whose `version` matches the new full version exactly, or the
   in-app "what's new" announcement still describes the previous release.
   `tests/test_release_version_places.py` fails when any of the four disagree
   with `vaf/version.py`, including both lock fields, the dated `CHANGELOG.md`
   section the release body is pulled from, and the newest in-app entry. It was
   written after a bump sat unreleased for twenty-one commits: the section and
   the in-app entry for that version described only the work of the day it was
   bumped, and a tag would have shipped everything since with notes naming none
   of it.
   The llama.cpp build ships pinned as well (`vaf/core/llama_server_pin.json`):
   VAF never updates it on its own, so moving to a newer build is a release
   decision. Run `venv/bin/python scripts/pin_llama_cpp.py b<build>` (it records
   the SHA-256 of every asset the launcher may pick from the release API and
   cross-checks them against llama.cpp's provenance attestation, the statement of
   its `release.yml` or, since llama.cpp split building from publishing, of its
   `release-publish.yml`, run from `refs/heads/master`; `--download` additionally
   hashes every asset locally). Then check the build on a machine that runs the
   local model on llama.cpp (provider `local`, `vaf engine llama`, local auto-start
   on): start VAF and send one chat, confirm that `vaf info` prints the pinned
   build "matches the pin" and that the running server answers a local request
   (`curl -s 127.0.0.1:8080/v1/models` names the model; 8080 is the port VAF
   starts llama-server on, `LLAMA_SERVER_PORT` only changes where clients connect),
   and only then commit the manifest with the release. A start with vLLM as the engine
   or with auto-start off never installs llama.cpp, so it checks nothing.
   The speech files are pinned the same way (`vaf/core/speech_assets_pin.json` and the
   speech container's `docker/tts-multilang/models.json`): the Piper archives with the
   digest of their program, one commit of `rhasspy/piper-voices` with every voice VAF may
   fetch (each with its licence and the digest of its `MODEL_CARD`), and the speaker
   recognition and turn-end models (each with its licence). A new voice needs an entry in
   `VOICE_LICENCES` in the script first: read its `MODEL_CARD` at the revision (and record
   its SHA-256 as `card_sha256`), follow a "See URL" to the dataset's own page, and check
   the model it was fine-tuned from; the
   licence must be in `ALLOWED_WEIGHT_LICENCES` and the base in `CLEAN_BASES`
   (`vaf/core/speech_pin.py`, the rule in `docs/legal/THIRD_PARTY.md`, where the voice also
   gets its row). Without an entry the script stops and names the voice, and a voice of
   `SpeechManager.PIPER_VOICES` whose settings the pinned Piper cannot read
   (`host_piper_can_load`) stops it too; such a voice can only go into the container's
   table. A language dropped from the container's table goes into `CONTAINER_RETIRED`, a
   voice dropped from `PIPER_VOICES` into `SpeechManager.RETIRED_VOICES`, so installed
   copies are removed. Refresh both with
   `venv/bin/python scripts/pin_speech_assets.py` (options `--voices-revision` and
   `--smart-turn-revision` take a commit, `main` otherwise). It downloads the six Piper
   archives (138.7 MB), because no digest is published for them, and the ERes2Net speaker
   model (26.5 MB) when GitHub reports no digest for it, and hashes them; nothing is run.
   The Piper pin is trust on first use from an archived (read-only) release; an asset
   updated after its upload is refused.
   So is a new digest for any file the committed manifest already pins at the same URL (a
   Piper archive or its program, a voice, any model, whichever source the digest came
   from), and, across revisions, new weights (`.onnx`) for a voice name the manifest
   already pins: a new revision gives every voice a new URL, so only the comparison by
   path sees a retrained voice. The script lists each old and new digest, labeled
   (archive, program, file; a voice with both revisions), and stops. Find out why the
   published file changed before you rerun with `--accept-changed-digest`, and compare the
   manifest diff against the previous pin before committing it. A `MODEL_CARD` is checked
   differently, at every revision and without an override: each `VOICE_LICENCES` entry
   names the SHA-256 of the card it was reviewed from, and a card with other bytes stops
   the run until it has been read again and its entry (licence, dataset, base and
   `card_sha256`) updated. A committed manifest that exists but cannot be read stops the
   script before anything is fetched, and `--accept-changed-digest` does not get past it:
   restore the committed manifest first
   (`git restore --source=HEAD --staged --worktree vaf/core/speech_assets_pin.json`; this
   discards any staged or unstaged change to the manifest), then run the script again, so
   the new digests are compared with the committed ones.
   Then check it: `speech_tts_engine = piper` with text-to-speech on and `bin/piper/`
   moved away, start VAF and send one message, and confirm a spoken reply and no
   `bin/piper.staging` or `bin/piper.previous` afterwards.
   The vLLM engine is pinned the same way, by version (`PIN` in
   `vaf/core/vllm_server.py`): bumping it is a release decision too. Edit `PIN`, run
   `vaf engine vllm` once on a supported machine (Linux, NVIDIA, compute capability
   7.5 or newer), check that the first start comes up and a tool call works, and
   record the measured download and installed size in
   [VLLM_ENGINE.md](../llm/VLLM_ENGINE.md). Read the new wheel's CUDA version (its
   METADATA's `nvidia-cutlass-dsl[cuNN]` extra, or `readelf -d` on
   `vllm/_C_stable_libtorch*.so` for the `libcudart.so.NN` it needs) and keep
   `CUDA_VERSION` in `vaf/core/vllm_server.py`, `MIN_DRIVER` in
   `vaf/core/local_engine.py` (NVIDIA's CUDA compatibility guide) and the CUDA
   extension the install probe imports (`_PROBE`, the import of
   `vllm/platforms/cuda.py`) true; bump the middle number of `RECIPE_FORMAT` when
   the install command or the probe changes, so environments of the old recipe
   are rebuilt. The environment is installed from the hash-locked tree
   `vaf/core/vllm_requirements.lock`; regenerate it with the PIN, from the repository
   root in a throwaway venv with pip==26.1.2 and pip-tools==7.5.3 (Python 3.13;
   pip-tools is this lock's tool only, `requirements.lock` is made with uv; pip-tools 7.5.3
   does not run with pip 26.2 or newer, so this lane keeps its own pip, not the one in
   `.github/requirements/pip.lock`): edit the `vllm==` line of
   `vaf/core/vllm_requirements.in`, run `pip-compile --allow-unsafe --generate-hashes
   --output-file=vaf/core/vllm_requirements.lock vaf/core/vllm_requirements.in`
   (it resolves metadata and hashes only, nothing is installed; the lock's header then
   shows `--no-index`, which pip-tools 7.5.3 writes itself), then
   `venv/bin/python scripts/check_vllm_lock.py`, which must report 0 problems for
   every supported target; a conflict it reports goes into the input as a constraint
   (the `numpy<2.4` cap is one). `tests/test_vllm_lock.py` refuses a lock whose vllm
   is not `PIN`. The ROCm build (AMD GPUs) is pinned with it: read the variant on
   `https://wheels.vllm.ai/rocm/<PIN>/` and keep `ROCM_VARIANT` and `ROCM_VERSION` in
   `vaf/core/vllm_server.py` true, `ROCM_GFX` in `vaf/core/local_engine.py` from
   `PYTORCH_ROCM_ARCH` in `docker/Dockerfile.rocm_base` at the tag, `MIN_GLIBC_ROCM` from
   the manylinux tags of the index's wheels, `MIN_ROCM` from the build image, and the
   extensions `_PROBE_ROCM` imports (`vllm/platforms/rocm.py`). Regenerate
   `vaf/core/vllm_requirements_rocm.lock` with uv in a throwaway venv (the uv pinned in
   `.github/requirements/uv.lock`, about 3.4 GB of downloads to hash; delete the uv cache
   afterwards): edit the `vllm==` line of
   `vaf/core/vllm_requirements_rocm.in` and run the command written there, then
   `venv/bin/python scripts/check_vllm_lock.py vaf/core/vllm_requirements_rocm.lock`, which
   must report 0 problems for `x86_64 cp312 glibc 2.39`. The ROCm index publishes no
   digest, so the hash of each of its eight packages in the lock is whatever the index
   served when the lock was generated (trust on first use): after regenerating, download at
   least one small wheel of that index (amdsmi or torchaudio) and compare its `sha256sum`
   with the lock by hand. Both checker runs belong to the
   release; `tests/test_vllm_lock.py` refuses a ROCm lock whose vllm is not
   `PIN+ROCM_VARIANT` and any index option inside a lock. The attention plan
   (`attention_plan` in `vaf/core/vllm_server.py`) is read from the pinned sources too:
   re-read the attention selector's priority list (`vllm/platforms/cuda.py`), the Triton
   backend's fp8 check and its quantized KV dtypes
   (`vllm/v1/attention/backends/triton_attn.py`), FlashAttention's fp8 condition, vLLM's
   `has_flashinfer` (`vllm/utils/flashinfer.py`, mirrored by `flashinfer_buildable`) and the
   default of `VLLM_USE_FLASHINFER_SAMPLER` (`vllm/envs.py`), and on a machine without a CUDA
   toolkit switch to vLLM once: the first start must pass.
3. In `CHANGELOG.md`, move the relevant `[Unreleased]` notes into a new
   `## [X.Y.Z] - YYYY-MM-DD` section.
4. Commit (on request) and push to `main`.
5. Tag and push the tag:
   ```bash
   git tag v$(python -c "import vaf; print(vaf.__version__)")
   git push origin --tags
   ```
6. The tag triggers `.github/workflows/release.yml`, which builds the web
   interface on three systems (`release-web-build`, whose Linux leg stages the
   export for the package and hands it over as the artifact `web-ui`), re-runs the
   test gate and, on success, creates the GitHub Release (notes pulled from the
   matching `CHANGELOG.md` section) and then publishes the sdist+wheel to PyPI
   (`publish-pypi` job, which fetches `web-ui` before it builds and refuses to
   upload a dist that does not carry it). Source checkouts update via git; pip
   installs via pip. Nothing extra is done by hand for the web interface.

## The PyPI channel

- **Publishing is tokenless** (Trusted Publishing / OIDC): PyPI trusts this
  repo's `release.yml` running in the GitHub environment `pypi`. There is no
  API token to rotate or leak. First-time setup: the trusted publisher must be
  registered on pypi.org (project `vaf`, owner `Veyllo-Labs`, repo `VAF`,
  workflow `release.yml`, environment `pypi`) and the `pypi` environment must
  exist in the repo settings.
- **PyPI versions are immutable.** A published version can be yanked but never
  replaced - a broken upload burns that version number for good. Rehearse the
  full build+upload round-trip against TestPyPI first: run the manual
  `publish-testpypi.yml` workflow (its trusted publisher lives on
  test.pypi.org with environment `testpypi`), then verify on a clean machine or
  VM without Node.js, not one that already runs VAF (its port 8001 is taken),
  inside a fresh virtual environment, so packages installed there before cannot
  hide one the server extra is missing: `python -m venv vaf-rehearsal`, activate
  it (`source vaf-rehearsal/bin/activate`, on Windows
  `vaf-rehearsal\Scripts\activate`), then `pip install --pre -i
  https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/
  "vaf[server]==<version>"` - pin the rehearsed version: unpinned, pip may
  resolve `vaf` from real PyPI once the project exists there. Then, from that
  environment, `vaf server ui show` must say `built (shipped with the package)`,
  and after `vaf start`, `http://localhost:8001/login` shows the sign-in page (or, on
  a fresh install, the first-account setup). This rehearsal is the only real
  check that `vaf start` runs with the server extra alone (the imports and the
  app were checked with every other package blocked, a live start was not): if
  it needs more, fix the Install section of [EMBEDDING.md](../EMBEDDING.md#install)
  before the release.
- **The build tools come by hash.** `publish-pypi` and `publish-testpypi.yml` install pip
  from `.github/requirements/pip.lock` and build, twine, setuptools and wheel from
  `.github/requirements/publish.lock`, both with `--require-hashes --force-reinstall`
  (pip checks no hash for a version it finds already installed), and build with
  `python -m build --no-isolation`, so no unpinned package enters the job that holds the
  upload token (an isolated build fills its environment from PyPI with no pin and no hash).
  Raise a build or upload tool by editing `publish.in`, pip by editing `pip.in` (the
  publish jobs install pip from `pip.lock` first, so `publish.lock` never moves it), and
  regenerate that lock with the command in its header; `lock-sync` checks it. Who raises
  them and when: step 1 of "Cutting a release". Named boundary: the GitHub Actions
  themselves, the upload action included (`pypa/gh-action-pypi-publish@release/v1`), are
  referenced by moving version tags, as everywhere in `.github/workflows/`; Dependabot's
  github-actions entry proposes their updates.
- **The web interface in the package.** A pip install has no `web/` and no
  Node.js, so the wheel and the sdist carry the static export in `vaf/web_ui`
  (package data `web_ui/**/*`), which VAF serves in a pip install and never
  builds there ([WEB_UI.md](../web-ui/WEB_UI.md#how-the-web-interface-is-served)).
  The Linux leg of `release-web-build`, after its dirty-tree check, runs
  `python3 scripts/stage_web_ui.py`: it refuses an export without `index.html` or
  `login.html` or with a dot file or a link, and a `web/node_modules` that lacks a
  production package the lockfile does not mark optional (the tag stops there, before
  the GitHub Release exists), copies `web/out` to `vaf/web_ui` and writes
  `vaf/web_ui/THIRD_PARTY_NOTICES.txt`, the notices of the npm packages the build
  installed ([THIRD_PARTY.md](../legal/THIRD_PARTY.md)). It uploads the folder as
  the artifact `web-ui` of the same run. `publish-pypi` downloads it into
  `vaf/web_ui` before `python -m build --no-isolation` (which builds the sdist and
  then the wheel from the sdist, so both carry it) and, after `twine check` and
  before the upload, runs `python scripts/stage_web_ui.py --check-dist dist`, which
  refuses unless the wheel and the sdist carry exactly the staged files. The publish
  job runs no Node and no npm: no package's install script runs next to the upload
  token. `publish-testpypi.yml` does the same through its own `web-bundle` job, and
  `web-build` in ci.yml runs the staging rules on every push (into a scratch
  folder). The size, measured on 0.1.0a38: about 22 MB installed, and the wheel
  5.6 MB larger (13.6 MB in all).
  To reproduce a release build locally, in a checkout:
  `cd web && npm ci && npm run build && cd ..`, then
  `venv/bin/python scripts/stage_web_ui.py`, then build into a scratch folder
  (`venv/bin/python -m build --no-isolation --outdir <scratch>`) and check it with
  `venv/bin/python scripts/stage_web_ui.py --check-dist <scratch>`. Remove
  `vaf/web_ui` afterwards: it is gitignored, and a source tree never serves it,
  but a later local build would ship it.
- **Alpha releases need `--pre`**: plain `pip install vaf` resolves
  prereleases only while no stable release exists; documenting
  `pip install --pre vaf` stays correct either way until the first stable.
- **Keep the channels in lockstep**: never tag without the PyPI publish
  succeeding (a stale PyPI package is worse for framework credibility than
  none). If `publish-pypi` fails after the GitHub Release was created,
  nothing has been uploaded yet (the upload is the last step) - first fix
  the cause and RE-RUN the failed job; the version is not burned. Re-tag as
  the next patch/prerelease version only when the tagged commit or the
  built artifact itself is at fault.

## Verifying

- The release appears at `https://github.com/Veyllo-Labs/VAF/releases`.
- PyPI shows the new version at `https://pypi.org/project/vaf/`, and
  `pip install --pre "vaf==<version>"` works from a clean environment.
  There, after `pip install --pre "vaf[server]==<version>"`, `vaf server ui show`
  says `built (shipped with the package)`; best on a machine without Node.js.
- `gh api repos/Veyllo-Labs/VAF/releases` lists it (the first entry is the newest). Note
  `releases/latest` only returns **stable** releases, so during the alpha it stays empty.
- On any installed checkout, `vaf update check` reports the new version (a `0.1.0aN` build sees
  newer prereleases automatically; see *Prereleases and `vaf update`*).
