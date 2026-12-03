#!/bin/bash

# VAF Mac Setup Script (Robust)
# Installs system dependencies for Audio/TTS on macOS (Apple Silicon compatible)
# Handles potential ONNXRuntime failures gracefully.

echo "🍎 VAF Mac Setup (Robust)..."

# 1. System Dependencies
if ! command -v brew &> /dev/null; then
    echo "❌ Homebrew not found. Please install Homebrew first!"
    exit 1
fi

echo "📦 Installing system libraries..."
brew install portaudio git ffmpeg || echo "⚠️  Brew finished with warnings."

# 2. Python and Virtual Environment
# Supported range, the CI-tested one; tests/test_installer_python_gate.py keeps it equal to
# install.sh. A bare python3 is Homebrew's newest (3.14 and up), which the dependencies do
# not ship wheels for yet, so the newest supported versioned interpreter is preferred.
MIN_PYTHON_VERSION="3.10"
MAX_PYTHON_VERSION="3.13"

# Exit 0 when interpreter "$1" runs and its major.minor lies within the supported range.
# The interpreter compares its own version_info, so no version text is parsed here.
python_in_range() {
    "$1" -c "import sys; sys.exit(0 if (${MIN_PYTHON_VERSION/./,}) <= sys.version_info[:2] <= (${MAX_PYTHON_VERSION/./,}) else 1)" 2>/dev/null
}

