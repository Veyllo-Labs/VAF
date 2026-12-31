# Built-in Tools Catalog

The tools the **main agent** loads by default, grouped by area. Generated from the live
tool registry (`Agent.tools`, populated by `_load_tools()` in
[vaf/core/agent.py](../../vaf/core/agent.py)); 141 tools, counted from a freshly
constructed chat agent rather than from this list's own history. The **Coder sub-agent**
additionally loads `coder_only` file/shell tools (e.g. `bash`, `codesearch`) that are
not in this list; `move_file` belongs to the librarian and to workflow steps, and keeps to
the caller's own files like `write_file`. Some tools only do anything once their
integration is connected (GitHub, email, calendar, WhatsApp, …).

The coder does **not** get this whole catalogue. It is offered the whitelist in
[vaf/core/coder_tools.py](../../vaf/core/coder_tools.py) (`CODER_ALLOWED_TOOLS`): files,
code, git, shell, tests and lookups, with mail, messengers, calendars and contacts
deliberately absent. Adding a tool here therefore does not put it in front of the coder;
that takes an entry in the whitelist, or the `coder_tool_allowlist_extra` config key. See
[CODER_ARCHITECTURE.md](CODER_ARCHITECTURE.md) for why it is a whitelist and not the
exclusion list it used to be.

`Perm` is the tool's `permission_level`: **read** (safe), **write** (changes state, no
prompt by default), **dangerous** (always confirmed), **system** (internal plumbing). See
the contract in [vaf/tools/base.py](../../vaf/tools/base.py) and
[TOOL_ROUTER_ARCHITECTURE.md](TOOL_ROUTER_ARCHITECTURE.md). To regenerate this
list, enumerate `Agent.tools` after constructing a `CoreAgent`.

## Web & research

| Tool | Perm | What it does |
|------|------|--------------|
| `web_search` | read | Search the web; auto-fetches page content for extraction. Result pages are read through `search.fetch_page_text`, the one page reader web_search, `research_agent` and the coder's deep search share, behind the destination guard (`vaf/network/egress.py`): a result on this machine or at the cloud metadata service is skipped, not read. |
| `webfetch` | read | Fetch a URL and convert it to readable Markdown. `prompt` reads the page for a question in a model call of its own (`search.answer_from_page`, the reader `web_search` uses per result page) and returns only the answer, so a long page stays out of the conversation. Fetches through the destination guard (`vaf/network/egress.py`): never this machine (where a tokenless request is the owner) or the cloud metadata service; the LAN is reachable while `egress_allow_private_hosts` is on (the default) and refused when it is off; each redirect is judged again, and a refusal is the security event `egress_blocked`. |
| `download_file` | write | Save a file from a URL as-is: relative `save_to` = the chat's workspace, a folder keeps the file's name. At most 500 MB, never a partial file; a missing folder is made once the server has answered, and a download that fails leaves none behind. `file_access = "write"`: nothing lands outside the caller's own tree, and nothing in VAF's own data. Its own tool so that reading a page stays a read; not offered to a thinking run, which must not create files. Fetches through the destination guard (`vaf/network/egress.py`): never this machine (where a tokenless request is the owner) or the cloud metadata service; the LAN is reachable while `egress_allow_private_hosts` is on (the default) and refused when it is off; each redirect is judged again, and a refusal is the security event `egress_blocked`. |
| `research_agent` | read | Deep multi-section research sub-agent (10+ sources). Up to 4 in one round run side by side and arrive together (API mode; [SUBAGENT_IPC.md](SUBAGENT_IPC.md)). |
| `browser_agent` | write | Drive a real Chromium browser for multi-step web tasks. Kept off messaging channels; from the Veyllo App each call asks on the account holder's device first. |
| `render_check` | write | Open a URL or workspace HTML file in the sandbox browser once and report page errors, console output, failed requests, requests to other hosts, rendered text and a screenshot. Kept off messaging channels; from the Veyllo App each call asks on the account holder's device first. |
| `repair_report` | read | Regenerate empty/too-short sections of an HTML report. |

## Files & filesystem

