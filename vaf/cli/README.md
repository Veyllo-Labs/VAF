# VAF Command Line Interface (CLI)

The `vaf.cli` module implements the user-facing terminal interface, including the modern TUI and various management commands.

## Key Components

- **tui.py**: The primary interactive chat interface using `prompt_toolkit`, and the home of the Rich-based UI components (tables, panels, status indicators) plus the shared logo art (`VEYLLO_MARK_ART`, also drawn by the `vaf top` header and the TUI start banner).
- **ui.py**: A thin backward-compatibility shim that re-exports the UI components from `tui.py`.
- **themes.py**: Definition of the color themes (Dracula, Nord, etc.).
- **autosuggest.py**: Logic for smart inline completions.
- **agent_panels.py**: The coder's panel, the research agent's panel and the librarian's
  header, painted as a listener of their events (`coder_output`, `research_state`,
  `librarian_state`) and the narration; the agents themselves paint nothing. It also prints
  the coder's lines where no panel fits (a workflow terminal, a piped child). Registered by
  `vaf.main.main()`; the research and librarian windows of `vaf subagent run` are opened
  explicitly, the coder's panel by its run's `start` event.
- **reexec.py**: The process re-exec behind `restart` in both terminal lanes. It starts again
  exactly the command the interpreter was started with (`sys.orig_argv` behind this
  interpreter), so the package folder (`python <checkout>/vaf`), `python -m vaf.main`, the
  console script, a script file and interpreter options such as `-X utf8` all come back as
  they were; on Windows each argument is quoted for the C runtime, which would otherwise
  split a path or an argument with a space.
- **cmd/**: Directory containing individual CLI command implementations.

## Usage

The CLI is the main entry point for most users. Commands are structured using Typer and are routed through `vaf/main.py`.

### Key CLI Actions:
- `vaf run`: Starts the interactive TUI, as a client of the running VAF service or, when none runs (or with `--local`), with an agent of its own.
- `vaf top`: Live dashboard (`cmd/top.py`) rendering `vaf.core.system_stats` plus the container health and the service log. It only renders; every number comes from the collector, so an admin endpoint can serve the same values.
- `vaf session list`: Manages saved conversations.

The configuration menu is not a top-level subcommand; it is reached by typing `settings` (or `s`) inside the interactive TUI started by `vaf run`.

## Extending the CLI

To add a new command:
1. Create a new file in `vaf/cli/cmd/`.
2. Register the command in `vaf/main.py`.
3. Use `vaf.cli.ui` for consistent formatting.

## Dependencies

- **prompt_toolkit**: For the interactive TUI and autosuggestions.
- **rich**: For beautiful terminal output and formatting.
