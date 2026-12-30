#!/bin/bash
#
# VAF - Veyllo Agentic Framework - Cross-Platform Installer
# Supports: macOS (Intel/Apple Silicon) and Linux (Debian/Ubuntu/Fedora/Arch)
#
# Usage:
#   ./install.sh                 # Full installation
#   ./install.sh --skip-docker   # Skip Docker setup
#   ./install.sh --help          # Show help
#
# Requirements:
#   - Python 3.10-3.13 (the installer provisions one via uv when none is present)
#   - Internet connection
#   - A container runtime (REQUIRED: database for users/auth/setup + memory)
#

set -e

# ============================================================================
# CONFIGURATION
# ============================================================================
MIN_PYTHON_VERSION="3.10"
# Highest SUPPORTED minor - must match the CI matrix (.github/workflows/ci.yml /
# ci-nightly.yml); tests/test_installer_python_gate.py fails when they drift.
# A NEWER Python is rejected on purpose: brand-new releases lack prebuilt wheels
# for key packages (pip then tries source builds and fails), so the installer
# provisions a supported interpreter via uv instead.
MAX_PYTHON_VERSION="3.13"
# macOS 12 (Darwin 21): one of VAF's packages has no file for Python 3.13 there
# (_NOT_SUPPORTED in scripts/check_requirements_lock.py), so 3.13 is passed over like a newer one.
if [ "$(uname -s)" = "Darwin" ] && [ "$(uname -r | cut -d. -f1)" = "21" ]; then
    MAX_PYTHON_VERSION="3.12"