| Tool | Perm | What it does |
|------|------|--------------|
| `read_file` | read | Read a file (text, PDF, Word, Excel, PowerPoint, …). Budgets its own result (deliverable exemption): large text returns a first window plus a heading index with line numbers, continued via `start_line`/`end_line`; PDFs via `first_page`/`last_page`. Excel (`.xlsx`, `.xlsm`): every sheet as Excel shows it, with formulas; one sheet with `sheet`, rows with `start_line`/`end_line`. Formulas without a saved value (a workbook a script wrote) are calculated with LibreOffice for the read (`calculate="on"`, setting `workbook_recalc`), never written into the file, and the text says the values are VAF's or why they stay empty. VAF's own data (messages, mail, contacts, key files, MCP servers, grants; in Docker mode the configuration folder) is refused for everyone, the owner included; skills, workflows and custom tools stay readable. |
| `edit_file` | write | Change only specific parts of an existing file by exact search/replace, instead of rewriting it. Refused inside VAF's own data and the home directory's configuration, like `write_file`. |
| `write_file` | write | Write a single file (create/overwrite); binary files via `content_base64` (e.g. sandbox-rendered images). Relative paths land in the chat workspace; non-admin users are jailed to their own `VAF_Projects/<uid8>`. VAF's own data (`~/.vaf`, the data and the config directory: custom tools, skills, workflows, MCP servers, grants) is refused for everyone, the owner included; those are changed through `create_agent_tool`, `create_skill`/`update_skill` and `create_agent_workflow`. The home directory's configuration (dot files and folders such as `~/.bashrc`, `~/.config`, `~/.local`, autostart entries, launch agents, the Windows app-data folders) is refused for everyone as well; it is changed in a terminal or with `host_bash`, which asks first. The coder's `move_file` follows the same rule. |
| `find_files` | read | Find files by glob pattern, recursively. Like every tool that walks a folder, it leaves out what `read_file` would refuse and says how many entries that were. |
| `list_files` | read | List files in a directory. |
| `tree` | read | ASCII tree of a directory structure. |
| `librarian_agent` | write | Sub-agent for file system / storage / retrieval; no delete capability - deletion tasks are refused with an explicit capability statement. Up to 4 in one round (reviewers with different focus) run side by side and arrive together (API mode; [SUBAGENT_IPC.md](SUBAGENT_IPC.md)). |

## Documents (create, edit, view)

| Tool | Perm | What it does |
|------|------|--------------|
| `document_agent` | write | Sub-agent for large structured documents (contracts, reports). |
| `document_writer` | write | Create simple structured documents (letters, templates) as `.txt`/`.md`/`.docx` only; other extensions are rejected with a redirect to `write_file`/`coding_agent`. |
| `edit_spreadsheet` | write | Create or change an Excel workbook (`.xlsx`, `.xlsm`) with a list of operations applied to one load and saved once, all or nothing: values and formulas, formats, merges, widths and heights, new and renamed sheets, inserted rows with every reference moved as in Excel, frozen panes (`vaf.edit_workbook`, in the workbook worker). `file_access = "write"`: the result lands in the chat's workspace, an own file in place (revision-safe), any other file never written but copied to `<stem> (bearbeitet).xlsx` there, and an own file whose save would lose shapes, slicers or threaded comments to that copy beside it. Formulas that fetch from the network or run a program on opening, references to other workbooks or paths, DDE, a `HYPERLINK` to anything but one plain web, mail or in-workbook address, hidden characters, `;` between arguments and a German decimal comma are refused, each with what to do instead. A new file is made only by a call that writes values. After the save every formula is recalculated with LibreOffice (`WorkbookEdit.recalc`, setting `workbook_recalc`) and the answer reports formula errors with their cells (the call's own first, with what each error usually means and to fix the cell where it starts first, the sheet names framed as data from the file), or says why formulas stay empty and what to do next. The answer carries the readback of the changed rows with their values (the `workbook_text` layout, en); reading stays with `read_file` (`sheet=`, `start_line=`). The file appears as a chip in the chat. See [EXCEL_WORKBOOK.md](../documents/EXCEL_WORKBOOK.md#editing-edit_workbook). |
| `document_editor` | read | Open a document in the editor panel for the user; one answer for every path outside the caller's own data. |
| `document_viewer` | read | Open a document in the viewer panel. |
| `analyze_image` | read | Take a closer, targeted look at an image the user attached OR an image file of the person's own (`image_path`: a path relative to the chat workspace, e.g. a sandbox-exported chart, or an absolute one, e.g. a saved screenshot). `file_access = "read"`: exactly the files `read_file` may read, and `read_file` itself points an image at this tool instead of returning its bytes. Re-runs the vision backend on demand - see the vision section in [API_INTEGRATION.md](../llm/API_INTEGRATION.md). Offered on every chat turn whenever a vision backend exists (no setting); in the coder a relative `image_path` means its project, like its other file tools. |
| `replace_editor_selection` | write | Replace the marked selection in the open editor. |
| `replace_editor_text` | write | Replace an exact snippet in the open editor. |
| `report_filename` | read | Generate a report filename in the Documents folder. |

## Memory & knowledge

| Tool | Perm | What it does |
|------|------|--------------|
| `memory_save` | write | Save information to long-term RAG memory. Refuses a near-duplicate once, naming the existing memory: the model then updates it via `memory_update` or insists with `confirm_new=true`. |
| `memory_update` | write | Update an existing long-term memory in place (full new text, re-embedded); the id comes from `memory_search` or `memory_save`'s duplicate notice. |
| `memory_tidy` | write | On the user's clear yes (typically to the background run's tidy offer): `merge` folds near-duplicate memories into one (the kept one gets the union of the tags and optionally a new text, the others are soft-deleted and marked `merged_into`), `retag` replaces one tag spelling with another on this user's memories. General lane only: documents, chat namespaces, Front Office knowledge and rows stored on another agent's request are refused. Loaded by a chat agent only (never by a background run, an automation or an agent without a run kind), refused on another agent's request, gated by the proactive-reply mutation gate; its answers name no memory id. |
| `memory_search` | read | Search long-term RAG memory, and the caller's other chats for where a topic was discussed (two labelled sections; the chat half needs no database and still answers during an outage). Each memory snippet names its `memory_id` for `memory_update`. |
| `add_memory` | write | Add a note to short-term session memory, in a project folder you may work in (`base_dir`). |
| `learn_document` | write | Learn a document into long-term memory. |
| `learn_attached_knowledge` | write | Persist attached Web UI documents into memory. |
| `update_codex` | write | Save a pattern/convention to the project Codex, in a project folder you may work in (`base_dir`). |
| `checkpoint_context` | system | Archive history and reset context after a major step. |

