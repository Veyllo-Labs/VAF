# Embedder contract suite (breaking-change tests)

This directory pins the public embedding contract of VAF - the surface
documented in [docs/EMBEDDING.md](../../docs/EMBEDDING.md) under "What is and
isn't stable" - as executable tests. A failure here means the promised
surface changed: for VAF's own CI that is a breaking change to either revert
or ship deliberately (with the matching EMBEDDING.md edit, a CHANGELOG entry
and an updated pin in the same commit); for an embedder it is the early
warning that an upgrade will break their integration.

## What is covered

One file per contract module:

| File | Pins |
|---|---|
| `test_contract_facade.py` | `vaf.__all__`, lazy exports, `__version__` |
| `test_contract_agent.py` | `Agent` construction, signatures, eager validations, `VAF_NONINTERACTIVE` |
| `test_contract_coreagent_surface.py` | `CoreAgent` documented signatures (subset pins) |
| `test_contract_tool_caller.py` | `ToolCaller.execute()` pipeline, return prefixes, events, gate, the allowed set |
| `test_contract_allowlist.py` | `set_account_allowlist_resolver` contract, and `account_allows_tool` (its read side, for surfaces that list tools) |
| `test_contract_basetool_and_jail.py` | `BaseTool` declarations, `file_access` TypeError, `self.log`, `changed_since_asked`, `first_contact_confirmed`, `user_jail`, `jail_allows`, `walk_allowed`, `is_vaf_state`, `open_for_write` |
| `test_contract_path_jail.py` | `contained_path`, `safe_entry_name`, `PathEscape`: a symlink inside the root does not lead out, a missing path still gets an answer, one exception type; `is_remote_path`: share and device spellings in either separator convention; `is_overlong_path`: True past 4096 characters, every character counted, and `contained_path` (4096) and `safe_entry_name` (255) refuse longer text as one more `PathEscape`; `describe_error`: an OS error's `os.strerror(errno)` and never the path it quotes nor a strerror the raiser wrote, another module's OSError text withheld (an HTTP error keeps its status code), other errors unchanged, one WARNING record of bounded length when it withholds, never raises, not even for a hostile `__str__`, class name or log handler (fuzzed over a seeded corpus) |
| `test_contract_markers_and_slim_import.py` | `vaf.markers` values, `import vaf` stays cheap |
| `test_contract_error_reply.py` | `is_error_reply`: the two failure shapes `run()` and `chat_step` hand back as text, anywhere in the text, the bare status a cleanup stripped, and a real answer |
| `test_contract_strip_think_blocks.py` | `strip_think_blocks`: the three marks (`<think>` and `<thinking>` in any case, `<redacted_reasoning>`), a block closing at its first closer or greedy at the last, an unclosed opener cutting to the end, stray closers dropped, the result stripped, a falsy input as it is, never raising on a string, the engine function itself |
| `test_contract_terminal_text.py` | `terminal_text`: what it removes (a complete escape sequence as a whole; then C0 but tab and newline, DEL, C1, the bidi controls, lone surrogates) and keeps (printable text, zero-width characters), an unterminated sequence losing only its control characters, `None` and non-strings; `own_links_as_labels`: VAF's own file link becomes its path, a foreign, host or mismatched link and every other character are kept, `None` and non-strings, the engine function itself |
| `test_contract_turn_status.py` | `last_turn` on `Agent` and `CoreAgent`, `TurnStatus`, `stored_turn_copy`, `returned_turn_copy`, `model_text`: a clean turn, a failed turn, a stop that never streamed, a turn that answered before a later round failed, the caller's own cleanup, `run()`'s return value holding no failure, a returned answer stored without its control head (a `SYSTEM_LOG_ONLY` notice as a failed turn), a turn a tool ended (`closed_by_tool`), and a reply the agent took back in neither the return value nor a transcript whose object carries `clear(keep="")` |
| `test_contract_document_text.py` | `document_text` signature, the `DocumentText` fields, a path and an open file, its errors with no path in them, nothing of the web stack loaded, missing-extra ImportError before file access |
| `test_contract_pdf_extract.py` | `extract_pdf_markdown` signature, result dict, missing-extra ImportError |
| `test_contract_work_folder.py` | `work_folder` and `current_work_folder`: the facade names, a tool of your own in two projects, the `ValueError` cases, nesting, threads, lazy import |
| `test_contract_workbook.py` | `open_workbook` and `read_workbook` signatures (options keyword-only), the three modes, the `WorkbookModel` fields and its plain JSON, `OfficeFileUnreadable` a `ValueError` naming no path, the facade names as the engine objects, no openpyxl on `import vaf`, missing-extra ImportError before file access |
| `test_contract_session_turn_context.py` | session/turn context API (`vaf.core.subagent_ipc`) |
| `test_contract_entry_points.py` | the `vaf.tools` entry-point group loader |
| `test_contract_project_git.py` | `run_project_git`: the call shape, the `CompletedProcess` result, a caller's own leading `-c` kept, the repository's config choosing neither hooks, filters nor the work tree, a `.git` file refused unless `linked_worktree=True`, never raising |
| `test_contract_code_audit.py` | `code_audit`: the `ask` parameter, verified findings with fix prompts, the completion contract (`status`, `exit_code()`) |
| `test_contract_environments.py` | `EnvironmentManager` / `get_environment_manager`: the kinds, the network profiles, `EnvironmentRefused`, the documented signatures |
| `test_contract_revocation.py` | `revoke_account` / `restore_account` / `stop_account_work` / `stop_session` / revocation listeners, and the standing-grant read and undo |
| `test_contract_account_end.py` | `begin_account_end` / `ended_accounts` / `delete_kept_data` / `resume_account_ends` / `add_account_end_step` / `AccountEndError`: the record before anything is touched and its `withdraw`, an account that still stands refused, `finish` with its keys and the entry it leaves, the step of the application with its choice and what it leaves, kept data deleted later, the machine owner refused, an unfinished end finished by the next start |
| `test_contract_events.py` | `vaf.AgentEvent`, `vaf.add_event_listener` / `remove_event_listener` and the same pair on `Agent` and `CoreAgent`: the event's nine fields in order and frozen, one parameter `listener`, `TypeError` for what cannot be called synchronously, twice is once, an absent remove is nothing, a listener added before the engine exists is replayed, delivery order (sink, the agent's listeners, the process's), a copy per listener, a raising listener skipped, a removed listener hears nothing more; `vaf.announce_file` / `vaf.announce_document`: their signatures, resolving without the engine or the web stack, `file_created` and `document_ready` with their `data` keys in order, nothing without a session or a path, never raises, `vaf.announce_file` recording the file on a VAF session of that id and on nothing else; a live view of VAF's own agents (`coder_state`) reaching the listener with its state as `data`; a round the agent takes back (the empty-response retry) reaching the agent's listener as `clear_last_assistant` with `data` `{"round": n}` and the stamp of that round's `round_start`, and none during a thinking run; `vaf.announce_change`: its signature `(user_scope_id, signal)`, resolving without the engine or the web stack, the closed set `CHANGE_SIGNALS`, one event with empty `data`, the account and no chat, nothing without an account or for another signal, never raises, and a change for another account inside an agent's tool call heard by the process's listeners only |
| `test_contract_confirmation.py` | `wait_for_confirmation` / `answer_confirmation` / `pending_confirmation` / confirmation listeners / `ConfirmationNotice`: the documented signatures, one question per chat answered from another thread by its id (a wrong id changes nothing, a second question while one is open is cancelled), a `functools.partial` with `timeout=` keeping the routing keywords, the listeners hearing it asked and answered with its chat and account, `stop_session` ending the wait, nothing opened without a chat, and `set_confirmation_responder` accepting a callable or `None` only |
| `test_contract_scripted_backend.py` | `vaf.ScriptedBackend`: the facade name, `import vaf` loading neither it nor the backend manager, `backend` as the last keyword-only parameter of `Agent` and `CoreAgent`, TypeError at construction for anything else, the constructor, `tool_call`, `failure` and the three record types, an offline turn that runs a tool and answers, a script that runs out failing the turn, `complete()` answered by `aside` without taking a step, one backend serving one agent |
| `test_contract_voice_turn.py` | `VoiceTurnEngine` driven from the facade only (no `vaf.core` import, nothing patched): one turn with an injected `transcribe` and a scripted reply layer (`backend=vaf.ScriptedBackend([...])`), exactly the five documented initial state keys, the reply as one streamed round, `backend` as the last keyword-only parameter with default None, TypeError at construction for anything but a `ScriptedBackend`, one backend serving one engine or one agent both ways round, the documented `TurnOutcome` fields, and an engine module whose top level stays stdlib and never speaks or enqueues |
| `test_contract_rate_window.py` | `RateWindow`: the facade name, the documented signatures, lazy import, `take` all or nothing with a per-call `limit`, `refund` and `used` |

