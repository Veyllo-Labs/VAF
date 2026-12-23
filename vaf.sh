#!/bin/bash
# VAF - Veyllo Agentic Framework
# Start / Stop / Restart script for Linux (OpenSUSE, Fedora, Ubuntu, ...)
#
# Usage:
#   ./vaf.sh start     - Start VAF
#   ./vaf.sh stop      - Stop VAF cleanly
#   ./vaf.sh restart   - Restart VAF
#   ./vaf.sh status    - Show status

set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$DIR/.vaf.pid"
LOG_DIR="$DIR/logs"
PYTHON="$DIR/venv/bin/python3"
DOCKER="/usr/bin/docker"
COMPOSE_FILE="$DIR/docker-compose.memory.yml"
NODE_DIR="$DIR/web"
# Backend health probe. The main API port serves plain HTTP normally, but HTTPS
# when local_network_tls_enabled is set, so backend_is_up() tries both schemes.
# Override the port via VAF_BACKEND_PORT if it was customised in config.json.
BACKEND_PORT="${VAF_BACKEND_PORT:-8001}"
BACKEND_HEALTH_PATH="/api/auth/needs-setup"

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

ok()   { echo -e "  ${GREEN}[OK]${NC}  $1"; }
warn() { echo -e "  ${YELLOW}[!!]${NC}  $1"; }
err()  { echo -e "  ${RED}[ERR]${NC} $1"; }
info() { echo -e "  ${CYAN}[..]${NC}  $1"; }

# Is the VAF backend answering?  Probes the live backend (the same health
# endpoint cmd_start waits on) rather than the .vaf.pid file, which is only
# written by 'vaf.sh start' — NOT by the tray / native-wrapper launch path.
# This makes status + the start guard path-agnostic.
backend_is_up() {
    if command -v curl >/dev/null 2>&1; then
        # Normal mode serves plain HTTP; TLS mode (local_network_tls_enabled)
        # serves HTTPS with a self-signed local cert (-k). A 2xx from the
        # unauthenticated needs-setup endpoint on either scheme = backend alive.
        curl -sf  --max-time 2 "http://127.0.0.1:${BACKEND_PORT}${BACKEND_HEALTH_PATH}"  >/dev/null 2>&1 && return 0
        curl -skf --max-time 2 "https://127.0.0.1:${BACKEND_PORT}${BACKEND_HEALTH_PATH}" >/dev/null 2>&1 && return 0
        return 1
    fi
    # Fallback when curl is missing: is anything listening on the API port?
    # Scheme-agnostic (so it also covers TLS mode), but only proves a listener
    # exists, not that the backend is actually healthy.
    # lsof first: `ss` is iproute2 and does not exist on macOS at all, so an
    # ss-only probe answered "nothing listening" there no matter what was running.
    if command -v lsof >/dev/null 2>&1; then
        lsof -nP -iTCP:"${BACKEND_PORT}" -sTCP:LISTEN >/dev/null 2>&1
    else
        ss -tlnp 2>/dev/null | grep -q ":${BACKEND_PORT} "
    fi
}

# The arguments of process $1, one element each, in ARGV. Linux keeps them apart
# (/proc/<pid>/cmdline) and ARGV_EXACT is 1. Elsewhere (macOS) ps joins them with spaces, and a
# space inside an argument cannot be told from one between two: ARGV_EXACT is 0. The path of
# this checkout is known, so a space in it is not taken for one between two arguments.
process_arguments() {
    local word line words stand_in=/this-checkout-of-vaf
    ARGV=()
    ARGV_EXACT=1
    if [ -r "/proc/$1/cmdline" ]; then
        while IFS= read -r -d '' word || [ -n "$word" ]; do
            ARGV+=("$word")
        done 2>/dev/null < "/proc/$1/cmdline" || true
        return 0
    fi
    ARGV_EXACT=0
    line=$(ps -o args= -p "$1" 2>/dev/null || true)
    read -r -a words <<< "${line//"$DIR"/$stand_in}" || true
    for word in ${words[@]+"${words[@]}"}; do
        case "$word" in "$stand_in"*) word="$DIR${word#"$stand_in"}" ;; esac
        ARGV+=("$word")
    done
}

