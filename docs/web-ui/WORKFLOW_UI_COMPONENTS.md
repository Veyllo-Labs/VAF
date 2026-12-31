# Workflow UI Components

This document describes the WebUI components for workflow execution and document editing.

## Overview

When a workflow runs in VAF, the WebUI provides several visual components:

1. **WorkflowChatElement** - Inline chat card showing workflow progress
2. **VAFWorkflowRuntime** - Right panel with workflow steps and terminal output
3. **SubAgentWindow** - Panel for sub-agent output (hidden during workflow execution; a browser sub-agent's live view is tiled separately - see BrowserLiveTile)
4. **DocumentViewer** - Attachments panel (paperclip): PDF, DOCX, Office, and text display with quote-from-selection
5. **DocumentEditor** - Single right-side document panel: workflow-generated documents (edit, save, PDF, download) and optional attachments mode with compact document switcher
6. **BrowserLiveTile** - Live browser screenshots tiled to the left of the Workflow Runtime window while a browser sub-agent runs inside a workflow
7. **Watchdog** - Live running sub-agents (heartbeat · runtime · kill); shown inline in the sub-agent's tool bubble, and as lines in the Workflow Runtime terminal for sub-agents that have no bubble (workflow steps)

## Component Architecture

### WorkflowChatElement

Located at `web/components/workflows/WorkflowChatElement.tsx`

A compact card displayed inline in the chat showing:
- Workflow name
- Progress bar with percentage
- Current step name / orphan countdown
- Status icon (running / completed / failed / warning)

**Key behavior:**
- Connects to `useWorkflowStore` to get real-time status updates
- Uses `workflowId` to match with the active workflow in store
- Clicking opens the VAFWorkflowRuntime panel

**Staleness hint (never a verdict):**
While the run is `running`, the element compares `lastEventAt` in the store (bumped by step
updates and output lines) against the wall clock. After 90 s without ANY signal it labels
itself `No update for Ns, still running`. It changes nothing else, and it never writes the
run's status.

This replaced an "orphan timeout" that keyed on whether the right-side panel was OPEN: closing
the panel started a 60 s countdown and then force-set `status: 'failed'`. Panel visibility says
nothing whatsoever about the run, so a healthy workflow was declared dead while it was still
streaming output (reported live 2026-07-20, right after the panel gained a close button and the
case became easy to hit). Absence of a signal is not evidence of failure; whether a run is
still alive is answered by the backend via `get_workflow_run_state`, never guessed in the UI.
Pinned by `tests/test_workflow_paused_not_failed.py`.

**Force-close via tool_update:**
When the `execute_workflow` ToolMessage transitions to `end` or `error`, the page handler checks whether the workflow store still has `status: 'running'` and force-sets it to `completed` or `failed`. Note that this net rides the SAME WebSocket as the events it compensates for, so it is useless in exactly the case it was written for (a dead socket); the reconciliation query below is the real answer.

```typescript
<WorkflowChatElement
    workflowId={workflow.id}  // Must match store's workflow.id
    name="Deep Research"
    initialSteps={4}
/>
```

### VAFWorkflowRuntime

Located at `web/components/workflows/VAFWorkflowRuntime.tsx`

A slide-out panel on the right side containing:
- React Flow visualization of workflow steps
- Terminal output section with auto-scroll
- Status footer with step count

**Features:**
- Auto-scrolls terminal output to bottom when new lines arrive
- Auto-closes 2.5 seconds after a TERMINAL state: `completed`, `failed` or `ended`. Never on
  `paused` - that run is alive and will advance.
- An unconditional close button in the header. Auto-close only fires on a terminal state, so a
  panel that never learned it was finished used to be undismissable; on mobile it is full
  screen, which locked the whole UI.
- Receives output via `appendWorkflowLine()` from the store

**Panel states:** `running`, `paused` ("Waiting for helper"), `completed`, `failed`, and
`ended`. **`ended` is NEUTRAL**: the run is over but this panel never learned how it turned
out, because its events were lost while the socket was down. It is deliberately not turned
into success or failure - the real outcome is in the chat message. Two traps in the store are
guarded against: the `allDone` rule in `updateStepStatus` must not rewrite `ended` into a
manufactured `completed`, and a late frame arriving after a reconnect must not flip a terminal
state back to `running`.

**Reconciliation:** workflow events are fire and forget (no queue, no replay, no sequence
numbers), so a socket that dies mid-run leaves the panel on its last received state with no way
for the client to notice the gap - it sat at "step 1 running, 50 percent" for the rest of the
session on 2026-07-20. The client therefore ASKS: `get_workflow_run_state` ->
`workflow_run_state` (see [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)), on reconnect, on
window focus and on `visibilitychange`, plus once after mount for a tab reload that rehydrates
a `running` panel from sessionStorage. A timer alone would not do: browsers freeze timers in
hidden tabs.

**Backend output is rate-capped** before it ever reaches the panel (`vaf/core/web_ticker.py`):
ANSI stripped, repeats dropped, at most 15 lines per 0.25 s, plus a per-run ceiling, with
suppressed volume surfaced as `[... N lines skipped]`. The 400-line client cap is a display
limit, not the protection - the protection has to be at the emit site, because the damage is
the frame rate on the socket.

**The panel shows its own run's output only.** Several chats work in one server process; what
another chat, or another workflow, prints meanwhile never reaches this panel. The lines of a
workflow started inside a step do.

### SubAgentWindow

Located at `web/components/SubAgentWindow.tsx`

A panel in the right-hand dock that shows sub-agent activity; below `lg` the page opens the dock as a full-screen sheet (see [MOBILE_UI.md](MOBILE_UI.md)).

**Workflow Integration:**
- Automatically hidden when a workflow is running (`isWorkflowRunningRef.current`)
- Sub-agent output is routed to VAFWorkflowRuntime terminal instead
- Can still be manually opened during workflow if needed
- **Browser live frames are the exception:** they are visual and can't go to the terminal, so
  during a workflow they are shown in the tiled `BrowserLiveTile` instead of this dock (standalone,
  i.e. outside a workflow, the browser view still renders here in the dock)

### BrowserLiveTile

Located at `web/components/BrowserLiveTile.tsx`

A slim fixed window showing a browser sub-agent's live view (header + URL bar + `<img>` JPEG
frame) **tiled to the left of the Workflow Runtime window** (`right: 500px`, the runtime width on
`md+`; `xl`-gated so the two ~500 px panels don't crush the chat). Driven by
`subAgentState.browserFrame/browserUrl`; shown when `workflowPanelOpen && browserFrame && !dismissed`.
Frames are cleared on `workflow_start` (no stale frame) and `workflow_done` (tile disappears); the
user can dismiss it (re-armed on the next run). This is the specific "two visual windows side by
side" case - see [Window Tiling](WINDOW_TILING_DESIGN.md).

### Watchdog (in the tool bubble + workflow terminal)

Live view of the supervised sub-agent units from `GET /api/supervisor/status` - agent type, runtime,
heartbeat freshness (green < 10 s / amber / red = stale), and a per-unit **kill** button
(`POST /api/supervisor/cancel`).

- **Direct sub-agent calls** show the watchdog **inline in their own tool bubble** (`web/components/ToolMessage.tsx`).
  A spawned sub-agent delegates immediately, so the bubble's status flips to "completed" while the
  subprocess keeps running - therefore the row is gated on a **live supervised unit** (matched by the
  task id from the delegation marker), not on the bubble status, and the bubble is kept open while the
  unit is alive.
- **Workflow-step sub-agents** have no tool bubble, so their heartbeat/runtime is surfaced as **lines
  in the Workflow Runtime terminal** (emitted by `WorkflowEngine._await_subagent`).

There is no separate floating panel.

### DocumentEditor

Located at `web/components/DocumentEditor.tsx`

A single right-side panel used for (1) workflow-generated documents and (2) attachments (Anhänge). Styled identically to SubAgentWindow.

**Kernel editor mode** (when `filePath` is set) now has two sub-paths:

#### Native DOCX editor path

Used for `.docx` files.

- Loads a native DOCX model from the backend (`/api/file/docx-model`)
- Saves back to `.docx` through `/api/file/save-docx-native`
- Uses a model-driven editor instead of `iframe + contentEditable`
- Keeps DOCX save logic out of the old HTML roundtrip
- Exposes the current document to the agent as flattened plain text derived from the native model

#### Legacy editor path

Used for HTML and the older non-DOCX editor flows.

- Displays in the same panel area as SubAgentWindow (the dock)
- Loads HTML content via `/api/file?path=...`
- Editable iframe with contentEditable, sandboxed `allow-same-origin allow-modals` (no scripts of the document's own run; the editor drives it from the parent - see WEB_UI.md, Document Editor)
- Save, Export PDF, and Download HTML buttons
- Optional workflow steps on the left
- Status indicator (Ready/Active/Error)
- Opened via `document_ready` WebSocket event from workflow
- Uses `getApiBase()` for API calls
- Optional: text selection in the iframe can be sent as a quote chip (via `onInsertSelection`)

See also: [DOCUMENT_EDITOR_NATIVE_DOCX.md](../documents/DOCUMENT_EDITOR_NATIVE_DOCX.md)

**Attachments mode** (when `documents` are passed, no `filePath`):
- Same panel area; no right-side document list (compact dropdown in header instead)
- Header: title "Anhänge", dropdown to select current document, "Dokument hinzufügen" and per-document remove
- Read-only extracted text (or image) for the selected document with persistent highlights
- **Quote from document**: Selecting text inserts it as a quote chip above the chat input; each selection gets a distinct highlight color (dark, orange, pink, blue, green) and a matching chip; click chip to remove
- Frontend sends `set_sidebar_documents` with document list, each document with its `id` and with its `data` only while the chat does not have it yet (`web/lib/sidebarDocuments.ts`); a list changed while the connection is down is marked (`unsent`, with the ids removed meanwhile, which a list from before does not bring back) and sent when it is back; a file opened from the workspace gets an `id` made from its path, so opening it again replaces it and no other document of that name; backend replies with `sidebar_documents_set`; `chat` messages include `sidebarDocuments` so the LLM receives attachment content
- State is stored per session (`sessionViewerState`); not cleared on `history_update`
- User messages show an "Anhänge" indicator (document names) under the bubble when the panel is closed

**Integration:** The right panel renders either DocumentViewer, DocumentEditor, or SubAgentWindow. Paperclip (attach) opens DocumentViewer with the attachments list. Workflow document opens DocumentEditor with the generated file.

### DocumentViewer

Located at `web/components/DocumentViewer.tsx`

The attachments panel (paperclip). Displays uploaded documents with:
- **PDF**: Original PDF via react-pdf with text selection and highlights
- **Office** (.docx, .xlsx, .pptx, .odt, .ods, .odp): When Gotenberg is running, the backend converts to PDF and returns `mimeType: application/pdf` with `data` (PDF base64), so the frontend uses the PDF viewer for full design fidelity. Without Gotenberg, or while its queue is busy: DOCX via client-side mammoth.js when `data` is present; .xlsx/.pptx via backend `htmlContent` (HTML); .odt/.ods/.odp on busy as their extracted text (no `htmlContent`). While the conversion waits, the header shows its place (`previewNotice`). A file over the package limits (see "Word and PowerPoint" in [DOCUMENT_READING.md](../documents/DOCUMENT_READING.md)) is not converted: its entry carries no `data` and no `mimeType`, and the viewer shows the reason (`htmlContent`) instead of a preview
- **Markdown, HTML, plain text**: Rendered accordingly
- **Document list**: Collapsible sidebar (overlays when expanded; compact strip when collapsed)
- **Quote from document**: Text selection inserts a chip; each selection gets a distinct highlight color

Backend `sidebar_documents_set` payload: `contents: [{ id, name, content, data?, mimeType?, htmlContent?, path?, kept? }]` (fields in [WEBUI_WEBSOCKET_FLOW.md](WEBUI_WEBSOCKET_FLOW.md)). With Gotenberg, Office docs are converted to PDF for native display. Fallback: `htmlContent` for Office, or mammoth.js for DOCX when `data` is present.

**Shared exports:** `InsertedSelectionRange`, `DocumentViewerDocument`, `CHIP_BG_CLASSES`, `INSERTION_COLOR_CLASSES` for use by DocumentEditor and chat input chips.

## Data Flow

### Workflow Execution

```
1. User triggers workflow (@deep_research topic)
2. Backend sends `workflow_start` WebSocket event
3. `loadWorkflow()` initializes store with steps
4. VAFWorkflowRuntime panel opens
5. Backend sends `workflow_update` events for step progress
6. Backend sends `subagent_output_stream` events
7. Output routed to workflow terminal (not SubAgentWindow)
8. Backend sends `document_ready` when HTML created
9. DocumentEditor opens with file path
10. Backend sends `workflow_update` with completion status
11. VAFWorkflowRuntime auto-closes after 2.5s
```

### WebSocket Events

| Event | Purpose |
|-------|---------|
| `workflow_start` | Initialize workflow in store, open panel |
| `workflow_update` | Update step status/progress |
| `workflow_output_stream` | Add line to terminal output |
| `subagent_output_stream` | Sub-agent output (routed to workflow terminal when running) |
| `document_ready` | Open DocumentEditor with generated file |
| `set_sidebar_documents` | Client → Server: set/clear sidebar documents for Document Viewer (attachments panel) |
| `sidebar_documents_set` | Server → Client: extracted contents (`id`, `name`, `content`, optional `data`, `mimeType`, `htmlContent`) for Document Viewer display |

## Store Structure

The `useWorkflowStore` (Zustand) manages:

```typescript
{
    isOpen: boolean;
    workflow: {
        id: string;
        name: string;
        steps: VAFStep[];
        currentStepId: string | null;
        status: 'idle' | 'running' | 'paused' | 'completed' | 'failed';
    } | null;
    nodes: Node[];      // React Flow nodes
    edges: Edge[];      // React Flow edges
    consoleLines: string[];  // Terminal output (max 400 lines)
}
```

## Styling

All panels follow a consistent design:
- Rounded corners (`rounded-2xl`)
- White background with gray borders
- Header with icon, title, and status indicator
- Presence dot (green=active, gray=idle, red=error)
- File info bar below header
- Content area with internal rounded container

## Workflow Creator (Admin)

Admins can create, edit, and delete user-defined workflows directly in the WebUI - no file upload or server restart required.

### Entry point

The **Workflows** tab in the Settings modal (`SettingsModal.tsx → showWorkflowsModal`) shows a grid of workflow cards. When the logged-in user is an admin, a **"+ Create Workflow"** dashed card appears first in the grid (hidden when the search filter is active).

User-created workflows show a purple **"Custom"** badge and open the creator in edit mode when clicked. Built-in workflows still open the read-only ReactFlow visualization.

### WorkflowCreator component

**File:** `web/components/settings/WorkflowCreator.tsx`

A full-screen overlay modal (z-[80], above code viewer at z-[70]):

| Field | Details |
|-------|---------|
| **Name** | Human-readable display name |
| **ID** | Lowercase snake_case identifier, auto-generated from name in create mode (`web/lib/nameToId.ts`, shared with the skill editor), read-only in edit mode |
| **Description** | Short description shown on the workflow card |
| **Trigger phrases** | Tag-style input - phrases that activate the workflow router |
| **Steps** | Ordered step chain (see below) |

**The ID made from the name** always matches the server's rule `^[a-z][a-z0-9_]*$` and is not one of the IDs in the list: "Über uns" becomes `ueber_uns`, "Año" `ano`, "2024 Bericht" `w_2024_bericht` (a skill gets `s_`), a name without Latin letters such as "週報" `my_workflow`, and an ID that is taken gets `_2`, `_3` and so on. The name of a Windows device (`con`, `nul`, `com1`), which the server refuses for a new workflow or skill, and a skill ID the server reserves (`git`, `ssh`) count as taken. An ID typed by hand is kept as typed. The list can be old (a second window), so the server still refuses an ID that exists.

**Step chain:**
Each step is a card with:
- **Prompt** textarea - instruction for the agent. Supports `{variable}` substitution from previous step outputs.
- **Tool** dropdown - which agent tool to call (`coding_agent`, `web_search`, `research_agent`, etc.). Populated from the full live tool list.
- **Description** (optional) - label shown in workflow progress output. A step left without one is saved and exported as `Step N` (English in every interface language: it is data in the shared workflow file, and the engine prints it in its progress line).

Between each step card (and after the last) an **"Add step"** button inserts a new blank step. Steps can be removed individually (disabled when only one step remains).

Every label, hint, placeholder and error comes from `modals.workflows.editor` in the interface language, except the title and the create button (`modals.workflows.editorCreateTitle`, `editorEditTitle`) and Cancel, Close and Save Changes, which come from `common`. A refusal from the server is worded by its code in the interface language; the server's own detail after it can stay English (see "Skill and workflow editors" in [I18N.md](../platform/I18N.md#skill-and-workflow-editors)). On a phone the footer grows and wraps instead of cutting its content off, and Import and Export show only their icons (their labels stay readable to screen readers), see [MOBILE_UI.md](MOBILE_UI.md).

The component auto-generates an `output` variable name (`step_1_output`, `step_2_output`, …) for each step before sending to the backend.

### WebSocket protocol

| Message (client → server) | Payload | Description |
|--------------------------|---------|-------------|
| `create_workflow` | `{workflow_id, name, description, triggers, steps}` | Save new workflow to `~/.vaf/workflows/` |
| `update_workflow` | `{workflow_id, name, description, triggers, steps}` | Overwrite an existing user workflow |
| `delete_workflow` | `{workflow_id}` | Remove a user workflow |

| Message (server → client) | Payload | Description |
|--------------------------|---------|-------------|
| `workflow_created` | `{workflow_id}` | Confirms creation; followed immediately by `workflows_list` |
| `workflow_updated` | `{workflow_id}` | Confirms update; followed immediately by `workflows_list` |
| `workflow_deleted` | `{workflow_id}` | Confirms deletion; followed immediately by `workflows_list` |
| `workflow_error` | `{error, code}` | Validation or permission error; `code` is one of the codes in [Version, registry and errors](WEBUI_WEBSOCKET_FLOW.md#version-registry-and-errors) |
| `workflows_list` | `{workflows: [...]}` | Refreshed list (each entry includes `is_custom: bool`) |

All three write operations are **admin-only** - the server checks the session's user role/scope before executing. Built-in workflows (those in `vaf/workflows/workflows/`) cannot be modified or deleted via the WebUI; attempting to do so returns a `workflow_error`.

### Storage

User workflows are stored as `.py` files in `~/.vaf/workflows/`. Agent-created workflows carry a `# created_by: agent` marker on the first line (so the agent can only edit/delete its own). The `list_templates()` function sets `is_custom: True` for any workflow whose file exists in the user directory. Every writer (the agent's `create`, the web UI's create and update) goes through `templates.write_workflow_file`, which writes the dict as a Python literal under a FIXED comment header (no name or other text in a comment, so no source-encoding declaration can appear) and parses the literal back before saving. User workflow files are loaded as DATA (`_load_workflow_literal`: the `WORKFLOW = {...}` literal read with `ast.literal_eval`, the bytes decoded as UTF-8, the file never executed), so a `.py` dropped into `~/.vaf/workflows/` by any means cannot run code; a file that is not a plain literal is skipped with a log line. Only the built-in templates shipped in `vaf/workflows/workflows/` are loaded as Python. Create, update and delete accept a workflow id only as a single file name (`vaf.safe_entry_name`). After every write, `reload_workflows()` is called so the router and `execute_workflow` tool see the change immediately.

## Workflow Execution Logging

Every `execute_workflow` call writes a timestamped audit log to `~/.vaf/logs/workflow_YYYY-MM-DD.log` (always-on, independent of `debug_logs_enabled`). Each line is prefixed with a unique run ID (`wf-xxxxxxxx`):

```
2026-05-29T12:00:18.090 [wf-c20197c1] CALL | workflow_id='...' | num_steps='2' | variables='{...}'
2026-05-29T12:00:18.091 [wf-c20197c1] ENGINE_START
2026-05-29T12:00:18.091 [wf-c20197c1] STEP_CB | cb='start' | step='1/2' | tool='web_search'
2026-05-29T12:00:53.216 [wf-c20197c1] STEP_CB | cb='success' | step='1/2' | duration='35.12'
2026-05-29T12:00:56.256 [wf-c20197c1] ENGINE_RETURNED | success='True'
2026-05-29T12:00:56.312 [wf-c20197c1] PUSH | type='workflow_done'
2026-05-29T12:00:56.454 [wf-c20197c1] RETURN_SUCCESS | output_len='3040'
```

Log files are one per day and can be deleted freely (GC-safe).

## Known Issues

1. **Workflow ID Matching**: The `workflowId` in chat messages must match the store's `workflow.id` for real-time updates to work.

2. **Terminal Scroll**: Auto-scroll only works when new lines are added. Manual scrolling up is preserved until new content arrives.

3. **Document Loading**: DocumentEditor requires the `/api/file` endpoint to be accessible. Files must be under one of four served roots (Documents, Downloads, the VAF data dir, or the VAF output dir, `Platform.served_file_roots`); anything else is refused with 403. That is an admin's whole answer. Any other account reaches only what its own file tools reach (`vaf.jail_allows`): its `Documents/VAF_Projects/<uid8>/` tree, the shared folders of its rooms and, for reading, the skills it may see. The same decision (`_allowed_file_path` in `vaf/harness/web_server.py`) answers the two converters the editor calls, `/api/file/as-html` (Word and PowerPoint only) and `/api/file/docx-model`, the spreadsheet viewer's and grid editor's `/api/file/xlsx-model`, and the save routes the editors write through (`/api/file/save`, `/save-docx`, `/save-docx-native`, `/save-xlsx` for the grid editor's cell edits, `/save-pptx`) in write mode. It refuses before it looks at the disk, so a missing file is a 404 only where the caller may look.

4. **workflow_done delivery**: `_push_session_update` is fire-and-forget over WebSocket - no queue, no replay, no sequence numbers. If the socket is down, `workflow_done` and every other panel event are delivered to nobody, and the two in-band fallbacks (the tool_update force-close, and the old orphan timeout) rode the same dead wire. The panel now reconciles by ASKING the backend (`get_workflow_run_state`) on reconnect, focus and visibility change; see the reconciliation note under VAFWorkflowRuntime above. A field also has to survive the subprocess route's model. The panel's frames are events of the port, and from `vaf workflow` (no server loop) the web listener posts them to `/api/subagent/stream`, whose `SubAgentStreamUpdate` model in `web_server.py` accepts undeclared fields (`extra="allow"`); a model that dropped one silently is how `success` once went missing and a finished run showed FAILED (`tests/test_workflow_update_payload.py` pins every field the runner publishes through that model).