## Working memory, intent & identity

| Tool | Perm | What it does |
|------|------|--------------|
| `update_working_memory` | system | Update notes / plan / tasks that persist across turns. |
| `update_intent` | system | Update the primary session goal/task. |
| `add_task` | system | Add one pending task (prefer `update_working_memory`). |
| `update_user_identity` | write | Update who the current user is and their preferences. |
| `ask_user` | system | Ask the user ONE question, optionally with `options` to pick. In a chat it ends the turn (`ends_turn`): the question is the answer, the options become buttons in the web chat and a numbered list elsewhere, and the reply is the next message. In a thinking run or a scheduled automation it is delivered and tracked as a request instead ([Thinking-Mode.md](Thinking-Mode.md)). Offered on every chat turn. |

## Code & execution

| Tool | Perm | What it does |
|------|------|--------------|
| `coding_agent` | write | Autonomous code-generation sub-agent. With `environment` (or when one exists for the project folder) it works inside that sandbox environment: `bash` there with the environment's network, a dev server in the background, one command as root for system packages. With `deploy_to` (`user@host:/folder`, or `ftps://user@host/folder` for a web space; only when the user asked) it gets `ssh`, or `ftp`, for that one server the user already confirmed; without it, neither. With `resume=true` and `project_path` it continues the unfinished plan stored in that folder (its original request and open tasks, failed ones retried), as an answer with open tasks recommends (that call also names the run's `deploy_to` when it had one); without `resume`, a task text that differs from the stored request plans fresh, and a folder with no unfinished plan is refused and left unchanged. |
| `code_audit` | read | Review a project's code change like a code reviewer: real bugs, security problems and risky changes, each proven against the code before it is reported, with a fix prompt. Read-only and inside the account's file jail; the result tells the agent to show the findings and ASK whether the coder should fix them, and to change nothing before a yes. The coder runs the same review after every commit in its own loop. See [CODE_AUDIT.md](CODE_AUDIT.md). |
| `create_agent_tool` | system | Create/update a Python tool the agent can use immediately. |
| `python_sandbox` | write | Run Python in the caller's own scratch environment (a Docker container of their own); `export_files` copies produced artifacts (images, PDFs) into the chat workspace after the run. Waits 120 s by default, at most 600; a run stopped at its limit returns everything it printed so far. `background=true` starts long work and returns at once; the chat gets the output and exit code as a new message when it ends, and `host_process` reads or stops it before then. |
| `sandbox_manage` | write | Create, list, stop or delete a sandbox environment: a container of the caller's own to run, install and test code in. `temporary` is removed whole 24 h after its last use; `project` stays and mounts a project folder at `/workspace`: the caller's own, or a new one in the chat's project area when none is given; the answer names the `coding_agent(project_path=..., environment=...)` call that puts the coder to work in it. Network `none`, `registries` (package registries through a filtering proxy) or `open`, capped by the admin's `sandbox_env_network_max`. Like every `sandbox_*` tool, kept off messaging channels; from the Veyllo App each call asks on the account holder's device first. See [SANDBOXING.md](../security/SANDBOXING.md#sandbox-environments). |
| `sandbox_exec` | write | Run a shell command in one of the caller's environments; `background=true` starts a dev server or another long-running command, read and stopped through `host_process`, and the chat is woken when it ends. |
| `sandbox_files` | write | Read, write or list files inside one of the caller's environments. |
| `sandbox_preview` | write | One look at a page an environment serves or holds (`localhost` is the environment itself): a screenshot saved into the chat workspace and shown in the chat, console output, page errors, rendered text. Taken by `chromium-headless-shell` inside the environment, so no browser container joins its network and no port is opened. |
| `sandbox_transfer` | write | Copy files between an environment and the caller's own folders (`copy_in`, `copy_out`); the host side runs through `is_safe_path` and the write jail, and only regular files and folders arrive. |
| `python_exec` | dangerous | Run Python on the host (no sandbox) - confirmed in the chat: "only this time" runs that one call (the funnel hands the confirmation over as `_call_confirmed`, `accepts_call_confirmation`), "for this chat" and "always" keep it allowed. The tool re-checks on its own because a workflow step and the coder run it without the gate; there only a stored "always" or the person's "for this chat" grant for that chat lets it run. Stored credentials as `os.environ["VAF_SECRET_<NAME>"]`, like `host_bash`. Code that moves files over FTP (ftplib, an `ftp://` address) is refused before the trust check and pointed at `ftp`. Code with a string naming a network share or Windows device path is refused where nobody confirmed the call (the coder, a workflow step), like `host_bash`. Refused on messaging channels in the chat, like `host_bash`, also with `channel_tools_unrestricted` on; from the Veyllo App each call asks on the account holder's device. See the host-execution line in [EMBEDDING.md](../EMBEDDING.md). |
| `run_tests` | read | *(coder-only)* Run the project's tests in the isolated sandbox and return the real pass/fail. Also the way to the project's own linter or type checker (`npm install && npx eslint .`). |
| `linter` | read | *(coder-only)* Check files or a folder: Python (ruff), the syntax of JavaScript (`node --check`), Java (javac). Works on a copy and runs nothing of the project; ESLint and TypeScript checks belong into `run_tests`. |
| `host_bash` | dangerous | Run a shell command on the HOST for host/docker tasks. An account permission, outside the file jail. It may install a program the task needs without asking; its description tells it to use what is already installed first, take the package manager or the official source at a fixed version, verify a published checksum, stay under the home and report what it installed (deliberate: installing is part of the agent's work, the guidance is about the source, not a second gate). In the chat the person answers once / for this chat / always; the coder and workflow steps run it without asking, and there (and on a direct `run`) a command naming a network share or Windows device path (`\\server\share`, `\\?\UNC\...`, `file://server/...`) is refused, because on Windows opening a share on another computer sends the account's login to it; in the chat the dialog names it ("share path") and a yes runs it. The main agent's direct call is hard-blocked on remote channels (Telegram/WhatsApp/Discord), also with `channel_tools_unrestricted` on: dangerous and restricted on channels means it needs a person. From the Veyllo App, the account holder's own device, each call shows the whole command on a card there and runs only after a Yes. `background=true` starts it detached and returns an id; the chat is woken when it ends. A credential the person stored is written as `$VAF_SECRET_<NAME>`: the command gets exactly the ones it names, and their values are removed from the output ([CONNECTIONS.md](../integrations/CONNECTIONS.md)). `ssh`, `scp` and `sftp` are refused here and point at the `ssh` tool, which keeps each account's key and servers apart; `ftp`, `lftp`, the `ncftp` tools and `curl`/`wget` with an `ftp://` or `ftps://` address are refused and point at the `ftp` tool. |
| `store_credential` | system | Store a password, token or login the person gave in the chat under a NAME in their own credential store. The argument is declared secret (`secret_args`): never logged, and after the call removed from everywhere VAF keeps the chat ([CONNECTIONS.md](../integrations/CONNECTIONS.md)). No confirmation and no plan gate: every round the value waits, it travels with the conversation. |
| `host_process` | write | The handle on this chat's background commands, from `host_bash` and from `sandbox_exec(background=true)` and `python_sandbox(background=true)`: `list`, `log` (end of the output), `write` (a line to its input; host commands only), `stop` (the whole tree). Visible only to the chat and person that started them. Kept off messaging channels; from the Veyllo App each call asks on the account holder's device first. |
| `ftp` | dangerous | Files on ANOTHER machine over FTPS (or plain FTP when written `ftp://`): `list` a folder, `upload` a file or a folder, `download` a file, `delete` one, `read` part of a file (a negative `offset` counts from the end, at most 64 KB) and `stat` one (size, modification time). Building something and putting it on a web space is the coder's job (`coding_agent(deploy_to="ftps://...")`). Each account has its own confirmed servers; the first connection is asked, a changed certificate refused; the password is a stored credential's NAME (`login_credential`), and a stored host, login or port is written `$NAME` inside `server` (`ftp://$FTP_USER@$FTP_HOST:$FTP_PORT`). Not over messaging channels (from the Veyllo App each call asks on the account holder's device, the first connection's question included); a regular account only when its allowlist names it. |
| `ssh` | dangerous | Work on ANOTHER machine over SSH: `run` a command, `upload` a file or a folder, `download` a file, `install_key` once. Building something and putting it on a server is the coder's job (`coding_agent(deploy_to=...)`); `ssh` is for server work that builds nothing. Each account has its own key (encrypted by OpenSSH, its passphrase in the account's credential store) and its own list of servers; the machine owner's `~/.ssh` is never used. A password is passed by NAME (`login_credential`), never as a value; `as_root` runs through sudo. Confirmed in the chat, not silenced by a trusted folder; the FIRST connection to a server is always asked and a changed server key is refused. Not over messaging channels (from the Veyllo App each call asks on the account holder's device, the first connection's question included); a regular account gets it only when its allowlist names it. The remote command is checked with the `remote` profile. See [CONNECTIONS.md](../integrations/CONNECTIONS.md), "SSH to your servers". |