# Is $1, the script a Python interpreter runs, VAF: its package folder or the vaf console
# script? With exact arguments its name says so. With words cut out of a joined line, the first
# half of another program's path can end in /vaf too, so there it must also exist as one of the
# two. Named boundary (macOS): a VAF of another checkout with a space in its path, or one
# started by a relative path, is not recognised, and a listener among them is left running and
# named; and a line that reads word for word like VAF's is taken for it.
is_vaf_script() {
    case "$1" in vaf|*/vaf) ;; *) return 1 ;; esac
    [ "$ARGV_EXACT" = 1 ] && return 0
    case "$1" in /*) [ -f "$1/__main__.py" ] || [ -f "$1" ] ;; *) return 1 ;; esac
}

# Is ARGV a Python interpreter running VAF? The shapes vaf_arguments in vaf/core/instance.py
# reads: the package folder (`/venv/bin/python3 /home/user/VAF/vaf tray`, what 'vaf.sh start' and
# the tray launch), the console script (`/venv/bin/python /venv/bin/vaf run --web`: the kernel
# runs a script through its shebang interpreter), or the vaf.main module
# (`/venv/bin/python3.13 -u -m vaf.main tray`, a VAF an older version started), each reached
# through interpreter options only. Positions matter: `-m vaf.main` after a script
# (`python3 /srv/other.py -m vaf.main`) or behind another program (`ruby app.rb -m vaf.main`) is
# an argument, not VAF. Kept in the shell so that stopping works without the Python environment.
is_vaf_python() {
    local i word prog=${ARGV[0]-} switches='^-[bBdEhiIOPqRsSuvVx]*'
    # python, python3, python3.13, python3.13t, pythonw, or the macOS framework binary Python
    # (the shape of _INTERPRETER in instance.py).
    local interpreter='^(python[0-9.]*[tw]?|Python)$'
    [[ ${prog##*/} =~ $interpreter ]] || return 1
    # CPython's options up to -m or the script: switches that may be clustered (-uB), -W and -X
    # with a value joined or as the next word, and long options. -c or `-` ends them.
    for ((i = 1; i < ${#ARGV[@]}; i++)); do
        word=${ARGV[i]}
        if [[ $word =~ ${switches}m$ ]]; then
            [ "${ARGV[i + 1]-}" = vaf.main ]
            return
        elif [[ $word =~ ${switches}m ]]; then
            [[ $word =~ ${switches}mvaf\.main$ ]]
            return
        elif [[ $word =~ ${switches}[WX]$ ]] || [ "$word" = --check-hash-based-pycs ]; then
            i=$((i + 1))
        elif ! [[ $word =~ ${switches}[WX]. || $word =~ ^-[bBdEhiIOPqRsSuvVx]+$ || $word =~ ^--[a-z] ]]; then
            is_vaf_script "$word"
            return
        fi
    done
    return 1
}

# Is ARGV any program of VAF's: VAF in Python, the vaf script as the program itself, or the
# llama server?
is_vaf_command() {
    local prog=${ARGV[0]-}
    prog=${prog##*/}
    case "$prog" in
        vaf|llama-server) return 0 ;;
    esac
    is_vaf_python
}

# The pids of every Python running VAF, one per line. pgrep only narrows the search: it sees
# the arguments joined, and what decides is each one by itself (is_vaf_python).
vaf_python_pids() {
    local pid
    for pid in $(pgrep -f vaf 2>/dev/null || true); do
        process_arguments "$pid"
        if is_vaf_python; then echo "$pid"; fi
    done
}

# ============================================================
# STATUS
# ============================================================
cmd_status() {
    echo ""
    echo "=== VAF Status ==="
    echo ""

    # VAF backend — probe the live backend on :8001 so we report correctly no
    # matter how VAF was started.  The .vaf.pid file is only written by
    # 'vaf.sh start', so it is treated as secondary info, not the source of truth.
    if backend_is_up; then
        if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
            ok "VAF is running (PID $(cat "$PID_FILE"))"
        else
            [ -f "$PID_FILE" ] && rm -f "$PID_FILE"
            ok "VAF is running (backend on :${BACKEND_PORT} — started outside vaf.sh, no PID file)"
        fi
    else
        # Backend not answering — clean up any stale PID file and report down.
        if [ -f "$PID_FILE" ]; then
            warn "VAF is not running (stale PID file removed)"
            rm -f "$PID_FILE"
        else
            warn "VAF is not running"
        fi
    fi

    # llama-server
    LLAMA_PID=$(pgrep -f "llama-server" 2>/dev/null | head -1)
    if [ -n "$LLAMA_PID" ]; then
        ok "llama-server is running (PID $LLAMA_PID)"
    else
        warn "llama-server is not running"
    fi

    # Docker containers
    echo ""
    info "Docker containers:"
    CONTAINER_LIST=$("$DOCKER" ps --format "{{.Names}}\t{{.Status}}" 2>/dev/null | grep "vaf-" || true)
    if [ -n "$CONTAINER_LIST" ]; then
        while IFS= read -r line; do
            NAME=$(echo "$line" | cut -f1)
            STATUS=$(echo "$line" | cut -f2-)
            if echo "$STATUS" | grep -qi "unhealthy"; then
                warn "$NAME  →  $STATUS"
            elif echo "$STATUS" | grep -qi "health: starting"; then
                info "$NAME  →  $STATUS"
            else
                echo -e "  ${GREEN}[OK]${NC}  $NAME  →  $STATUS"
            fi
        done <<< "$CONTAINER_LIST"
    else
        warn "No VAF Docker containers active"
    fi
    echo ""
}

# ============================================================
# START
# ============================================================
cmd_start() {
    echo ""
    echo "=== Starting VAF ==="
    echo ""

    # Check if already running — probe the live backend first so we also catch
    # an instance started via the tray / native wrapper (which writes no
    # .vaf.pid).  Order: health (:8001) → PID file → only then spawn.  This
    # prevents a second instance fighting over port 8001.
    if backend_is_up; then
        if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
            warn "VAF is already running (PID $(cat "$PID_FILE"))"
        else
            warn "VAF is already running (backend on :${BACKEND_PORT} — started outside vaf.sh)"
        fi
        exit 0
    fi
    # Backend not answering — drop any stale PID file before starting.
    [ -f "$PID_FILE" ] && rm -f "$PID_FILE"

    # Check venv
    if [ ! -f "$PYTHON" ]; then
        err "Virtual environment not found: $PYTHON"
        err "Please run: python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt && pip install -e ."
        exit 1
    fi

    # The Docker services are started by VAF itself once it runs (vaf/core/service_stack.py,
    # from the tray's startup), with the env file that holds the Redis password; a compose
    # call here went without it. Only the state of containers already up is reported.
    if "$DOCKER" info &>/dev/null; then
        # Warn about unhealthy containers
        UNHEALTHY=$("$DOCKER" ps --format "{{.Names}}\t{{.Status}}" 2>/dev/null | grep "vaf-" | grep -i "unhealthy" || true)
        if [ -n "$UNHEALTHY" ]; then
            while IFS= read -r line; do
                NAME=$(echo "$line" | cut -f1)
                STATUS=$(echo "$line" | cut -f2-)
                warn "Container unhealthy: $NAME ($STATUS)"
            done <<< "$UNHEALTHY"
        fi
    else
        warn "Docker not reachable — Memory System unavailable"
    fi

    # Log directory
    mkdir -p "$LOG_DIR"

    # Start VAF in headless background mode
    # VAF_NATIVE_WRAPPER=1 triggers run_headless() in tray.py:
    #   - Starts FastAPI/Uvicorn backend on :8001
    #   - The backend serves the web interface on the same port
    #   - Blocks on signal.pause() (SIGTERM-safe, no terminal needed)
    info "Starting VAF (headless mode)..."
    source "$DIR/scripts/clean_pythonpath.sh"
    export VAF_NATIVE_WRAPPER=1
    nohup "$PYTHON" "$DIR/vaf" tray > "$LOG_DIR/vaf_run.log" 2>&1 &
    PID=$!
    echo "$PID" > "$PID_FILE"

    # Wait up to 15 seconds for backend to come up on the API port
    info "Waiting for backend to start..."
    for i in $(seq 1 15); do
        sleep 1
        if ! kill -0 "$PID" 2>/dev/null; then
            err "VAF process exited unexpectedly"
            err "Check log: $LOG_DIR/vaf_run.log"
            rm -f "$PID_FILE"
            exit 1
        fi
        if backend_is_up; then
            ok "VAF started (PID $PID) — backend on :${BACKEND_PORT}"
            break
        fi
        if [ "$i" -eq 15 ]; then
            ok "VAF started (PID $PID) — backend still initializing, check logs"
        fi
    done

    ok "Log: $LOG_DIR/vaf_run.log"
    ok "Open in browser: http://localhost:${BACKEND_PORT} (http://localhost:8005 while HTTPS is on)"
    echo ""
}

# ============================================================
# STOP
# ============================================================
cmd_stop() {
    echo ""
    echo "=== Stopping VAF ==="
    echo ""

    # 1. Stop main VAF process gracefully (SIGTERM)
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if kill -0 "$PID" 2>/dev/null; then
            info "Stopping VAF process (PID $PID)..."
            kill -TERM "$PID" 2>/dev/null
            # Wait up to 10 seconds
            for i in $(seq 1 10); do
                sleep 1
                if ! kill -0 "$PID" 2>/dev/null; then
                    ok "VAF stopped cleanly"
                    break
                fi
                if [ "$i" -eq 10 ]; then
                    warn "Process not responding — forcing shutdown..."
                    kill -KILL "$PID" 2>/dev/null || true
                    ok "VAF stopped (forced)"
                fi
            done
        else
            warn "PID $PID no longer exists"
        fi
        rm -f "$PID_FILE"
    else
        warn "No PID file found — searching for running VAF processes..."
    fi

    # 2. A development server of the web interface (the backend serves the built one)
    NEXT_PIDS=$(pgrep -f "next dev" 2>/dev/null || true)
    if [ -n "$NEXT_PIDS" ]; then
        echo "$NEXT_PIDS" | xargs kill -TERM 2>/dev/null || true
    fi

    # 4. Stop any remaining VAF Python processes.
    PIDS=$(vaf_python_pids)
    if [ -n "$PIDS" ]; then
        echo "$PIDS" | xargs kill -TERM 2>/dev/null || true
        sleep 2
        REMAINING=$(vaf_python_pids)
        if [ -n "$REMAINING" ]; then
            echo "$REMAINING" | xargs kill -KILL 2>/dev/null || true
        fi
        ok "VAF Python processes stopped"
    fi

    # 5. Stop llama-server gracefully. Known gap: this stops every llama-server of this user,
    # one started by hand included; VAF's own is told apart only by its configured port, which
    # this script does not read.
    LLAMA_PIDS=$(pgrep -f "llama-server" 2>/dev/null || true)
    if [ -n "$LLAMA_PIDS" ]; then
        info "Stopping llama-server..."
        echo "$LLAMA_PIDS" | xargs kill -TERM 2>/dev/null || true
        sleep 3
        REMAINING=$(pgrep -f "llama-server" 2>/dev/null || true)
        if [ -n "$REMAINING" ]; then
            echo "$REMAINING" | xargs kill -KILL 2>/dev/null || true
        fi
        ok "llama-server stopped"
    fi

    # 6. Release VAF ports (8001 = web server and web interface, 8005 = its plain
    # channel while TLS is on, 8080 = llama). Not 3000: nothing of VAF listens there
    # any more, and whatever does belongs to someone else.
    for PORT in 8001 8005 8080; do
        # Two Linux-isms in one line before this: `ss` (iproute2, absent on macOS)
        # and `grep -oP` (a GNU extension BSD grep refuses outright with "invalid
        # option -- P"). So on a Mac the port was never released, and `vaf.sh stop`
        # left the web UI holding its port while reporting that it had stopped.
        PID_ON_PORT=$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1 || true)
        if [ -z "$PID_ON_PORT" ] && command -v ss >/dev/null 2>&1; then
            # sed, not grep -oP: the capture works on both BSD and GNU.
            PID_ON_PORT=$(ss -tlnp 2>/dev/null | grep ":$PORT " | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | head -1 || true)
        fi
        if [ -n "$PID_ON_PORT" ]; then
            # Only a listener of VAF's own (is_vaf_command): another program may hold the
            # port (8005 while VAF runs without TLS), and stopping VAF must not stop it.
            process_arguments "$PID_ON_PORT"
            if is_vaf_command; then
                kill -TERM "$PID_ON_PORT" 2>/dev/null || true
                ok "Port $PORT released"
            else
                # The process's own name (comm: on macOS its executable's path), not the
                # first word of its command line, which a space in a path would cut short.
                NAME_ON_PORT=$(ps -o comm= -p "$PID_ON_PORT" 2>/dev/null | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' || true)
                NAME_ON_PORT=${NAME_ON_PORT##*/}
                if [ -n "$NAME_ON_PORT" ]; then
                    warn "Port $PORT is held by another program (PID $PID_ON_PORT, $NAME_ON_PORT), left running"
                else
                    warn "Port $PORT is held by another program (PID $PID_ON_PORT), left running"
                fi
            fi
        fi
    done

    # 7. Stop Docker containers
    if "$DOCKER" info &>/dev/null; then
        if "$DOCKER" ps --format "{{.Names}}" 2>/dev/null | grep -q "vaf-"; then
            info "Stopping Docker containers..."
            "$DOCKER" compose -f "$COMPOSE_FILE" down 2>/dev/null && ok "Docker containers stopped" || warn "Could not stop Docker containers"
        fi
    fi

    ok "VAF fully stopped"
    echo ""
}

# ============================================================
# RESTART
# ============================================================
cmd_restart() {
    echo ""
    echo "=== Restarting VAF ==="
    cmd_stop
    echo ""
    for i in 5 4 3 2 1; do
        printf "  ${CYAN}[..]${NC}  Starting in %s...\r" "$i"
        sleep 1
    done
    echo ""
    cmd_start
}

# ============================================================
# MAIN
# ============================================================
case "${1:-}" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    *)
        echo ""
        echo "Usage: $0 {start|stop|restart|status}"
        echo ""
        echo "  start    - Start VAF + Docker"
        echo "  stop     - Stop VAF cleanly"
        echo "  restart  - Restart VAF"
        echo "  status   - Show current status"
        echo ""
        exit 1
        ;;
esac