The suite is offline by design: no network, no API keys, no Docker, no model
downloads, and no writes outside pytest temp directories. Internals under
`vaf.core.*` are deliberately NOT pinned beyond the names EMBEDDING.md itself
documents - a test here that blocks an internal refactor is a bug in the
test. Where a test must reach past the facade (an isolation fixture, the
entry-point loader seam), the import carries a comment saying so.

## Running it as an embedder (vendoring)

Copy this directory out of the VAF tag you built against and run it in your
own CI against every VAF version you consider upgrading to:

```bash
# once, at adoption time (pin the tag you build on):
git clone --depth 1 --branch <your-pinned-tag> https://github.com/Veyllo-Labs/VAF.git
cp -r VAF/tests/contract ./ci/vaf_contract

# in CI, against the candidate upgrade:
pip install --pre "vaf==<candidate-version>"
python -m pytest ./ci/vaf_contract -q
```

Do NOT re-copy the directory when you upgrade the package: the point of the
vendored copy is that it encodes the contract of the version you BUILT
against, so a newer VAF that breaks it fails your CI. Re-vendor only when you
deliberately adopt a new baseline (and re-read the EMBEDDING.md diff when you
do).

Three mechanics worth knowing:

- The suite detects that it runs outside the VAF repo (no parent
  `conftest.py`) and then isolates `HOME`, `USERPROFILE`, the XDG/Windows
  store variables and `VAF_LOG_DIR` at collection time, so nothing touches
  the CI user's real home or config directories. Run it in a fresh pytest
  process without plugins that import `vaf` earlier.