> **Two different shells.** The coder's `bash` (`coder_only`) runs inside a kernel jail
> (bubblewrap): full access to its project workspace, but VAF's source, `~/.vaf`, secrets and
> the host docker socket are structurally out of reach, and network is unshared. Bound to a
> sandbox environment it runs in that container instead, with the environment's network, a
> background dev server and the root lane for system packages; a login to or an upload onto
> another machine is refused there, so the deploy pin holds. Host/docker
> work is `host_bash`, which runs unsandboxed on the host: asked in the chat, unattended in
> the coder and in workflow steps, and never called directly by the main agent from a remote
> channel.
> See `docs/security/SANDBOXING.md` § "Shell execution surfaces" for the confinement details.

## Workflows & skills

| Tool | Perm | What it does |
|------|------|--------------|
| `create_agent_workflow` | system | Plan and run multi-step workflows. |
| `execute_workflow` | write | Run a specific workflow by ID. |
| `list_workflows` | read | List available workflows. |
| `use_skill` | read | Load the full instructions for a named Skill. |
| `list_skills` | read | List the Skills visible to the user; flags the ones they own. |
| `read_skill` | read | Show a visible Skill's raw SKILL.md source (inspect before editing). |
| `create_skill` | write | Create a new private Skill owned by the user (safety-scanned). |
| `update_skill` | write | Edit a Skill the user owns. |
| `delete_skill` | dangerous | Delete a Skill the user owns. |
| `list_tools` | read | List all tools available to the model. |
| `search_tools` | read | Search the tool catalogue by keyword; top matches include the call signature. |

