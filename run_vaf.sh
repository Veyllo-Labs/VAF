#!/bin/bash
# Wrapper to run VAF in the virtual environment without manual activation

# Get the directory where this script is located
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$SCRIPT_DIR"

if [ -f "$PROJECT_ROOT/venv/bin/activate" ]; then
    source "$PROJECT_ROOT/venv/bin/activate"
    source "$PROJECT_ROOT/scripts/clean_pythonpath.sh"

    # The Docker services (database, cache, sandbox, speech, browser) are started by VAF
    # itself, by the lanes that need them (vaf/core/service_stack.py: the tray, the terminal
    # app, `vaf run`). Starting them here ran `docker compose up` before EVERY command, so
    # `vaf --version` or `vaf stop` on a stopped VAF left the whole stack running.

    # Run VAF with the venv's own Python. The venv is built from a framework
    # Python (Homebrew's python@X.Y ships a Python.framework), so venv/bin/python
    # is GUI-capable (menu-bar tray via pystray + pyobjc) AND sees the venv's
    # installed packages.
    #
    # A previous version exec'd the RAW framework binary
    # (.../Python.app/Contents/MacOS/Python), which bypassed the venv entirely:
    # none of the installed deps (typer, fastapi, torch, ...) were importable, so
    # VAF failed to start. It also read the version from `python3` AFTER
    # activating the venv, so on a Homebrew Python 3.14 machine it hunted for the
    # 3.14 framework binary. (rumps was removed; the tray is pystray on every
    # platform, so no special framework binary is needed.)
    VENV_PYTHON="$PROJECT_ROOT/venv/bin/python"

    if [ ! -x "$VENV_PYTHON" ]; then
        echo "venv Python not found at $VENV_PYTHON"
        echo "Please run: ./scripts/setup_mac.sh"
        exit 1
    fi

    # VAF starts through its package folder, never with -m (vaf/core/python_start.py).
    echo "Starting VAF using venv Python: $VENV_PYTHON ($("$VENV_PYTHON" --version 2>&1))"
    # exec to keep the PID (matters for the app bundle / signal handling)
    if [ -z "$1" ]; then
        # Linux: run the windowed tray under the bounded crash supervisor - a
        # host-process GPU abort (see scripts/tray_supervisor.sh) restarts the
        # tray instead of leaving it dead. macOS keeps the direct exec: the app
        # bundle relies on the PID staying the python process.
        if [ "$(uname -s)" = "Linux" ]; then
            exec bash "$PROJECT_ROOT/scripts/tray_supervisor.sh" "$VENV_PYTHON"
        fi
        exec "$VENV_PYTHON" "$PROJECT_ROOT/vaf" tray
    else
        exec "$VENV_PYTHON" "$PROJECT_ROOT/vaf" "$@"
    fi
else
    echo "Virtual environment not found."
    echo "Please run: ./scripts/setup_mac.sh"
fi