# Exit 0 when interpreter "$1" has tarfile's data filter (3.10.12, 3.11.4, 3.12 and up). VAF
# unpacks llama.cpp and Piper from tar.gz archives only through it, and python.org's last
# macOS installer of 3.10 (3.10.11) and 3.11.0 to 3.11.3 lack it. The same function as in
# install.sh (tests/test_installer_python_gate.py keeps the two equal), which says why the
# current folder is kept off sys.path.
python_unpacks_safely() {
    local real keep="" part parts
    real=$("$1" -I -c 'import sys; print(sys.executable)' 2>/dev/null) || return 1
    case "$real" in /*) ;; *) return 1 ;; esac
    [ -x "$real" ] || return 1
    IFS=: read -r -a parts <<< "${PYTHONPATH:-}"
    for part in "${parts[@]}"; do
        case "$part" in /*) keep="${keep:+$keep:}$part" ;; esac
    done
    (
        cd / || exit 1
        if [ -n "$keep" ]; then export PYTHONPATH="$keep"; else unset PYTHONPATH; fi
        exec "$real" -c 'import sys, tarfile; sys.exit(0 if hasattr(tarfile, "data_filter") else 1)'
    ) 2>/dev/null
}

# The venv's interpreter as one line for the messages below, by the reason it is replaced.
venv_problem() {
    if [ "$VENV_STATE" = "too_old" ]; then
        echo "The existing venv uses $(venv/bin/python --version 2>&1), too old for the local AI engine (3.10.12, 3.11.4 or newer is needed)$1"
    else
        echo "The existing venv uses $(venv/bin/python --version 2>&1), outside $MIN_PYTHON_VERSION to $MAX_PYTHON_VERSION$1"
    fi
}

# An existing venv on a supported Python is used as it is, whatever PATH offers. One built
# with an unsupported Python (for example 3.14 from an earlier run) reproduces the failed
# wheel builds, and one whose Python is too old to unpack the local engine never gets it; it
# holds only the packages this script installs, so it is rebuilt. With the dependency
# install skipped a rebuilt venv would stay empty, so stop instead.
VENV_STATE="missing"
if [ -x "venv/bin/python" ]; then
    if ! python_in_range "venv/bin/python"; then
        VENV_STATE="unsupported"
    elif ! python_unpacks_safely "venv/bin/python"; then
        VENV_STATE="too_old"
    else
        VENV_STATE="supported"
    fi
fi
if [ "$VENV_STATE" != "supported" ] && [ "$VENV_STATE" != "missing" ] && [ "$VAF_SKIP_PIP_INSTALL" = "1" ]; then
    venv_problem "."
    echo "Remove the venv folder and run the installer again."
    exit 1
fi

# PATH is searched only when the venv must be created or replaced. The old venv is removed
# only once a supported interpreter for its replacement is found.
if [ "$VENV_STATE" != "supported" ]; then
    PY_MAJOR=${MAX_PYTHON_VERSION%%.*}
    PY_MINOR=${MAX_PYTHON_VERSION#*.}
    PY_CANDIDATES=""
    while [ "$PY_MINOR" -ge "${MIN_PYTHON_VERSION#*.}" ]; do
        PY_CANDIDATES="$PY_CANDIDATES python$PY_MAJOR.$PY_MINOR"
        PY_MINOR=$((PY_MINOR - 1))
    done
    PYTHON_CMD=""
    for cmd in $PY_CANDIDATES python3; do
        if command -v "$cmd" &> /dev/null && python_in_range "$cmd" && python_unpacks_safely "$cmd"; then
            PYTHON_CMD="$cmd"
            break
        fi
    done
    if [ -z "$PYTHON_CMD" ]; then
        echo "No supported Python found. VAF supports Python $MIN_PYTHON_VERSION to $MAX_PYTHON_VERSION (3.10.12, 3.11.4 or newer within those)."
        echo "Install Python $MAX_PYTHON_VERSION with:  brew install python@$MAX_PYTHON_VERSION"
        echo "Then run this script again."
        exit 1
    fi
    echo "Using $("$PYTHON_CMD" --version 2>&1) ($(command -v "$PYTHON_CMD"))"
    if [ "$VENV_STATE" != "missing" ]; then
        venv_problem " - recreating it..."
        rm -rf venv
    fi
    echo "Creating virtual environment..."
    "$PYTHON_CMD" -m venv venv
fi

source venv/bin/activate
echo "Python Version: $(python3 --version)"

# 3. Critical Dependencies First (Ensure Agent runs even if AI fails)
if [ "$VAF_SKIP_PIP_INSTALL" = "1" ]; then
    echo "ℹ️ Skipping dependency installation (managed by the outer installer)..."
else
    echo "⬇️ Installing Core Audio Components..."
    export LDFLAGS="-L$(brew --prefix portaudio)/lib"
    export CFLAGS="-I$(brew --prefix portaudio)/include"

    pip install --upgrade pip
    # Explicitly install core libs so they are guaranteed present
    # pyttsx3 removed — caused RAM explosion on Windows. TTS is via Docker (Piper).
    pip install SpeechRecognition pyaudio requests beautifulsoup4 rich typer prompt_toolkit

    # Install the project itself in editable mode (Creates 'vaf' command)
    pip install -e .

    # 4. Attempt Full Installation
    echo "⬇️ Installing remaining requirements..."
    # Try to install onnxruntime specifically for Mac if needed
    # (Sometimes just 'onnxruntime' fails on new Pythons/M1 without specific pip version)
    pip install "onnxruntime>=1.16.0" 2>/dev/null || echo "⚠️  Standard ONNX Runtime install failed. Skipping for now (Wake Word might not work)."

    # Install requirements but ignore errors to ensure setup finishes
    pip install -r requirements.txt || echo "⚠️  Some optional requirements failed to install (likely onnxruntime). Core functionality should still work."
fi

# 5. Verification
echo "🔍 Verifying Installation..."

# TTS: pyttsx3 removed — TTS is now via Docker (Piper). No local install check needed.
# See docs/web-ui/SPEECH_FEATURES.md and docker-compose.memory.yml (vaf-tts service).

# Audio Check
if python3 -c "import pyaudio" &> /dev/null; then
    echo "✅ Audio Engine (PyAudio) installed."
else
    echo "❌ Audio Engine failed to install."
fi

# 6. Global Shortcut (Alias)
echo "🔗 Creating 'vaf' shortcut..."
SHELL_CONFIG="$HOME/.zshrc"
# Get absolute path to run_vaf.sh
RUN_SCRIPT="$(pwd)/run_vaf.sh"

# Check if alias exists and replace it, or append if missing
if grep -q "alias vaf=" "$SHELL_CONFIG"; then
    # Use sed to replace the existing alias line
    # (Using a different separator | to avoid clash with slashes in path)
    sed -i '' "s|alias vaf=.*|alias vaf='$RUN_SCRIPT'|" "$SHELL_CONFIG"
    echo "✅ Shortcut updated in $SHELL_CONFIG"
else
    echo "" >> "$SHELL_CONFIG"
    echo "# VAF Shortcut" >> "$SHELL_CONFIG"
    echo "alias vaf='$RUN_SCRIPT'" >> "$SHELL_CONFIG"
    echo "✅ Shortcut added to $SHELL_CONFIG"
fi

# 7. Create Application Bundle
echo "📱 Creating Application Bundle..."
python3 scripts/create_app_shortcut.py

# 8. Microphone for WebUI voice input in the desktop window: WKWebView only exposes
# navigator.mediaDevices when the host Python.app declares NSMicrophoneUsageDescription.
# Idempotent; a brew upgrade of python@X.Y reverts it (re-run this setup then).
echo "Enabling microphone for the desktop window (WKWebView)..."
bash scripts/macos_mic_plist.sh ./venv/bin/python || true

echo "🎉 Setup Finished!"
echo "👉 Please RESTART your terminal (or run 'source ~/.zshrc')."
echo "👉 Then just type:  vaf"