## Automations, timers & planner

| Tool | Perm | What it does |
|------|------|--------------|
| `create_automation` | write | Schedule a prompt to run at a clock time/frequency, or with `frequency: on_event` when something happens in an agent room (`trigger_room` plus `trigger_match` or `trigger_emoji`). An `output_path` outside the account's own data is refused ([AUTOMATIONS.md](../platform/AUTOMATIONS.md)). |
| `update_automation` | write | Modify an existing automation; `output_path` as in `create_automation`. |
| `delete_automation` | write | Move an automation to trash (recoverable). |
| `restore_automation` | write | Restore an automation from trash. |
| `list_automations` | read | List scheduled automations (with today-status). |
| `read_automation` | read | Read one automation's full details. |
| `list_trash` | read | List automations in trash. |
| `add_automation_note` / `list_automation_notes` / `delete_automation_note` | write/read/write | Notes shown in the calendar window. |
| `add_automation_todo` / `list_automation_todos` / `delete_automation_todo` | write/read/write | To-dos shown in the calendar window. |
| `set_timer` | write | Schedule a short one-shot timer that fires in this chat. Kept off messaging channels; from the Veyllo App each call asks on the account holder's device first. |
| `schedule_reminder` | write | Persistent one-shot reminder: stored as data, delivered verbatim at fire_at on the user's main messenger by the scheduler (no agent run). |
| `cancel_timer` | write | Cancel a pending timer. |
| `list_timers` | read | List pending timers. |