- Every test runs with `VAF_NO_LOCAL_INFERENCE=1`, in its own process and
  the ones it starts: no test downloads a local model or starts its server,
  also when an agent loses its scripted model to a regression.
- Run it from a working directory that does not contain a `vaf/` source
  tree, or that tree shadows the installed package under test.
- Keep the copied directory's name a valid Python identifier (`vaf_contract`,
  not `vaf-contract`): the directory is a package (`__init__.py`), which is
  what keeps its `conftest.py` from ever shadowing your project's own
  top-level conftest.

## Keeping it current (VAF maintainers)

The suite runs as part of the normal repo test run, so drift is caught
mechanically, not by review discipline:

- `test_contract_facade.py` pins `vaf.__all__` exactly. Adding a facade
  export fails the suite until the export gets its contract tests and its
  EMBEDDING.md section - that is the update reminder, by design.
- When a documented behavior changes deliberately, the pin here, the
  EMBEDDING.md sentence and the CHANGELOG entry change in the same commit.
  A contract-test diff IS the machine-readable list of breaking changes for
  a release.

House rules for new tests here: public imports only (facade plus the
`vaf.core.subagent_ipc` names EMBEDDING.md documents); every deeper import
needs a justifying comment; pin error strings by prefix/substring, never by
full prose; marker VALUES are exact contract; everything must pass both
in-repo and vendored (`STANDALONE` mode in `conftest.py`).
