# VAF Core Logic

The `vaf.core` module contains the fundamental building blocks of the Veyllo Agentic Framework. It handles the "brain" of the agent, resource management, and system-wide orchestration.

## Key Modules

- **agent.py**: The primary agent class that orchestrates tool use, planning, and response generation.
- **agent_events.py**: The event port: every event of an agent (the sink's vocabulary and the UI events such as tool cards, the context gauge and the files and documents a tool announces with `announce_file` / `announce_document`, and the account and chat signals: `announce_change` for a changed inbox, room list, calendar or Veyllo App room, the notifications, memory snippets, learning banner, unread marks and held drafts, and the live views of the sub-agents and the browsers), stamped with chat, account, turn and step, delivered to per-agent and process-wide listeners (`vaf.add_event_listener`). `announce_file` also records the file on its chat. The web interface is one listener.
- **context.py**: Implements Cursor-style context management, compression, and token tracking.
- **backend.py**: Manages local LLM servers (e.g., llama-server) with GPU acceleration detection.
- **headless_runner.py**: Headless agent loop used by the tray app.
- **system_prompt.py**: The dynamic prompt router that loads context modules on-demand.
- **snapshot.py**: Handles the Git-based undo and state tracking system.
- **trust.py**: Security and permission gating for tool execution.
- **confirmation_store.py**: The open "allow this tool?" questions, one per chat, answered from any surface through `vaf.answer_confirmation`.
- **subagent_ipc.py**: Sub-agent IPC and result coordination.
- **parent_relay.py**: The link from a sub-agent child, `vaf workflow` or the terminal to the VAF server on this machine: its address (`internal_api_base`), a synchronous `post` and the fire-and-forget `relay` that carries the live views, the result wake and a created file's record.

VAF's web server, web interface and desktop shell are not here: they are VAF's product and live in `vaf/harness/` (see [vaf/harness/__init__.py](../harness/__init__.py)). No module in this directory imports them.

## Usage

This directory is not intended to be used directly by end-users. Instead, it provides the API and logic used by the CLI and Web interfaces. Developers should modify these files when changing the core behavior of the agent or its communication protocols.

## Architecture

VAF follows a modular architecture where the `CoreAgent` in `agent.py` interacts with:
1.  **Backends**: Local or Cloud-based LLMs.
2.  **ContextManager**: To maintain conversation state.
3.  **ToolRegistry**: To execute specialized tasks.

## Dependencies

- **FastAPI/Uvicorn**: Not loaded by the engine: importing `vaf` and running an agent turn pulls in neither them nor Starlette (`tests/test_slim_base_import.py` pins it). They come with the `server` extra, which the web server in `vaf/harness/`, the routes in `vaf/api/` and `vaf/memory/routes.py`, and the middleware in `vaf/auth/` and `vaf/network/` need. One engine helper touches uvicorn lazily: `redacted_uvicorn_log_config()` in `log_helper.py` imports `uvicorn.config` inside the function, and only the product's servers call it.
- **Pydantic**: For data validation and the communication protocol.

Hardware acceleration is detected by `gpu_detection.py`, which probes the system via subprocess (e.g. `nvidia-smi` for NVIDIA, `rocm-smi` or Windows PowerShell/WMI for AMD) without requiring an extra Python package. The result is consumed by `backend.py` to choose a default model.