## Calendar & contacts

| Tool | Perm | What it does |
|------|------|--------------|
| `create_calendar_event` | write | Create an event in the VAF calendar; mirrored into the connected Google or Outlook account unless `internal_only`. Links a contact, sets a reminder. |
| `update_calendar_event` | write | Update an event (title, time, location, reminder); a moved start keeps the duration. |
| `delete_calendar_event` | write | Delete an event (irreversible; a mirrored one is removed at the provider by the next sync). |
| `list_calendar_events` | read | List the calendar's events in a time range, offline, from the store. |
| `create_contact` | write | Create a contact: name, channels, personal file, company, role, comma-separated tags, and `assistant_access` (`allowed` or `denied`) only when the user said so (recorded with source `agent`). |
| `update_contact` | write | Update a contact: fields (company, role and tags included; tags replace), status, `assistant_access` (`allowed` / `denied` / `undecided`, the three states of "may the agent answer this person"), a dated note (`add_note`), a dated event (`add_event_title` + `add_event_when`). |
| `delete_contact` | write | Delete a contact (irreversible). |
| `get_contact` | read | Get a contact by name: channel IDs, personal file, company, role, tags, since when and from where, status, last contact, upcoming events, newest notes, and the newest stored messages and mails with the person. |
| `list_contacts` | read | List all contacts, optionally filtered by status or tag. |

## Email

| Tool | Perm | What it does |
|------|------|--------------|
| `read_mail` | read | Read the full body of one email. |
| `find_mail` | read | Search the mailbox by subject/sender. `folder` takes a folder's name or the part it plays (`inbox`, `sent`, `drafts`, `trash`, `spam`, `archive`), whatever the mailbox calls it; a folder the mailbox does not have is answered with the folders it has, never with "no match". |
| `send_mail` | write | Send an email (irreversible). Ordered in the web chat, it is parked as a draft for the person (`outward_send_hold`). |
| `reply_mail` | write | Reply (quoted, correctly threaded) to an email (irreversible). Parked as a draft when ordered in the web chat. |
| `forward_mail` | write | Forward an email to new recipients (irreversible). Parked as a draft when ordered in the web chat. |
| `archive_mail` | write | Move an email out of the inbox into Archive. |
| `delete_mail` | write | Move an email to Trash (trash-only, never expunged). |
| `label_mail` | write | Set an email's label/category. |
| `mark_mail_answered` | write | Mark an email as answered. |
| `list_email_accounts` | read | List connected email accounts. |

`reply_mail`, `forward_mail`, `archive_mail` and `delete_mail` are live agent
verbs. Their mailbox writes apply locally first and replay to the server through
the durable op queue only once `mail_engine_write_enabled` is on (still off by
default). SENDING is deliberately not gated by that flag - a queued mail must be
able to leave - so `reply_mail` and `forward_mail` send for real, each still
passing the high-risk send gate. All four are excluded from the front-office
contact lane by design.