fi
# What the web UI build (Next.js) and the WhatsApp bridge (vaf/whatsapp_node/package.json) need.
MIN_NODE_VERSION="20"
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Returns 0 when the major.minor version "$1" lies within
# [MIN_PYTHON_VERSION, MAX_PYTHON_VERSION]. Compares major.minor as INTEGERS,
# never as floats ("3.9" >= "3.10" would be wrongly true as a float).
python_version_supported() {
    local v="$1"
    local v_maj=${v%%.*} v_min=${v#*.}
    v_min=${v_min%%.*}
    local lo_maj=${MIN_PYTHON_VERSION%%.*} lo_min=${MIN_PYTHON_VERSION#*.}
    lo_min=${lo_min%%.*}
    local hi_maj=${MAX_PYTHON_VERSION%%.*} hi_min=${MAX_PYTHON_VERSION#*.}
    hi_min=${hi_min%%.*}
    [ -n "$v_maj" ] && [ -n "$v_min" ] || return 1
    { [ "$v_maj" -gt "$lo_maj" ] || { [ "$v_maj" -eq "$lo_maj" ] && [ "$v_min" -ge "$lo_min" ]; }; } || return 1
    { [ "$v_maj" -lt "$hi_maj" ] || { [ "$v_maj" -eq "$hi_maj" ] && [ "$v_min" -le "$hi_min" ]; }; } || return 1
    return 0
}

# Returns 0 when interpreter "$1" has tarfile's data filter (3.10.12, 3.11.4, 3.12 and up).
# VAF unpacks the local engine (llama.cpp) and Piper from tar.gz archives only through that
# filter and refuses to on a Python without it, which an in-range version can still be:
# Debian 12 and Raspberry Pi OS ship 3.11.2, python.org's last macOS installer of 3.10 is
# 3.10.11. Asked of the interpreter itself, never read from a version number.
# The selection loop runs before the cd into the project, so the current folder can be any
# folder, and a module planted there must not run here. Two steps:
#   1. The interpreter is resolved in the caller's folder, since a pyenv, asdf or mise shim
#      picks its Python by that folder (.python-version, .tool-versions), and the installer
#      uses the same command from there. -I keeps that call from loading anything from the
#      folder or PYTHONPATH (3.13 imports linecache for -c before any code runs; measured).
#   2. The resolved absolute interpreter is asked from "/", a folder only root can write to,
#      so the "" that -c puts first on sys.path names "/". Only the absolute PYTHONPATH
#      entries are passed on (scripts/clean_pythonpath.sh), for this one call: a relative or empty one would resolve under
#      "/" too (relative "tmp" is the world-writable /tmp) and sit before the standard
#      library. Absolute entries stay, because a sitecustomize there is how a test, or the
#      person, shapes this interpreter.
# Named boundary: a module on an absolute PYTHONPATH entry, or in the interpreter's own
# site-packages, comes from the person's own environment, not from this probe.
# install.ps1 needs no such check: every Windows asset is a zip (vaf/core/backend.py,
# vaf/core/speech.py), and zipfile has no filter to lack.
python_unpacks_safely() {
    local real
    real=$("$1" -I -c 'import sys; print(sys.executable)' 2>/dev/null) || return 1
    case "$real" in /*) ;; *) return 1 ;; esac
    [ -x "$real" ] || return 1
    (
        cd / || exit 1
        source "$PROJECT_ROOT/scripts/clean_pythonpath.sh" || exit 1
        exec "$real" -c 'import sys, tarfile; sys.exit(0 if hasattr(tarfile, "data_filter") else 1)'
    ) 2>/dev/null
}

# The system packages of a Linux install, one line per install call: the line is that call's
# argument list. "$1" is the package manager, "$2" the installation mode. A server leaves out
# what only a desktop session uses: the PortAudio headers (the terminal microphone), the
# GTK/AppIndicator libraries of the tray icon and the PyGObject build headers. It keeps git,
# ffmpeg (messenger voice replies), tesseract (OCR) and the compiler with the Python headers
# (pip may build a package that has no wheel). On apt, ffmpeg goes in its own call without
# Recommends: those pull pocketsphinx's model, GTK 3, icon themes and video drivers onto a
# server. Each list is ONE call because a single unknown package name aborts a whole
# transaction; the WebKitGTK name differs between releases and is tried separately below.
linux_install_calls() {
    case "$1:$2" in
        apt:server)
            echo "python3-dev python3-venv build-essential git tesseract-ocr tesseract-ocr-deu"
            echo "--no-install-recommends ffmpeg"
            ;;
        apt:*)
            echo "portaudio19-dev python3-dev python3-venv build-essential git ffmpeg tesseract-ocr tesseract-ocr-deu python3-gi gir1.2-ayatanaappindicator3-0.1 libgirepository1.0-dev libcairo2-dev"
            ;;
        dnf:server|yum:server)
            echo "python3-devel gcc git ffmpeg tesseract tesseract-langpack-deu"
            ;;
        dnf:*|yum:*)
            echo "portaudio-devel python3-devel gcc git ffmpeg tesseract tesseract-langpack-deu python3-gobject3 libappindicator-gtk3 gobject-introspection-devel cairo-devel"
            ;;
        pacman:server)
            echo "python git ffmpeg tesseract tesseract-data-deu base-devel"
            ;;
        pacman:*)
            echo "portaudio python git ffmpeg tesseract tesseract-data-deu base-devel python-gobject webkit2gtk libappindicator-gtk3 gobject-introspection cairo"
            ;;
        zypper:server)
            echo "python3-devel gcc git ffmpeg tesseract-ocr tesseract-ocr-traineddata-german nodejs-default npm-default docker-compose"
            ;;
        zypper:*)
            echo "portaudio-devel alsa-devel python3-devel gcc git ffmpeg tesseract-ocr tesseract-ocr-traineddata-german nodejs-default npm-default docker-compose typelib-1_0-WebKit2-4_1 libwebkit2gtk-4_1-0 typelib-1_0-AyatanaAppIndicator3-0_1 gobject-introspection-devel cairo-devel"
            ;;
    esac
}

# Runs every install call linux_install_calls prints for this machine. The calls are read
# into an array first, so no package manager reads its stdin from the list.
install_linux_packages() {
    local _call
    local -a _calls
    mapfile -t _calls < <(linux_install_calls "$PKG_MANAGER" "$INSTALL_MODE")
    for _call in "${_calls[@]}"; do
        print_info "Installing: $_call"
        # shellcheck disable=SC2086  # the line is the argument list of one call
        $INSTALL_CMD $_call 2>/dev/null || print_warning "Some packages may have failed"
    done
}

# The set of locked Python packages of an installation mode, as scripts/install_lock.py names
# it: a server leaves out what only a desktop session uses.
python_package_set() {
    if [[ "$1" == "server" ]]; then
        echo "headless"
    else
        echo "desktop"
    fi
}

# The same sentence as scripts/install_lock.py prints (tests/test_install_lock.py pins it).
CHECKSUM_MESSAGE="A package did not match the checksum recorded for this VAF version, so it was not installed. Often a proxy, a package mirror or a virus scanner changed the download. Try again later or on another network. If it stays, please report it at https://github.com/Veyllo-Labs/VAF/issues."

# Flags
SKIP_DOCKER=false
VERBOSE=false
INSTALL_MODE=""   # "" = undecided; set by --server/--desktop or the interactive prompt
INSTALL_PROFILE="" # "" = keep what is set; local | api via --profile or the prompt

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
MAGENTA='\033[0;35m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

# Functions
print_step()    { echo -e "\n${CYAN}>> $1${NC}"; }
print_success() { echo -e "  ${GREEN}[OK] $1${NC}"; }
print_warning() { echo -e "  ${YELLOW}[!] $1${NC}"; }
print_error()   { echo -e "  ${RED}[X] $1${NC}"; }
print_info()    { echo -e "  ${NC}[i] $1${NC}"; }

# ============================================================================
# ARGUMENT PARSING
# ============================================================================
while [[ $# -gt 0 ]]; do
    case $1 in
        --skip-docker)
            SKIP_DOCKER=true
            shift
            ;;
        --server)
            if [[ "$INSTALL_MODE" == "desktop" ]]; then
                echo "Conflicting options: --server and --desktop"
                exit 1
            fi
            INSTALL_MODE="server"
            shift
            ;;
        --desktop)
            if [[ "$INSTALL_MODE" == "server" ]]; then
                echo "Conflicting options: --server and --desktop"
                exit 1
            fi
            INSTALL_MODE="desktop"
            shift
            ;;
        --profile|--profile=*)
            if [[ "$1" == --profile=* ]]; then _p="${1#--profile=}"; shift
            else _p="${2:-}"; shift; [[ $# -gt 0 ]] && shift; fi
            if [[ "$_p" != "local" && "$_p" != "api" ]]; then
                echo "--profile takes local or api"
                exit 1
            fi
            INSTALL_PROFILE="$_p"
            ;;
        --verbose|-v)
            VERBOSE=true
            shift
            ;;
        --help|-h)
            echo "VAF Installer - Cross-Platform Setup Script"
            echo ""
            echo "Usage: ./install.sh [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --skip-docker    Skip Docker installation/setup"
            echo "  --server         Server mode: always-on service, LAN via HTTPS, boot autostart (Linux only)"
            echo "  --desktop        Desktop mode: personal use, local only, system tray (default)"
            echo "  --profile local  Local models and speech run on this machine (default)"
            echo "  --profile api    No local models: chat and speech through API providers (small servers)"
            echo "  --verbose, -v    Show verbose output"
            echo "  --help, -h       Show this help message"
            echo ""
            exit 0
            ;;
        *)
            echo "Unknown option: $1"
            exit 1
            ;;
    esac
done

# ============================================================================
# BANNER
# ============================================================================
echo -e "${MAGENTA}"
cat << 'EOF'

   ===============================================================
      VAF - Veyllo Agentic Framework  (Cross-Platform Installer)
      Python + FastAPI + Next.js + pgvector + Local LLM
   ===============================================================

EOF
echo -e "${NC}"

# The installer reads scripts and requirement files of the repository around it. Said before
# anything is installed: without them every Python on the machine would look unfit.
if [ ! -f "$PROJECT_ROOT/scripts/clean_pythonpath.sh" ]; then
    print_error "Files of the VAF repository are missing in $PROJECT_ROOT."
    print_info "Get all of it: git clone https://github.com/Veyllo-Labs/VAF.git && cd VAF && ./install.sh"
    exit 1
fi

# ============================================================================
# SYSTEM DETECTION
# ============================================================================
print_step "Detecting System Configuration..."

OS_TYPE=""
OS_NAME=""
PKG_MANAGER=""
INSTALL_CMD=""
ARCH=$(uname -m)

if [[ "$OSTYPE" == "darwin"* ]]; then
    OS_TYPE="macos"
    OS_NAME="macOS"
    
    # Check for Apple Silicon
    if [[ "$ARCH" == "arm64" ]]; then
        print_info "macOS (Apple Silicon - $ARCH)"
    else
        print_info "macOS (Intel - $ARCH)"
    fi
    
    # Check for Homebrew
    if command -v brew &> /dev/null; then
        PKG_MANAGER="brew"
        INSTALL_CMD="brew install"
        print_success "Homebrew detected"
    else
        print_warning "Homebrew not found"
        print_info "Install from: https://brew.sh"
        echo ""
        echo -e "  Run: ${CYAN}/bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\"${NC}"
        echo ""
        if [[ -t 0 ]]; then
            read -p "  Install Homebrew now? (Y/n) " response
        else
            response="Y"  # non-interactive (piped/CI): auto-install so the installer just runs through
        fi
        if [[ "$response" != "n" && "$response" != "N" ]]; then
            /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
            # The Homebrew installer only writes a shellenv line to ~/.zprofile; it does NOT touch
            # the CURRENT process PATH. Source it now so brew/colima/docker resolve in this same run
            # (otherwise every later `brew install` here is command-not-found and silently no-ops).
            for _bp in /opt/homebrew/bin /usr/local/bin; do
                if [ -x "$_bp/brew" ]; then eval "$("$_bp/brew" shellenv)"; break; fi
            done
            if ! command -v brew &> /dev/null; then
                print_error "Homebrew installed but not on PATH - open a new terminal and re-run ./install.sh"
                exit 1
            fi
            PKG_MANAGER="brew"
            INSTALL_CMD="brew install"
        else
            print_error "Homebrew is required for macOS installation"
            exit 1
        fi
    fi

elif [[ "$OSTYPE" == "linux-gnu"* ]]; then
    OS_TYPE="linux"
    
    # Detect Linux distribution
    if [ -f /etc/os-release ]; then
        . /etc/os-release
        OS_NAME="$NAME"
        
        case "$ID" in
            ubuntu|debian|pop|linuxmint)
                PKG_MANAGER="apt"
                INSTALL_CMD="sudo apt-get install -y"
                ;;
            fedora|rhel|centos|rocky|almalinux)
                PKG_MANAGER="dnf"
                INSTALL_CMD="sudo dnf install -y"
                if ! command -v dnf &> /dev/null; then
                    PKG_MANAGER="yum"
                    INSTALL_CMD="sudo yum install -y"
                fi
                ;;
            arch|manjaro|endeavouros)
                PKG_MANAGER="pacman"
                INSTALL_CMD="sudo pacman -S --noconfirm"
                ;;
            opensuse*)
                PKG_MANAGER="zypper"
                INSTALL_CMD="sudo zypper install -y"
                ;;
            *)
                print_warning "Unknown Linux distribution: $ID"
                PKG_MANAGER="unknown"
                ;;
        esac
    else
        OS_NAME="Linux"
        print_warning "Could not detect Linux distribution"
    fi

    # Immutable/transactional distros (MicroOS, Leap Micro) keep the root
    # filesystem read-only; every package/service step below assumes a mutable
    # root, so refuse EARLY with a clear message instead of failing mid-run.
    # Kept narrow (exact os-release IDs, or transactional-update plus an actually
    # read-only /) so Tumbleweed with the tool merely installed does not match.
    IMMUTABLE_OS=false
    case "${ID:-}" in
        opensuse-microos|opensuse-leap-micro) IMMUTABLE_OS=true ;;
    esac
    if [[ "$IMMUTABLE_OS" != "true" ]] && command -v transactional-update >/dev/null 2>&1 \
        && findmnt -no OPTIONS / 2>/dev/null | tr ',' '\n' | grep -qx ro; then
        IMMUTABLE_OS=true
    fi
    if [[ "$IMMUTABLE_OS" == "true" ]]; then
        print_error "Immutable/transactional distribution detected (${ID:-unknown})."
        print_info "This installer does not support it yet: package installs need transactional-update and a reboot."
        print_info "Support is planned. Until then use a standard distribution (openSUSE Leap/Tumbleweed, Ubuntu, Fedora, Arch) or run VAF in a container/VM."
        exit 1
    fi

    print_info "$OS_NAME ($ARCH)"
    if [[ "$PKG_MANAGER" != "unknown" ]]; then
        print_success "Package manager: $PKG_MANAGER"
    fi
else
    print_error "Unsupported operating system: $OSTYPE"
    exit 1
fi

# ============================================================================
# INSTALLATION MODE (desktop vs server)
# ============================================================================
SETUP_AUTOSTART=false
SETUP_LAN=false
if [[ "$OS_TYPE" == "linux" ]]; then
    if [[ -n "$INSTALL_MODE" ]]; then
        print_success "Installation mode: $INSTALL_MODE (via flag)"
    elif [[ -t 0 ]]; then
        echo ""
        print_step "Installation Mode..."
        echo ""
        echo -e "  ${CYAN}[1] Desktop${NC}   personal use, local only, system tray (default)"
        echo -e "  ${CYAN}[2] Server${NC}    always-on service, LAN accessible via HTTPS, starts at boot"
        echo ""
        read -p "  Choose [1/2, default 1]: " _mode_response
        if [[ "$_mode_response" == "2" ]]; then
            INSTALL_MODE="server"
            print_success "Server mode selected"
        else
            INSTALL_MODE="desktop"
            print_success "Desktop mode selected"
        fi
    else
        # Non-interactive without a flag (e.g. curl | bash): desktop is the
        # safe default; a server install must be requested with --server.
        INSTALL_MODE="desktop"
    fi
    if [[ "$INSTALL_MODE" == "server" ]]; then
        SETUP_AUTOSTART=true
        SETUP_LAN=true
        print_info "Server install: no tray icon, desktop window or terminal microphone (docs/setup/SERVER_MODE.md)"
    fi
else
    if [[ "$INSTALL_MODE" == "server" ]]; then
        print_error "Server mode is Linux-only (systemd service). Re-run without --server."
        exit 1
    fi
    INSTALL_MODE="desktop"
fi

# ============================================================================
# INFERENCE PROFILE (local models or none) - docs/setup/INSTALL_PROFILES.md
# ============================================================================
if [[ -n "$INSTALL_PROFILE" ]]; then
    print_success "Profile: $INSTALL_PROFILE (via flag)"
elif [[ -t 0 ]]; then
    # A re-run offers what is set as the default, so Enter never switches a lean server
    # back to downloading models.
    _profile_default=1
    if grep -qs '"inference_profile": *"api"' "$HOME/.vaf/config.json"; then
        _profile_default=2
    fi
    echo ""
    print_step "Profile..."
    echo ""
    echo -e "  ${CYAN}[1] Full (local)${NC}  local models and speech run on this machine"
    echo -e "  ${CYAN}[2] Lean (API)${NC}    no local models; chat and speech through API providers"
    echo -e "                     (for small servers: about 4 GB of memory limits instead of 8)"
    echo ""
    while true; do
        read -p "  Choose [1/2, default $_profile_default]: " _profile_response
        _profile_response="${_profile_response:-$_profile_default}"
        case "$_profile_response" in
            1) INSTALL_PROFILE="local"; break ;;
            2) INSTALL_PROFILE="api"; break ;;
            *) print_warning "Type 1 or 2, or press Enter for $_profile_default." ;;
        esac
    done
    print_success "Profile: $INSTALL_PROFILE"
fi

# ============================================================================
# 1. PYTHON CHECK
# ============================================================================
print_step "Checking Python Installation..."

PYTHON_CMD=""
PYTHON_VERSION=""
USE_UV=false

# Try python3 first, then python. Accept ONLY the supported range (MIN..MAX): a too-NEW
# Python is as unusable as a too-old one (no prebuilt wheels yet -> pip source builds fail,
# e.g. pyaudio's portaudio.h on 3.14). An out-of-range find falls through to the uv path,
# which provisions a supported interpreter. Comparison is integer major.minor, never float
# ("3.9 >= 3.10" would be wrongly true as a float) - see python_version_supported().
# An in-range Python whose tarfile has no data filter (python_unpacks_safely) is passed over
# the same way: VAF would install, but never unpack the local engine or Piper.
UNSUPPORTED_PYTHON=""
UNSAFE_TAR_PYTHON=""
for cmd in python3 python; do
    if command -v $cmd &> /dev/null; then
        version=$($cmd --version 2>&1 | grep -oE '[0-9]+\.[0-9]+' | head -1)
        if python_version_supported "$version"; then
            if python_unpacks_safely "$cmd"; then
                PYTHON_CMD=$cmd
                PYTHON_VERSION=$version
                break
            elif [ -z "$UNSAFE_TAR_PYTHON" ]; then
                UNSAFE_TAR_PYTHON=$($cmd --version 2>&1 | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' | head -1)
            fi
        elif [ -n "$version" ] && [ -z "$UNSUPPORTED_PYTHON" ]; then
            UNSUPPORTED_PYTHON=$version
        fi
    fi
done
if [[ -n "$UNSAFE_TAR_PYTHON" && -z "$PYTHON_CMD" ]]; then
    print_warning "Python $UNSAFE_TAR_PYTHON found, but it is too old to install the local AI engine safely."
    print_info "VAF needs 3.10.12, 3.11.4 or newer - provisioning a supported Python via uv instead."
elif [[ -n "$UNSUPPORTED_PYTHON" && -z "$PYTHON_CMD" ]]; then
    print_warning "Python $UNSUPPORTED_PYTHON found, but VAF supports $MIN_PYTHON_VERSION-$MAX_PYTHON_VERSION (the CI-tested range)."
    print_info "Out-of-range interpreters are not covered by CI or prebuilt wheels - provisioning a supported Python via uv instead."
fi

# Prefer uv: it provisions Python without sudo, so a bare machine needs nothing
# pre-installed. Install uv when neither a suitable Python nor uv is present.
if [[ -z "$PYTHON_CMD" ]] && ! command -v uv &> /dev/null; then
    print_warning "No suitable Python found - installing uv (provisions Python, no sudo)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh 2>/dev/null || print_warning "uv install failed"
    export PATH="$HOME/.local/bin:$PATH"
fi

if command -v uv &> /dev/null; then
    USE_UV=true
    print_success "Using uv to manage Python ($(command -v uv))"
elif [[ -n "$PYTHON_CMD" ]]; then
    print_success "Python $PYTHON_VERSION found ($PYTHON_CMD)"
else
    print_error "No supported Python ($MIN_PYTHON_VERSION-$MAX_PYTHON_VERSION) found and uv could not be installed!"
    if [[ -n "$UNSAFE_TAR_PYTHON" ]]; then
        print_info "Python $UNSAFE_TAR_PYTHON was found, but it is too old to install the local AI engine safely."
    fi
    echo ""
    if [[ "$OS_TYPE" == "macos" ]]; then
        echo -e "  Install with: ${CYAN}brew install python@3.12${NC}  or  ${CYAN}curl -LsSf https://astral.sh/uv/install.sh | sh${NC}"
    elif [[ -n "$UNSAFE_TAR_PYTHON" ]]; then
        # The distribution's own python3 is the one that is too old (Debian 12: 3.11.2).
        echo -e "  Install uv: ${CYAN}curl -LsSf https://astral.sh/uv/install.sh | sh${NC}  or a Python 3.12 or newer package"
    else
        echo -e "  Install Python via your package manager, or: ${CYAN}curl -LsSf https://astral.sh/uv/install.sh | sh${NC}"
    fi
    exit 1
fi

# ============================================================================
# 2. SYSTEM DEPENDENCIES
# ============================================================================
print_step "Installing System Dependencies..."

if [[ "$OS_TYPE" == "macos" ]]; then
    # macOS dependencies via Homebrew
    DEPS="portaudio git ffmpeg tesseract tesseract-lang"
    print_info "Installing: $DEPS"
    brew install $DEPS 2>/dev/null || print_warning "Some packages may already be installed"
    
elif [[ "$OS_TYPE" == "linux" ]]; then
    case "$PKG_MANAGER" in
        apt)
            print_info "Updating package lists..."
            sudo apt-get update -qq || print_warning "apt update failed - continuing with cached lists"
            # The package lists live in linux_install_calls (top of this file).
            install_linux_packages
            # WebKitGTK typelib (used by the AppIndicator tray icon; the app window uses Qt, so this is
            # non-fatal): try 4.1 (Ubuntu 24.04+), fall back to 4.0 (22.04), best-effort. A server has
            # no tray icon.
            if [[ "$INSTALL_MODE" != "server" ]]; then
                $INSTALL_CMD gir1.2-webkit2-4.1 2>/dev/null \
                    || $INSTALL_CMD gir1.2-webkit2-4.0 2>/dev/null \
                    || print_warning "WebKitGTK typelib unavailable (tray icon may not load; app window unaffected)"
            fi
            ;;
        dnf|yum)
            install_linux_packages
            # WebKitGTK kept separate (Fedora 39+ ships webkit2gtk4.1, not 4.0) so one bad name can't
            # abort the whole transaction. A server has no tray icon.
            if [[ "$INSTALL_MODE" != "server" ]]; then
                $INSTALL_CMD webkit2gtk4.1 2>/dev/null \
                    || $INSTALL_CMD webkit2gtk4.0 2>/dev/null \
                    || $INSTALL_CMD webkit2gtk3 2>/dev/null \
                    || print_warning "WebKitGTK unavailable (tray icon may not load; app window unaffected)"
            fi
            ;;
        pacman|zypper)
            install_linux_packages
            ;;
        *)
            if [[ "$INSTALL_MODE" == "server" ]]; then
                print_warning "Please manually install: git, ffmpeg, python dev headers"
            else
                print_warning "Please manually install: portaudio, git, ffmpeg, python dev headers"
            fi
            ;;
    esac

    # (PyGObject is installed into the venv AFTER it is created  see the venv step.
    #  It used to run here, but the venv does not exist yet on a first install, so the
    #  guard silently skipped it and the GTK desktop window never worked.)
fi

print_success "System dependencies installed"

# ============================================================================
# 3. GPU DETECTION
# ============================================================================
print_step "Detecting GPU for LLM Acceleration..."

GPU_TYPE="cpu"
GPU_NAME="None"

if [[ "$OS_TYPE" == "macos" ]]; then
    # Check for Apple Silicon (Metal)
    if [[ "$ARCH" == "arm64" ]]; then
        GPU_TYPE="metal"
        GPU_NAME="Apple Silicon (Metal)"
        print_success "Apple Silicon detected - Metal GPU acceleration available"
    else
        print_info "Intel Mac - CPU mode (Metal not available)"
    fi
else
    # Linux GPU detection
    if command -v nvidia-smi &> /dev/null; then
        GPU_NAME=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)
        if [[ -n "$GPU_NAME" ]]; then
            GPU_TYPE="cuda"
            print_success "NVIDIA GPU detected: $GPU_NAME"
            print_success "CUDA acceleration available"
        fi
    elif command -v rocm-smi &> /dev/null; then
        GPU_TYPE="rocm"
        GPU_NAME="AMD (ROCm)"
        print_success "AMD GPU with ROCm detected"
    elif [[ -d /sys/class/drm/card0 ]]; then
        GPU_NAME=$(cat /sys/class/drm/card0/device/uevent 2>/dev/null | grep -oP 'DRIVER=\K.*' || echo "Unknown")
        print_info "GPU detected: $GPU_NAME (may support Vulkan)"
    else
        print_info "No dedicated GPU detected - will use CPU for LLM"
    fi
fi

# ============================================================================
# 4. DOCKER DETECTION
# ============================================================================
print_step "Checking Docker Installation (for Memory System)..."

DOCKER_INSTALLED=false
DOCKER_RUNNING=false
DOCKER_COMPOSE=false
DOCKER_BIN=""
DOCKER_SUDO=""   # set to "sudo" on Linux right after auto-install, before the docker group is active in this shell

# Resolve the real docker binary via PATH. NEVER hardcode /usr/bin/docker: on macOS
# (Homebrew/Colima) docker lives in /opt/homebrew/bin or /usr/local/bin, so a hardcoded
# /usr/bin/docker check fails even when the engine is perfectly fine.
resolve_docker_bin() {
    DOCKER_BIN="$(command -v docker 2>/dev/null || true)"
}

# Poll until the daemon answers (or give up). Used after starting an engine that boots a VM.
wait_for_docker() {
    local tries=${1:-60} i=0
    resolve_docker_bin
    while [ "$i" -lt "$tries" ]; do
        if [ -n "$DOCKER_BIN" ] && $DOCKER_SUDO "$DOCKER_BIN" info &>/dev/null; then return 0; fi
        sleep 2; i=$((i+1))
        resolve_docker_bin
    done
    return 1
}

# macOS: bring a container engine up. Use whatever the user actually has - Docker Desktop
# if its app is installed; otherwise Colima (the free engine, auto-installed via Homebrew).
# Mirrors the Windows installer auto-installing Rancher: the installer must "just run through".
start_macos_engine() {
    if [ -d "/Applications/Docker.app" ] || [ -d "$HOME/Applications/Docker.app" ]; then
        print_info "Docker Desktop detected - starting it..."
        open -a Docker 2>/dev/null || true
    else
        if ! command -v colima &>/dev/null; then
            print_info "Installing Colima - free container engine, no Docker Desktop license needed..."
            brew install colima docker docker-compose 2>/dev/null \
                || brew install colima docker docker-compose \
                || print_warning "Colima install hit an issue - try: brew install colima docker docker-compose"
        fi
        # Size the VM to the machine: >=16GB RAM -> 8GB guest, else 4GB (DB + core are light).
        local mem=4
        local ram_gb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 8589934592) / 1073741824 ))
        [ "$ram_gb" -ge 16 ] && mem=8
        print_info "Starting Colima (provisions a small Linux VM; first start ~30-60s, ${mem}GB RAM)..."
        colima start --cpu 4 --memory "$mem" 2>/dev/null \
            || colima start 2>/dev/null \
            || print_warning "colima start failed - run it manually: colima start"
    fi
    resolve_docker_bin
}

# Linux: auto-install + start Docker via the distro package + systemd + the 'docker' group - parity
# with macOS (Colima) and Windows (Rancher) so the installer "just runs through". The group change
# only takes effect on next login, so DOCKER_SUDO lets the rest of THIS run still reach the daemon.
start_linux_engine() {
    if ! command -v docker &>/dev/null; then
        print_info "Installing Docker (distro package) - VAF needs a container engine..."
        case "$PKG_MANAGER" in
            apt)     $INSTALL_CMD docker.io docker-compose-v2 2>/dev/null || $INSTALL_CMD docker.io docker-compose 2>/dev/null || print_warning "Docker install via apt failed" ;;
            dnf|yum) $INSTALL_CMD moby-engine docker-compose 2>/dev/null || $INSTALL_CMD docker docker-compose 2>/dev/null || print_warning "Docker install via dnf/yum failed" ;;
            pacman)  $INSTALL_CMD docker docker-compose 2>/dev/null || print_warning "Docker install via pacman failed" ;;
            zypper)  $INSTALL_CMD docker docker-compose 2>/dev/null || print_warning "Docker install via zypper failed" ;;
            *)       print_warning "Unknown package manager - please install Docker manually." ;;
        esac
    fi
    # Enable + start the daemon (systemd; service fallback).
    sudo systemctl enable --now docker 2>/dev/null || sudo service docker start 2>/dev/null || true
    # Add the user to the 'docker' group so future sessions don't need sudo (active on next login).
    local _u="${USER:-$(id -un)}"
    if ! id -nG "$_u" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
        if sudo usermod -aG docker "$_u" 2>/dev/null; then
            print_info "Added '$_u' to the 'docker' group - log out and back in once to use docker/vaf without sudo."
        fi
    fi
    resolve_docker_bin
    # The group change isn't active in this shell yet: if the daemon is up but our session can't
    # reach the socket, use sudo for the remaining docker calls in this run (the stack still comes up).
    if [ -n "$DOCKER_BIN" ] && ! "$DOCKER_BIN" info &>/dev/null && sudo "$DOCKER_BIN" info &>/dev/null; then
        DOCKER_SUDO="sudo"
    fi
}

if [[ "$SKIP_DOCKER" == "false" ]]; then
    resolve_docker_bin
    if [ -n "$DOCKER_BIN" ] && "$DOCKER_BIN" info &>/dev/null; then
        DOCKER_INSTALLED=true
        DOCKER_RUNNING=true
        DOCKER_VERSION=$("$DOCKER_BIN" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)
        print_success "Container engine running (docker ${DOCKER_VERSION:-?})"
    elif [[ "$OS_TYPE" == "macos" ]]; then
        print_warning "No running container engine - VAF requires one (users, auth, setup and memory live in a PostgreSQL/pgvector container)."
        start_macos_engine
        if wait_for_docker 60; then
            DOCKER_INSTALLED=true
            DOCKER_RUNNING=true
            print_success "Container engine is up"
        else
            # Binaries are installed even if the VM is still booting; section 9 / the tray will retry.
            [ -n "$DOCKER_BIN" ] && DOCKER_INSTALLED=true
            print_warning "Container engine not ready yet - VAF will retry on launch (or run: colima start)."
        fi
    elif [[ "$OS_TYPE" == "linux" ]]; then
        print_warning "No running container engine - VAF requires one (users, auth, setup and memory live in a PostgreSQL/pgvector container)."
        start_linux_engine
        if wait_for_docker 30; then
            DOCKER_INSTALLED=true
            DOCKER_RUNNING=true
            print_success "Container engine is up"
        else
            [ -n "$DOCKER_BIN" ] && DOCKER_INSTALLED=true
            print_warning "Container engine not ready yet - VAF will retry on launch (or: sudo systemctl enable --now docker)."
        fi
    fi

    if [[ "$DOCKER_RUNNING" == "true" ]]; then
        if $DOCKER_SUDO "$DOCKER_BIN" compose version &>/dev/null || command -v docker-compose &>/dev/null; then
            DOCKER_COMPOSE=true
            print_success "Docker Compose available"
        fi
    fi
else
    print_info "Docker check skipped (--skip-docker flag)"
fi

# ============================================================================
# 5. NODE.JS CHECK
# ============================================================================
print_step "Checking Node.js Installation (for Web UI)..."

NODE_INSTALLED=false

if command -v node &> /dev/null; then
    NODE_VERSION=$(node --version | grep -oE '[0-9]+' | head -1)
    if [[ "$NODE_VERSION" -ge "$MIN_NODE_VERSION" ]]; then
        NODE_INSTALLED=true
        print_success "Node.js v$NODE_VERSION installed"
    else
        print_warning "Node.js v$NODE_VERSION is outdated (need v$MIN_NODE_VERSION+)"
    fi
else
    print_warning "Node.js not found"
fi

if [[ "$NODE_INSTALLED" == "false" ]]; then
    print_info "Downloading a portable Node.js (user-scoped, no sudo)..."
    # Fetched from the official nodejs.org dist (NOT bundled in the repo). Node core is MIT.
    NARCH=$(uname -m)
    case "$NARCH" in x86_64|amd64) NARCH=x64;; aarch64|arm64) NARCH=arm64;; esac
    if [[ "$OS_TYPE" == "macos" ]]; then NPLAT=darwin; NEXT=tar.gz; else NPLAT=linux; NEXT=tar.xz; fi
    NODE_BASE="https://nodejs.org/dist/latest-v22.x"
    NFILE=$(curl -fsSL "$NODE_BASE/SHASUMS256.txt" 2>/dev/null | grep -oE "node-v[0-9.]+-$NPLAT-$NARCH\.$NEXT" | head -1)
    if [[ -n "$NFILE" ]] && curl -fsSL "$NODE_BASE/$NFILE" -o "/tmp/$NFILE" 2>/dev/null; then
        NODE_DIR="$HOME/.vaf/node"
        rm -rf "$NODE_DIR" && mkdir -p "$NODE_DIR"
        tar -xf "/tmp/$NFILE" -C "$NODE_DIR" --strip-components=1 2>/dev/null
        export PATH="$NODE_DIR/bin:$PATH"
        if command -v node &> /dev/null; then
            NODE_INSTALLED=true
            print_success "Portable Node.js $(node --version) installed ($NODE_DIR)"
            # Persist for future launches (run_vaf.sh starts a fresh shell).
            for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
                if [[ -f "$rc" ]] && ! grep -q '.vaf/node/bin' "$rc"; then
                    echo 'export PATH="$HOME/.vaf/node/bin:$PATH"' >> "$rc"
                fi
            done
        fi
    fi
    if [[ "$NODE_INSTALLED" == "false" ]]; then
        print_info "Portable Node unavailable - installing Node via the package manager..."
        if [[ "$OS_TYPE" == "macos" ]]; then
            brew install node 2>/dev/null || true
        else
            case "$PKG_MANAGER" in
                apt)     sudo apt-get install -y nodejs npm 2>/dev/null || true ;;
                dnf|yum) $INSTALL_CMD nodejs npm 2>/dev/null || true ;;
                pacman)  sudo pacman -S --noconfirm nodejs npm 2>/dev/null || true ;;
                zypper)  $INSTALL_CMD nodejs npm 2>/dev/null || $INSTALL_CMD nodejs-default npm-default 2>/dev/null || true ;;
            esac
            # If the distro Node is too old (e.g. Ubuntu 22.04 ships Node 12) get a current LTS from NodeSource (apt).
            _nv=$(node --version 2>/dev/null | grep -oE '[0-9]+' | head -1)
            if { [[ -z "$_nv" ]] || [[ "$_nv" -lt "$MIN_NODE_VERSION" ]]; } && [[ "$PKG_MANAGER" == "apt" ]]; then
                print_info "Distro Node too old/absent - installing current LTS via NodeSource..."
                curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - 2>/dev/null \
                    && sudo apt-get install -y nodejs 2>/dev/null || true
            fi
        fi
        if command -v node &> /dev/null; then
            NODE_VERSION=$(node --version | grep -oE '[0-9]+' | head -1)
            if [[ "$NODE_VERSION" -ge "$MIN_NODE_VERSION" ]]; then
                NODE_INSTALLED=true
                print_success "Node.js v$NODE_VERSION installed (package manager)"
            fi
        fi
    fi
    if [[ "$NODE_INSTALLED" == "false" ]]; then
        print_warning "Could not install Node $MIN_NODE_VERSION+ automatically - the Web UI needs it."
        if [[ "$OS_TYPE" == "macos" ]]; then
            echo -e "  Install with: ${CYAN}brew install node${NC}"
        else
            echo -e "  Install manually, e.g. ${CYAN}sudo apt install nodejs npm${NC}"
        fi
    fi
fi

# ============================================================================
# 6. VIRTUAL ENVIRONMENT
# ============================================================================
print_step "Setting up Python Virtual Environment..."

cd "$PROJECT_ROOT"

# Drop a Windows-style venv (Scripts/ instead of bin/) so it gets recreated for this OS.
if [[ -d "venv" && ! -f "venv/bin/activate" && -f "venv/Scripts/activate" ]]; then
    print_warning "Windows virtual environment detected  recreating for this OS..."
    rm -rf venv
fi

# A venv created with a Python outside the supported range (e.g. 3.14 from an earlier
# failed run) would just reproduce the wheel-build failures - recreate it instead of
# reporting "already exists".
if [[ -d "venv/bin" ]]; then
    venv_py="venv/bin/python3"; [ -x "$venv_py" ] || venv_py="venv/bin/python"
    if [ -x "$venv_py" ]; then
        venv_version=$($venv_py --version 2>&1 | grep -oE '[0-9]+\.[0-9]+' | head -1)
        if [ -n "$venv_version" ] && ! python_version_supported "$venv_version"; then
            print_warning "Existing venv uses Python $venv_version (supported: $MIN_PYTHON_VERSION-$MAX_PYTHON_VERSION) - recreating it..."
            rm -rf venv
        elif [ -n "$venv_version" ] && ! python_unpacks_safely "$venv_py"; then
            print_warning "Existing venv uses $($venv_py --version 2>&1), too old for the local AI engine - recreating it..."
            rm -rf venv
        fi
    fi
fi

if [[ -d "venv/bin" ]]; then
    print_success "Virtual environment already exists"
elif [[ "$USE_UV" == "true" ]]; then
    # uv creates the venv (and downloads Python 3.12 if needed), without pip. The steps below
    # need one: the locked pip, by hash (--seed would fetch whichever is newest, unchecked).
    uv venv venv --python 3.12
    if ! uv pip install --python venv/bin/python --require-hashes -r .github/requirements/pip.lock; then
        # Without pip the next run would take this venv for a finished one.
        rm -rf venv
        print_error "pip could not be installed into the virtual environment (above). Run the installer again with the same options."
        exit 1
    fi
    print_success "Virtual environment created (uv, Python 3.12)"
else
    $PYTHON_CMD -m venv venv
    print_success "Virtual environment created"
fi

# Activate venv
source venv/bin/activate
print_info "Python: $(python3 --version)"

# PyGObject into the venv (Linux desktop window / pywebview GTK backend). Needs the
# gobject-introspection + cairo dev headers from the system-deps step. Done AFTER the venv
# exists  fixes the old ordering bug where it ran before venv creation and was silently skipped.
# A server has no tray icon and installs neither the headers nor PyGObject.
if [[ "$OS_TYPE" == "linux" ]] && [[ "$INSTALL_MODE" != "server" ]]; then
    # PyGObject powers the AppIndicator TRAY ICON on Linux; the window itself uses Qt/QtWebEngine, so
    # this is non-fatal. Pin < 3.52 because 3.52+ needs girepository-2.0, which Ubuntu 24.04 and older
    # distros do not ship (they have libgirepository-1.0-dev). Best-effort with a fallback to latest.
    print_info "Installing PyGObject into venv (tray icon)..."
    pip install "PyGObject<3.52" 2>/dev/null \
        || pip install PyGObject 2>/dev/null \
        || print_warning "PyGObject not installed - tray icon may be missing (the app window still works via Qt)."
fi

# ============================================================================
# 7. PYTHON DEPENDENCIES
# ============================================================================
print_step "Installing Python Dependencies..."

# Set compiler flags for audio libraries
if [[ "$OS_TYPE" == "macos" ]]; then
    export LDFLAGS="-L$(brew --prefix portaudio)/lib"
    export CFLAGS="-I$(brew --prefix portaudio)/include"
fi

# Legacy no-op guard: checkouts before the pyproject.toml migration had a setup.py
# post-install hook that read this. Kept so an update/downgrade onto such a checkout
# never re-runs platform setup (brew/venv/alias/.app) mid-install.
export VAF_SKIP_POSTINSTALL=1

# pip, the packages of this VAF version and VAF itself, every download checked against the
# lock. A missing package stops here: VAF would start and fail later, somewhere else.
if ! "$PROJECT_ROOT/venv/bin/python3" -I "$PROJECT_ROOT/scripts/install_lock.py" --set "$(python_package_set "$INSTALL_MODE")"; then
    print_error "The installation stopped, VAF is not completely installed yet. Solve what is named above, then run ./install.sh again with the same options."
    exit 1
fi

print_success "Python dependencies installed"

# The profile decides which services start below and whether models are ever downloaded,
# so it is written before the stack comes up. No flag and no prompt keeps what is set.
# A profile that could not be written stops here: the services below would otherwise
# start by the old one, the speech containers and their 7.5 GB image included.
if [[ -n "$INSTALL_PROFILE" ]]; then
    if ! "$PROJECT_ROOT/venv/bin/python3" -m vaf.main profile "$INSTALL_PROFILE" --no-stack; then
        print_error "Could not write the profile '$INSTALL_PROFILE'. Fix the error above and run the installer again with the same options."
        exit 1
    fi
fi

# ============================================================================
# 8. WEB UI SETUP
# ============================================================================
if [[ "$NODE_INSTALLED" == "true" ]]; then
    print_step "Setting up Web UI (Next.js)..."
    
    if [[ -d "web" ]]; then
        cd web
        print_info "Installing the npm packages of the Web UI (web/package-lock.json, this may take a few minutes)..."
        # npm ci: exactly the lockfile, every package checked against its checksum there.
        NPM_LOG="$(mktemp "${TMPDIR:-/tmp}/vaf-npm.XXXXXX")"
        if ! npm ci --no-fund --no-audit >"$NPM_LOG" 2>&1; then
            tail -n 20 "$NPM_LOG"
            if grep -q "EINTEGRITY" "$NPM_LOG"; then
                print_error "$CHECKSUM_MESSAGE"
            else
                print_error "The Web UI packages could not be installed. The lines above say why."
            fi
            print_error "The installation stopped, VAF is not completely installed yet. Solve what is named above, then run ./install.sh again with the same options."
            rm -f "$NPM_LOG"
            exit 1
        fi
        rm -f "$NPM_LOG"
        # VAF builds the interface only when web/out holds none (vaf/harness/ui_bundle.py): a
        # build of the version that was here before would be served with the new server.
        rm -rf out
        print_success "Web UI dependencies installed"
        cd "$PROJECT_ROOT"
    fi
fi

# ============================================================================
# 9. DOCKER SETUP (Memory System)  Smart Update
# ============================================================================
COMPOSE_FILE="docker-compose.memory.yml"
COMPOSE_CHANGED=false

# Check if docker-compose.memory.yml changed in the latest commit
if git diff --name-only HEAD~1 HEAD 2>/dev/null | grep -q "$COMPOSE_FILE"; then
    COMPOSE_CHANGED=true
    print_info "docker-compose.memory.yml changed  will update Docker stack"
elif ! $DOCKER_SUDO "${DOCKER_BIN:-docker}" ps 2>/dev/null | grep -q "vaf-memory-db"; then
    # Stack not running at all  treat as needing startup
    COMPOSE_CHANGED=true
fi

if [[ "$DOCKER_INSTALLED" == "true" ]]; then
    print_step "Setting up Memory System Docker Stack..."

    # Auto-start Docker if compose changed but daemon is not running
    if [[ "$DOCKER_RUNNING" != "true" && "$COMPOSE_CHANGED" == "true" ]]; then
        print_warning "Container engine not running - attempting to start it automatically..."
        if [[ "$OS_TYPE" == "macos" ]]; then
            start_macos_engine
        elif [[ "$OS_TYPE" == "linux" ]]; then
            start_linux_engine
        fi

        if wait_for_docker 30; then
            DOCKER_RUNNING=true
            DOCKER_COMPOSE=true
            print_success "Container engine is now running"
        else
            print_warning "Container engine did not start in time. Please start it manually."
            print_info "Then run: vaf repair (it starts the services the profile needs)"
        fi
    fi

    if [[ "$DOCKER_RUNNING" == "true" ]]; then
        if [[ -f "$COMPOSE_FILE" ]]; then
            resolve_docker_bin
            # Two-phase like the Windows installer: bring up the core (registry images) first so a
            # slow local build of tts/vaf-browser can never block the database the app needs to boot.
            # Switching an existing installation to api: the speech containers it ran keep
            # running unless they are stopped, and `vaf profile api` does that (it names the
            # services itself, so no list is kept here either).
            if [[ "$INSTALL_PROFILE" == "api" ]]; then
                # A docker group this run added is not active in this shell yet (DOCKER_SUDO):
                # VAF's own step runs with it, or it cannot reach the daemon and reports a
                # switch it could not make (measured on a fresh server install).
                if [[ -n "$DOCKER_SUDO" ]] && ! id -nG "$USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
                    # Adding the user to the group failed (start_linux_engine): sg would ask for
                    # a group password, and the step itself cannot reach the daemon either.
                    print_warning "You are not in the docker group: run sudo usermod -aG docker $USER, log in again, then: vaf profile api"
                elif [[ -n "$DOCKER_SUDO" ]] && command -v sg &>/dev/null; then
                    sg docker -c "\"$PROJECT_ROOT/venv/bin/python3\" -m vaf.main profile api" \
                        || print_warning "Could not stop the speech containers - run: vaf profile api"
                else
                    "$PROJECT_ROOT/venv/bin/python3" -m vaf.main profile api \
                        || print_warning "Could not stop the speech containers - run: vaf profile api"
                fi
            fi
            # Which services start is VAF's answer, not a list kept here: the profile leaves
            # the speech containers out (vaf/core/service_stack.py needed_services).
            CORE_SERVICES=$("$PROJECT_ROOT/venv/bin/python3" -m vaf.main profile --services core 2>/dev/null | tr '\n' ' ')
            OPTIONAL_SERVICES=$("$PROJECT_ROOT/venv/bin/python3" -m vaf.main profile --services optional 2>/dev/null | tr '\n' ' ')
            # VAF keeps the Redis password and the browser's stream credential in
            # ~/.vaf/compose.env and hands it to compose with --env-file
            # (vaf/core/service_stack.py compose_env_file); compose does not read it on its
            # own, and an upgrade without it recreated Redis with no password. A first
            # install has no file yet: VAF writes it at its first start and recreates the
            # two containers then.
            # The plain "${COMPOSE_ENV_ARGS[@]}" below is safe empty on macOS Bash 3.2 too: its
            # unbound-variable error needs nounset, and this script runs with set -e only.
            COMPOSE_ENV_ARGS=()
            if [[ -f "$HOME/.vaf/compose.env" ]]; then
                COMPOSE_ENV_ARGS=(--env-file "$HOME/.vaf/compose.env")
            fi
            if [[ -z "${CORE_SERVICES// /}" ]]; then
                print_warning "VAF could not name its services here; it starts them at its first launch."
            else
            print_info "Starting core services ($CORE_SERVICES)..."
            # Retry the core pull/up a few times: the first pull of the registry images over a
            # flaky connection often hits a transient "TLS handshake timeout" from Docker's CDN.
            # Pulls resume from cached layers, so a retry usually completes. Never abort on this.
            core_up=false
            for _attempt in 1 2 3; do
                # shellcheck disable=SC2086 - the service names are separate words on purpose
                if $DOCKER_SUDO "$DOCKER_BIN" compose "${COMPOSE_ENV_ARGS[@]}" -f "$COMPOSE_FILE" up -d $CORE_SERVICES; then
                    core_up=true; break
                fi
                print_warning "Core image pull/start failed (attempt $_attempt/3) - often a transient registry/TLS timeout; retrying in 10s..."
                sleep 10
            done
            if [ "$core_up" != "true" ]; then
                # shellcheck disable=SC2086
                $DOCKER_SUDO docker-compose "${COMPOSE_ENV_ARGS[@]}" -f "$COMPOSE_FILE" up -d $CORE_SERVICES \
                    || print_warning "Core stack not up yet (network/registry). VAF retries on launch; or run: vaf repair"
            fi
            if [[ -n "${OPTIONAL_SERVICES// /}" ]]; then
                print_info "Starting optional services ($OPTIONAL_SERVICES) - these build locally and may take a while..."
                # shellcheck disable=SC2086
                $DOCKER_SUDO "$DOCKER_BIN" compose "${COMPOSE_ENV_ARGS[@]}" -f "$COMPOSE_FILE" up -d $OPTIONAL_SERVICES 2>/dev/null \
                    || $DOCKER_SUDO docker-compose "${COMPOSE_ENV_ARGS[@]}" -f "$COMPOSE_FILE" up -d $OPTIONAL_SERVICES 2>/dev/null || true
            fi
            fi

            sleep 2
            if $DOCKER_SUDO "$DOCKER_BIN" ps | grep -q "vaf-memory-db"; then
                print_success "Docker stack is running"
                print_info "Database: postgresql://vaf:vaf_dev_secret@localhost:5432/vaf_memory"
            else
                print_warning "Containers may still be starting - check with: ${DOCKER_BIN:-docker} ps"
            fi
        fi
    elif [[ "$COMPOSE_CHANGED" == "true" && "$DOCKER_RUNNING" != "true" ]]; then
        print_warning "Docker stack has changes but Docker is offline."
        print_info "Start Docker, then run: vaf repair (it starts the services the profile needs)"
    fi
elif [[ "$DOCKER_INSTALLED" != "true" ]]; then
    print_info "Container engine not available - skipping stack setup (VAF will retry on launch)"
fi

# ============================================================================
# 10. CREATE SHORTCUTS/ALIASES
# ============================================================================
print_step "Creating Shortcuts..."

# Make run script executable
chmod +x run_vaf.sh 2>/dev/null
chmod +x start_vaf.sh 2>/dev/null

# Add shell alias
if [[ "$OS_TYPE" == "macos" ]]; then
    SHELL_CONFIG="$HOME/.zshrc"
else
    # The login shell decides, not which files exist: the uv installer above writes a
    # ~/.zshrc on a bash system too, and the alias then landed where bash never reads it.
    case "$(basename "${SHELL:-bash}")" in
        zsh) SHELL_CONFIG="$HOME/.zshrc" ;;
        *)   SHELL_CONFIG="$HOME/.bashrc" ;;
    esac
fi

RUN_SCRIPT="$PROJECT_ROOT/run_vaf.sh"

if grep -q "alias vaf=" "$SHELL_CONFIG" 2>/dev/null; then
    sed -i.bak "s|alias vaf=.*|alias vaf='$RUN_SCRIPT'|" "$SHELL_CONFIG"
    print_success "Shell alias updated in $SHELL_CONFIG"
else
    echo "" >> "$SHELL_CONFIG"
    echo "# VAF - Veyllo Agentic Framework" >> "$SHELL_CONFIG"
    echo "alias vaf='$RUN_SCRIPT'" >> "$SHELL_CONFIG"
    print_success "Shell alias added to $SHELL_CONFIG"
fi

# Also install a real `vaf` launcher in ~/.local/bin (already on PATH, see step 0). Unlike the
# shell alias, this works in EVERY shell and in non-interactive contexts, so `vaf update` is
# always available - the alias alone only exists in a freshly-sourced interactive shell.
mkdir -p "$HOME/.local/bin" 2>/dev/null || true
if [[ -d "$HOME/.local/bin" ]]; then
    printf '#!/usr/bin/env bash\nexec "%s" "$@"\n' "$RUN_SCRIPT" > "$HOME/.local/bin/vaf" 2>/dev/null \
        && chmod +x "$HOME/.local/bin/vaf" 2>/dev/null \
        && print_success "'vaf' command installed to ~/.local/bin (works in any terminal)"
fi

# Create application bundle (macOS)
if [[ "$OS_TYPE" == "macos" ]]; then
    print_info "Creating macOS application bundle..."
    python3 scripts/create_app_shortcut.py 2>/dev/null || print_warning "Could not create app bundle"
    # Microphone for WebUI voice input in the desktop window (WKWebView needs
    # NSMicrophoneUsageDescription in the host Python.app) - see the script for details.
    print_info "Enabling microphone for the desktop window..."
    bash scripts/macos_mic_plist.sh ./venv/bin/python || true
fi

# Create desktop entry (Linux)  works the same on Arch/Debian/Fedora (freedesktop std)
# Server installs skip it: the app runs headless as a systemd service, and a menu
# entry launching the windowed tray would fight the service for the same ports.
if [[ "$OS_TYPE" == "linux" ]] && [[ "$INSTALL_MODE" != "server" ]]; then
    DESKTOP_FILE="$HOME/.local/share/applications/vaf.desktop"
    mkdir -p "$(dirname "$DESKTOP_FILE")"

    # Prefer the PNG icon (renders reliably across GNOME/KDE/XFCE); fall back to the .ico
    # if the PNG is missing (e.g. an older checkout). Many Linux DEs don't render .ico well.
    ICON_PATH="$PROJECT_ROOT/vaf/media/vaf_icon.png"
    [[ -f "$ICON_PATH" ]] || ICON_PATH="$PROJECT_ROOT/vaf/media/vaf_icon_v6.ico"

    cat > "$DESKTOP_FILE" << EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=VAF
GenericName=Veyllo Agentic Framework
Comment=AI-powered local assistant
Exec=$PROJECT_ROOT/run_vaf.sh
Icon=$ICON_PATH
Terminal=false
Categories=Development;
Keywords=ai;assistant;llm;
StartupNotify=true
EOF

    chmod +x "$DESKTOP_FILE"

    # Refresh the application menu so the entry shows up immediately (no re-login).
    # update-desktop-database ships in desktop-file-utils on all of Arch/Debian/Fedora;
    # it's optional, so guard it and never fail the install if it's absent.
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$(dirname "$DESKTOP_FILE")" >/dev/null 2>&1 || true
    fi
    print_success "Linux desktop entry created (icon: $(basename "$ICON_PATH"), no terminal window)"
fi

# ============================================================================
# 11. SERVER SETUP (Linux only; mode was decided right after system detection)
# ============================================================================

# --- Server mode: provision via the CLI (config keys, TLS certs, firewall, DHCP check) ---
if [[ "$SETUP_LAN" == "true" ]]; then
    print_step "Provisioning Server Mode..."

    # Elevation up front: provisioning opens the OS firewall. In a desktop session
    # this can show a native password dialog (pkexec); headless it relies on the
    # sudo timestamp refreshed here (the CLI itself only ever calls sudo -n).
    print_info "Server provisioning may ask for your password (firewall rule)."
    sudo -v 2>/dev/null || print_warning "sudo unavailable - firewall/docker/sleep steps may be skipped"

    # Optional master passphrase for headless credential encryption. Headless
    # servers have no OS keyring; with a passphrase the encryption key is derived
    # from it and never written to disk (see docs/setup/SERVER_MODE.md).
    SERVICE_ENV="$HOME/.vaf/service.env"
    mkdir -p "$HOME/.vaf"
    _pp=""
    if [[ -n "${VAF_MASTER_PASSPHRASE:-}" ]]; then
        _pp="$VAF_MASTER_PASSPHRASE"
        print_info "Using master passphrase from the environment."
    elif [[ -f "$SERVICE_ENV" ]] && grep -q '^VAF_MASTER_PASSPHRASE=' "$SERVICE_ENV" 2>/dev/null; then
        print_success "Existing master passphrase kept ($SERVICE_ENV)"
    elif [[ -t 0 ]]; then
        echo ""
        print_info "A master passphrase encrypts stored credentials (mail, OAuth) on this server."
        print_info "If it is lost, those credentials are unrecoverable and must be re-linked."
        read -rs -p "  Master passphrase (Enter to skip): " _pp1 || _pp1=""
        echo ""
        if [[ -n "$_pp1" ]]; then
            read -rs -p "  Repeat passphrase: " _pp2 || _pp2=""
            echo ""
            if [[ "$_pp1" == "$_pp2" ]]; then
                _pp="$_pp1"
            else
                print_warning "Passphrases do not match - skipped (set it later, see docs/setup/SERVER_MODE.md)"
            fi
        else
            print_info "No passphrase set - the encryption key stays in ~/.vaf/secure_store.kek (owner-only file)."
        fi
        unset _pp1 _pp2
    fi
    if [[ -n "$_pp" ]]; then
        # systemd EnvironmentFile syntax; leading/trailing whitespace would be trimmed.
        if ( umask 077; printf 'VAF_MASTER_PASSPHRASE=%s\n' "$_pp" > "$SERVICE_ENV" ) \
            && chmod 600 "$SERVICE_ENV" 2>/dev/null; then
            print_success "Master passphrase stored for the service ($SERVICE_ENV, owner-only)"
        else
            print_warning "Could not write $SERVICE_ENV"
        fi
    fi
    unset _pp

    # Config keys, TLS certificates, firewall opening and the DHCP warning all
    # live in the CLI so every lane provisions identically: vaf server provision.
    "$PROJECT_ROOT/venv/bin/python3" -m vaf.main server provision \
        || print_warning "Provisioning reported a problem - see docs/setup/SERVER_MODE.md for manual steps"

    # Reboot safety: the memory stack needs the Docker daemon at boot. The engine
    # bootstrap earlier only enables it when the daemon was DOWN at install time,
    # so a box with dockerd already running would boot without it.
    if [[ "$SKIP_DOCKER" != "true" ]] && command -v systemctl >/dev/null 2>&1; then
        if sudo -n systemctl enable docker >/dev/null 2>&1; then
            print_success "Docker enabled at boot"
        else
            print_warning "Could not enable Docker at boot - run: sudo systemctl enable docker"
        fi
    fi

    # An always-on server must not suspend (a repurposed desktop/laptop would).
    if command -v systemctl >/dev/null 2>&1; then
        if sudo -n systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1; then
            print_success "Sleep/suspend disabled (server stays reachable)"
            print_info "Revert with: sudo systemctl unmask sleep.target suspend.target hibernate.target hybrid-sleep.target"
        else
            print_warning "Could not disable sleep/suspend - run: sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target"
        fi
    fi

    # TLS validation and OAuth sign-ins depend on a correct clock.
    if command -v timedatectl >/dev/null 2>&1; then
        _ntp_sync="$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)"
        if [[ "$_ntp_sync" != "yes" ]]; then
            print_warning "System clock is not NTP-synced - TLS and sign-ins depend on correct time."
            print_info "Enable with: sudo timedatectl set-ntp true"
        fi
    fi
fi

# --- Autostart: install systemd user service ---
if [[ "$SETUP_AUTOSTART" == "true" ]]; then
    if command -v systemctl &>/dev/null && systemctl --user daemon-reload &>/dev/null 2>&1; then
        print_info "Installing systemd user service..."

        SYSTEMD_USER_DIR="$HOME/.config/systemd/user"
        mkdir -p "$SYSTEMD_USER_DIR"

        # Write the unit file with current user's paths baked in
        cat > "$SYSTEMD_USER_DIR/vaf.service" << EOF
[Unit]
Description=VAF - Veyllo Agentic Framework
Documentation=https://github.com/Veyllo-Labs/VAF
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$PROJECT_ROOT
Environment=PYTHONPATH=$PROJECT_ROOT
Environment=VAF_NATIVE_WRAPPER=1
# The journal is this unit's canonical log; tells the tray not to tee its
# stdio into ~/.vaf/logs/vaf_run.log on top of it (vaf/core/stdio_tee.py).
Environment=VAF_LOG_TO_JOURNAL=1
# Optional headless secrets (e.g. VAF_MASTER_PASSPHRASE for the encrypted
# credential stores). %h is the user's home; the leading '-' makes a missing
# file harmless. install.sh creates it only when a passphrase was provided.
EnvironmentFile=-%h/.vaf/service.env
ExecStart=$PROJECT_ROOT/venv/bin/python3 -m vaf.main tray
ExecStop=/bin/kill -s TERM \$MAINPID
Restart=on-failure
RestartSec=10s
TimeoutStopSec=30

# Security hardening
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full

StandardOutput=journal
StandardError=journal
SyslogIdentifier=vaf

[Install]
WantedBy=default.target
EOF

        systemctl --user daemon-reload || print_warning "systemd user daemon-reload failed - run: systemctl --user daemon-reload"
        systemctl --user enable vaf || print_warning "Could not enable the vaf service - run: systemctl --user enable vaf"

        # Enable linger so the service starts at boot even with no active login session
        if sudo loginctl enable-linger "$USER" 2>/dev/null; then
            print_success "Boot autostart enabled (loginctl linger)"
        else
            print_warning "Could not enable linger (sudo required)"
            print_info "To enable boot start: sudo loginctl enable-linger $USER"
        fi

        # The docker group this run added is in /etc/group only: the systemd user manager,
        # running since this login, keeps the groups it started with, and so does every
        # service it starts. Measured on a fresh server: VAF could not reach Docker until the
        # next reboot (health down, the first scheduled backup failed). Restarting the manager
        # hands it the group; on a server that restarts only this user's services, and the
        # ones that were running are started again afterwards (a unit started by hand is not
        # brought back by the manager on its own).
        _uid="$(id -u)"
        _um_pid="$(systemctl show -p MainPID --value "user@${_uid}.service" 2>/dev/null || true)"
        _docker_gid="$(getent group docker 2>/dev/null | cut -d: -f3)"
        if [[ -n "$_docker_gid" && -n "$_um_pid" && "$_um_pid" != "0" ]] \
                && id -nG "$USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker \
                && ! grep '^Groups:' "/proc/${_um_pid}/status" 2>/dev/null | grep -qw "$_docker_gid"; then
            # A service other than VAF and the session bus that is running, still starting or
            # reloading may be in the middle of work that a restart cuts off (and starting it
            # again does not resume it): then the restart waits for the person's yes, or for
            # the next reboot. Timers, sockets, path watchers and finished one-shot services
            # (active, exited) only wait, so they are started again afterwards, as are services
            # the person agreed to restart (a unit started by hand does not come back by itself).
            # Measured: a fresh Ubuntu 24.04 server runs only dbus and vaf, while a desktop
            # holds systemd-tmpfiles-setup as active (exited), which must not hold the restart.
            _busy="$(systemctl --user list-units --type=service --state=running,activating,reloading --no-legend --plain 2>/dev/null \
                | awk '{print $1}' | grep -vxE 'vaf\.service|dbus\.service|dbus-broker\.service' | tr '\n' ' ' || true)"
            _waiting="$( { systemctl --user list-units --type=timer,socket,path --state=active --no-legend --plain 2>/dev/null; \
                systemctl --user list-units --type=service --state=exited --no-legend --plain 2>/dev/null; } \
                | awk '{print $1}' | tr '\n' ' ' || true)"
            _restart=true
            _inside=false
            # This run may itself live inside that manager: a terminal of a desktop session
            # does (measured: its shell sits in user@<uid>.service/app.slice), an SSH login
            # does not (session-N.scope). Restarting the manager would end the installer
            # before it starts anything again, so it then leaves the restart to the person.
            if grep -q "/user@${_uid}\.service/" "/proc/$$/cgroup" 2>/dev/null; then
                _restart=false
                _inside=true
            elif [[ -n "${_busy// /}" ]]; then
                _restart=false
                if [[ -t 0 ]]; then
                    # EOF (Ctrl-D) answers no: under set -e a failed read would end the install
                    # here, before the service is started.
                    read -r -p "  Restart your user services ($_busy) so VAF reaches Docker now? [y/N]: " _answer || _answer=""
                    [[ "$_answer" =~ ^[yYjJ] ]] && _restart=true
                fi
            fi
            if [[ "$_inside" == "true" ]]; then
                print_warning "VAF reaches Docker after the next reboot, or after: sudo systemctl restart user@${_uid}.service from an SSH login or a text console (this terminal runs inside your user services, and restarting them here would close it)"
            elif [[ "$_restart" != "true" ]]; then
                print_warning "VAF reaches Docker after the next reboot, or after: sudo systemctl restart user@${_uid}.service (it stops your running user services: $_busy)"
            elif sudo systemctl restart "user@${_uid}.service" 2>/dev/null; then
                print_success "User services restarted, so VAF gets the docker group now"
                for _unit in $_busy $_waiting; do
                    systemctl --user start "$_unit" 2>/dev/null \
                        || print_warning "Could not start $_unit again after the restart: systemctl --user start $_unit"
                done
            else
                print_warning "VAF reaches Docker after the next reboot (the docker group is new)"
            fi
        fi

        # Start the service immediately
        if systemctl --user start vaf 2>/dev/null; then
            print_success "VAF service started"
        else
            print_warning "Service will start on next boot/login"
        fi

        print_success "Service installed: $SYSTEMD_USER_DIR/vaf.service"
        print_info "Manage: systemctl --user {start|stop|restart|status} vaf"
        print_info "Logs:   journalctl --user -u vaf -f"

    else
        print_warning "systemd user session not available  skipping autostart"
        print_info "Manual start: ./vaf.sh start"
    fi
fi

# ============================================================================
# 12. VERIFICATION
# ============================================================================
print_step "Verifying Installation..."

# Activate venv for verification
source "$PROJECT_ROOT/venv/bin/activate"

verify_module() {
    if python3 -c "import $1" 2>/dev/null; then
        print_success "$2"
        return 0
    else
        print_warning "$2 - not available"
        return 1
    fi
}

verify_module "vaf" "VAF Module" || true
verify_module "fastapi" "FastAPI" || true
# pyttsx3 removed  caused 1-4GB RAM explosion on Windows via SAPI/comtypes.
# TTS is now handled by Docker (Piper). See docs/web-ui/SPEECH_FEATURES.md.
# verify_module "pyttsx3" "TTS Engine"
# The terminal microphone; a server does not install it.
if [[ "$INSTALL_MODE" != "server" ]]; then
    verify_module "speech_recognition" "Speech Recognition" || true
fi

# ============================================================================
# SUMMARY
# ============================================================================
echo ""
echo -e "${GREEN}=====================================================================${NC}"
echo -e "${GREEN}                 [OK] INSTALLATION COMPLETE!${NC}"
echo -e "${GREEN}=====================================================================${NC}"
echo ""

echo -e "  ${CYAN}Quick Start:${NC}"
echo -e "    - Restart your terminal (or run: source $SHELL_CONFIG)"
echo -e "    - Then just type: ${CYAN}vaf${NC}"
echo -e "    - Or run: ${CYAN}./run_vaf.sh${NC}"
echo ""

# install_lock.py leaves the desktop packages out when it finds no file of them for this system.
if [[ "$OS_TYPE" == "linux" ]] && [[ "$INSTALL_MODE" != "server" ]] && ! python3 -c "import PySide6" 2>/dev/null; then
    echo -e "  ${CYAN}Without a desktop window:${NC}"
    echo -e "    - The packages for the window, the tray icon and the terminal microphone are not"
    echo -e "      installed (the step \"Installing Python Dependencies\" above says why)."
    echo -e "    - VAF opens in the browser, about half a minute after its start."
    echo -e "    - Stop it with: ${CYAN}vaf stop${NC}"
    echo ""
fi

if [[ "$SETUP_AUTOSTART" == "true" ]]; then
    echo -e "  ${CYAN}Service (autostart enabled):${NC}"
    echo -e "    - Status:  systemctl --user status vaf"
    echo -e "    - Logs:    journalctl --user -u vaf -f"
    echo -e "    - Stop:    systemctl --user stop vaf"
    echo ""
fi

if [[ "$SETUP_LAN" == "true" ]]; then
    # The addresses come from VAF itself: the LAN and VPN addresses it admits, never the
    # default route's source address, which on a rented server is the public one.
    echo -e "  ${CYAN}Access (HTTPS, from this machine, your local network or a VPN only):${NC}"
    "$PROJECT_ROOT/venv/bin/python3" -m vaf.main server status \
        || echo -e "    - vaf server status lists the addresses once the service runs"
    echo -e "    - Never forward this port on your router or publish it to the internet."
    echo -e "    - Install the certificate authority on your devices once: vaf server ca (prints its fingerprint)."
    echo ""
fi

if [[ "$DOCKER_RUNNING" == "true" ]]; then
    echo -e "  ${CYAN}Memory System:${NC}"
    echo -e "    - Database: postgresql://localhost:5432/vaf_memory"
    echo -e "    - Stop: docker compose -f docker-compose.memory.yml down"
    echo ""
fi

echo -e "  ${CYAN}GPU Acceleration:${NC} $GPU_TYPE ($GPU_NAME)"
echo ""
echo -e "  ${NC}Documentation: https://github.com/Veyllo-Labs/VAF${NC}"
echo ""