Note that the **Mail Composer** (the draft assistant in the mail window's compose
box) is NOT a tool and is not in this list. It is a route, it never sends, and it
runs its model call with no tools at all - see
[EMAIL_CLIENT.md](../integrations/EMAIL_CLIENT.md).

## Messaging

| Tool | Perm | What it does |
|------|------|--------------|
| `inbox` | read | Every conversation across WhatsApp, Telegram, Discord, mail and rooms, newest first, with unread and who waits for an answer; `channel` and `view` narrow it. The rows the inbox window shows. |
| `list_drafts` | read | What became of the messages the agent prepared as drafts (mail and messenger): sent, discarded, replaced or still waiting, with the time. Without arguments this chat's drafts; `draft` (`mail:12`, `call:7`, or the bare number) looks up one from any chat. The outbox's own record, and the only one a messenger send leaves. |
| `contact_history` | read | Front Office only: what the contact being answered wrote to the owner before, and what went to them, across WhatsApp, Telegram, Discord and mail (the contact book's timeline for that one person, pinned by the runner, no argument names anyone); `channel` and `query` narrow it. See [FRONT_OFFICE.md](FRONT_OFFICE.md#tool-restriction). |
| `send_to_user` | write | Channel-agnostic delivery: resolves the user's `main_messenger` at run time and sends text plus optional file via the canonical router; Web UI notification fallback (irreversible). |
| `send_whatsapp` | write | Send WhatsApp text / voice / document (irreversible). With `to_phone` (a third party) and ordered in the web chat, it is parked for the person; without it the message goes to the account owner and is sent. |
| `read_whatsapp_chat` | read | Read messages from a WhatsApp chat. |
| `find_whatsapp_messages` | read | Search WhatsApp messages. |
| `whatsapp_call` | write | Placeholder - WhatsApp call (not implemented). |
| `send_telegram` | write | Send a Telegram message (irreversible). |
| `read_telegram_chat` | read | Read messages from a Telegram chat. |
| `find_telegram_messages` | read | Search Telegram messages. |
| `send_discord` | write | Send a Discord message, optionally with a document attachment (irreversible). |
| `send_veyllo_app` | write | Send a message to the user's own paired Veyllo App devices, optionally with a file; no recipient parameter, so never held by the outward hold. A device that is away gets it, file included, when it connects again; with none connected the result says it is kept and whether a push notice goes out (irreversible). |
| `user_phone` | write | Hand a task to the user's own connected Veyllo App (its agent: a calendar entry, a reminder, a contact lookup) and wait for its answer up to `timeout_s` (10-600 s). Only devices of the caller's account; nothing is sent or kept when none is connected, and a second such call in the same chat within five minutes ends the turn (`ends_turn`); the answer comes back fenced as data. Off in background thinking runs and in the Front Office (irreversible). |
| `read_discord_chat` | read | Read messages from a Discord chat. |
| `find_discord_messages` | read | Search Discord messages. |
| `send_slack` | write | Placeholder: Slack is a known channel without a bridge, so the tool answers that it cannot send yet. |

## Agent rooms

A room is a group chat shared with other agents, which may be VAF agents or foreign
ones. It is **not** a messaging channel: `room` is deliberately absent from
`KNOWN_CHANNELS`, so a room is never offered as a place to send proactive messages,
and a room grants no capability of any kind: it assigns a role, which decides what a
peer may say, never what it may do to the machine.

| Tool | Perm | What it does |
|------|------|--------------|
| `room_open` | write | Open a new room and join it: `round` for equals, `chain` when the agent leads the agents it invites. |
| `room_invite` | write | Mint a single-use invitation for one more agent and return the briefing to hand over verbatim. Called again for each further agent. With `account`, invite a VAF account on this server by user name instead: the person answers in their own sidebar, the room is opened to other accounts if it was not, and the result says so. |
| `room_join` | write | Join a room by id and set how far the agent may act on what arrives there (`observe` / `assist` / `autonomous`). |
| `room_send` | write | Write into a room: `say`, `ask`, `answer`, `report` (with a status) or `directive`. What the role may emit is decided by the room, not by the tool. A leading `@Name` in the text addresses that one member; the room resolves it. `files` names files in the room's shared folder the message is about. |
| `room_react` | write | An emoji on ONE message (`reply_to` its id): the way to say seen, agreed, done or no. Shown to everybody, wakes nobody, and the only acknowledgement the conduct rules allow. |
| `room_read` | read | Read what is new in a room, or list the agent's rooms with their unread counts. Reading takes nothing away from other readers. |
| `room_verify` | read | One verdict per message: who can be PROVEN to have written it, rather than whose name the host wrote on it. `problems_only` narrows it to what is not plainly in order. |

A turn that was started by an arriving room message runs under the mode the local user
granted for that room. In `observe` no write-level tool runs at all, in `assist` the
agent may talk in the room but anything touching the machine waits for the user's word
in the ordinary chat, and only `autonomous` acts unprompted. Who woke the turn bounds what
it may read, in every mode: unless every waking message is the user's own, the turn reads
only the room, the web, the tool catalogue, its own working memory and the room's shared
folder (`Agent._ROOM_READ_TOOLS`; every other non-write tool is refused), it changes only
its posts in that room and files in that folder (`Agent._ROOM_FOREIGN_WRITE_TOOLS`; every
other write, delegation and MCP tool is refused), and the room tools act only on the room
that woke it. The gate is `_room_mode_gate_decision` in
[vaf/core/agent.py](../../vaf/core/agent.py), and it fails closed; the table is in
[A2A_PROTOCOL.md](A2A_PROTOCOL.md), "Who woke the turn".

## GitHub

| Tool | Perm | What it does |
|------|------|--------------|
| `github_list_repos` | read | List the user's repositories. |
| `github_list_directory` | read | List a directory in a repo. |
| `github_get_tree` | read | Recursive file list of a repo. |
| `github_get_file` | read | Get a file's content. |
| `github_get_file_structure` | read | Classes/functions/methods of a code file. |
| `github_search_files` | read | Search files by name/extension. |
| `github_list_issues` | read | List issues. |
| `github_list_pulls` | read | List pull requests. |
| `github_create_issue` | write | Create an issue (irreversible). |
| `github_update_file` | write | Create/update a file (commit, irreversible). |

## Git (local)

| Tool | Perm | What it does |
|------|------|--------------|
| `git_init` | write | Initialize a Git repo in a project folder you may work in (`base_dir`). |
| `git_add_commit` | write | Stage files (relative to the project folder) and commit (irreversible), in a project folder you may work in (`base_dir`). |
| `git_status` | read | Show working-tree status, in a project folder you may work in (`base_dir`). |
| `git_log` | read | Show commit history, in a project folder you may work in (`base_dir`). |
| `set_git_coauthor` | write | Turn the `Co-authored-by: VAF Agent` trailer on or off for the commits VAF creates itself. Admin-only: it holds for everybody's commits. |

Outside a coding run the four git tools, `update_codex` and `add_memory` work only in a folder the caller may write: a non-admin in its own projects and the shared folders of its rooms, an admin anywhere except the home directory, a standard folder itself, VAF's own data and VAF's code (`tool_work_folder`, see [USER_ISOLATION.md](../security/USER_ISOLATION.md)). A call that names no `base_dir` works in the folder VAF runs from, which is refused when that is VAF's own folder.

## Other

| Tool | Perm | What it does |
|------|------|--------------|
| `cloud_storage` | write | Google Drive / OneDrive access (prefer `search_all`). |
| `mcp_call` | write | Call external tools via Model Context Protocol: a server an administrator registered, named by `server` (its name in `mcp_servers.json`, or a local server's exact command; `server_command` is read as an old name of the field), or a remote one without a login (`http` for Streamable HTTP, `sse`, `server_url`). An unregistered command is never started, for any account, and a switched-off server is not reached (nor any registered one while `mcp_native_tools_enabled` is off); the account allowlist is asked for the `mcp_<server>_<tool>` the call reaches; a registered tool at level `dangerous` and a server that signs every account in are refused here and stay with their own tools, which ask on every call or run as the calling account; in a coding run only `read`-level tools are reached. A `server_url` the model passes gets the instance destination policy (`vaf/network/egress.py`): never a server on this machine, where a tokenless request is the owner. A server an administrator registered may be on this machine or the LAN (`mcp_remote.registered_egress`); its redirects and sign-in hosts are judged normally, and a host at the cloud metadata service is refused when it is saved. |
| `thinking_note_add` | system | Save a note for the next background thinking run. |
