# Installation Guide

A detailed, beginner-friendly walkthrough of installing VAF. Each operating system has its own complete section below - just follow the one for your computer. If you only want the short version, see [Installation in the README](../../README.md#installation).

**Jump to your operating system:** [Linux](#linux) · [macOS](#macos) · [Windows](#windows)

---

## Before you start

**You need:**
- A 64-bit computer running Linux, macOS, or Windows 10/11 ([supported versions](#supported-systems-and-python-versions)).
- An internet connection - the installer downloads a few GB.
- Roughly 10 GB of free disk space.
- `git`, a small tool used to download the code (each section below installs it first). The coding agent's version history needs git 2.13 or newer, which every current system's package has. If you would rather not use git, see the [ZIP alternative](#alternative-install-without-git).
- A phone with an authenticator app (Google Authenticator, Authy, ...) for the final two-factor step on first launch.

**You do NOT need to install these yourself** - the installer sets them all up:
- Python and Node.js are provisioned for you (user-scoped, no admin needed) - don't pre-install them.
- A container engine (Docker) is handled too. If you already have Docker installed, the installer uses it; otherwise it sets up a free engine for you. You *can* install Docker yourself if you prefer (it will be reused), but you don't have to, and the free engines avoid Docker Desktop's paid-licensing requirement for business/organizational use.

Installing with pip instead of the installer (`pip install --pre "vaf[server]"`): no Node.js is needed, the package carries the web interface already built. It brings no database, and without one nobody can sign in: see [EMBEDDING.md](../EMBEDDING.md#install).

### Supported systems and Python versions

| System | Versions |
|---|---|
| Linux, x86_64 | C library glibc 2.28 or newer (RHEL, Rocky and Alma 8, Debian 10, Ubuntu 20.04). The desktop window needs glibc 2.34 (RHEL 9, Ubuntu 22.04, Debian 12) |
| Linux, ARM64 | glibc 2.28 or newer. The desktop window needs glibc 2.39 (Ubuntu 24.04, Debian 13) |
| macOS, Apple Silicon and Intel | macOS 12 or newer, on macOS 12 with Python 3.10 to 3.12 |
| Windows | Windows 10 and 11 with a Python for x64, also on a computer with an ARM processor |

Python 3.10 to 3.13. The oldest versions in the table are the oldest ones that all of VAF's Python
packages have files for. They say nothing about the rest of the installation, such as Docker and
Node.js, whose makers set their own limits.

The installer takes a Python of this machine in the range, or brings 3.12. On macOS 12 it passes
over 3.13. On Windows with an ARM processor it passes over a Python built for ARM and brings one
for x64; the whole installation has not been tested on such a computer yet.

`ldd --version` shows the glibc version. Where only the desktop window is missing, VAF opens in the
browser, about half a minute after its start; an older window that is already installed stays. A Linux with musl instead of glibc (Alpine) is not
supported.

**Two rules that apply on every operating system:**
1. **Run the installer as your normal user** - not as administrator, and not with `sudo`. VAF installs into your own user account; running it elevated puts files in the wrong place and breaks the `vaf` command and Docker access. (The installer asks for a password or approval only for the few sub-steps that genuinely need it - that's expected; just approve those.)
2. **Keep the window open until it says it's finished, and don't let the computer go to sleep.** The installer downloads a lot; closing the window aborts it.

**Roughly how long it takes** (mostly downloading): Linux 5-20 min, macOS 5-15 min, Windows 15-40 min.

---

## Linux

Works on Ubuntu / Debian / Mint / Pop!_OS, Fedora / RHEL / Rocky / Alma, Arch / Manjaro, and openSUSE. You need a normal user account that can use `sudo` (the main user on most personal installs already can). Immutable/transactional distributions (openSUSE MicroOS, Leap Micro) are not supported yet - the installer detects them and stops early with a clear message. Support is planned; until then, use a standard distribution or run VAF in a container/VM on the immutable host.

### 1. Install Git

Open a terminal and install git with your package manager:

```bash
sudo apt-get update && sudo apt-get install -y git   # Debian / Ubuntu / Mint / Pop!_OS
sudo dnf install -y git                               # Fedora / RHEL / Rocky / Alma
sudo pacman -S git                                    # Arch / Manjaro
sudo zypper install -y git                            # openSUSE
```

Check it worked:

```bash
git --version
```

You should see something like `git version 2.43.0`.

### 2. Pick a folder and download VAF

`git clone` creates a `VAF` folder inside the folder you are currently in, so move to a good location first. Use a folder inside your home directory that you own and that has **no spaces** in the path - for example `~/VAF` or `~/Projects/VAF`. Avoid system locations like `/opt` or `/usr`.

```bash
cd ~
git clone https://github.com/Veyllo-Labs/VAF.git
cd VAF
```

> The installer bakes this folder's path into the `vaf` command and the desktop launcher, so pick a stable location. If you move the folder later, run the installer again so the paths update.

### 3. Run the installer

```bash
chmod +x install.sh && ./install.sh
```

- **Do not use `sudo`.** The script calls `sudo` itself only for the parts that need it (system packages, installing/starting Docker, adding you to the `docker` group) and will prompt for your password - type it when asked.
- **Keep the terminal open** until you see the green `[OK] INSTALLATION COMPLETE!` banner. Expect about 5-20 minutes.

What it sets up for you: the distribution's Docker (with systemd + your user added to the `docker` group), Python (via `uv`, or an existing one that can unpack the local engine safely), Node.js, the build/audio/desktop system packages (a server install leaves the audio and desktop ones out), a Python virtual environment, the web UI, a `vaf` command in your shell, and an application-menu entry.

### 4. Choose Desktop or Server

Linux is the one platform where the installer asks, once:

```
[1] Desktop  - personal use, local only, system tray (default)
[2] Server   - always-on service, LAN accessible via HTTPS, starts at boot
```

Press **Enter** for **Desktop** (using VAF on this computer). Choose **Server** only for a home server / NAS / headless box that other devices should reach - see [SERVER_MODE.md](SERVER_MODE.md).

Server mode serves VAF to your local network and, through a VPN, to your devices elsewhere. It never serves the public internet: do not forward the port, and on a rented server keep it closed in the provider's firewall ([SERVER_MODE.md](SERVER_MODE.md#on-a-rented-server-vps)). The installer's closing summary lists the LAN and VPN addresses VAF admits (`vaf server status`), never a public one.

The choice can also be made non-interactively with `./install.sh --server` or `./install.sh --desktop` - required for scripted installs, where there is no prompt and the default is Desktop.

The installer then asks for the profile: **Full (local)**, the default, runs the models and the speech containers on this machine; **Lean (API)** runs none of them - for a small server without a GPU. Chat and speech-to-text then go to the API providers you set after the first login; text-to-speech goes to a provider, a TTS server you run elsewhere (`chatterbox`) or the macOS voice. `--profile local` or `--profile api` answers it without a prompt, on any platform (`-InferenceProfile` on Windows); see [INSTALL_PROFILES.md](INSTALL_PROFILES.md). A server install additionally opens the OS firewall for the LAN port where that does something (not on a switched-off `ufw`, Ubuntu's default, and not in VPN-only mode before a VPN is up; the installer says so), enables Docker at boot, disables sleep/suspend, and offers a master passphrase for headless credential encryption, and it leaves out what only a desktop session uses (the tray icon, the desktop window and the terminal microphone with their system packages); the details are in [SERVER_MODE.md](SERVER_MODE.md).

### 5. Start VAF

**Important, first time only:** the installer added you to the `docker` group, but that only takes effect after you **log out and back in once** (or run `newgrp docker`). Until then, Docker may need `sudo`.

Then start VAF - two ways:
- **Easiest:** launch **VAF** from your application menu.
- **From a terminal:** open a new terminal (so the `vaf` command is loaded), then run `vaf tray`.

(`vaf` is a shortcut the installer added to your shell; running `./run_vaf.sh` from inside the folder does the same thing.) VAF opens its own desktop window with the dashboard - if that window can't start, it falls back to your browser, and you can always open `http://localhost:8001` in any browser. Continue with [First-run setup](#first-run-setup-all-platforms).

### Common Linux problems

- **`git: command not found`** - install git (step 1), then retry the clone.
- **"permission denied ... Docker" right after install** - log out and back in once, or run `newgrp docker`, so the new `docker` group takes effect.
- **`./install.sh: Permission denied`** - make it executable first: `chmod +x install.sh && ./install.sh` (don't prefix with `sudo`).
- **`vaf: command not found`** - open a new terminal (the installer adds `vaf` to your shell's startup file, and a fresh terminal loads it). Or run `./run_vaf.sh` from inside the VAF folder.
- **Tray icon doesn't appear** - non-fatal (the window and web UI still work). Install the WebKitGTK typelib if you want it: `gir1.2-webkit2-4.1` on Ubuntu 24.04 (the `-4.0` variant on 22.04).
- **You ran `./install.sh` with `sudo` by mistake** - fix ownership with `sudo chown -R $USER:$USER ~/VAF ~/.vaf` and re-run `./install.sh` as your normal user.
- **"Python 3.11.2 cannot safely unpack the backend archive"** (or "the Piper archive") - VAF was installed with a Python too old to unpack the local AI engine safely (Debian 12 and Raspberry Pi OS ship 3.11.2). Stop VAF (`vaf stop`) and run `./install.sh` again: it rebuilds VAF's environment on Python 3.12.

---

## macOS

Works on Apple Silicon (M1/M2/M3 and newer) and Intel Macs. The macOS installer always sets up **Desktop** mode (it does not ask Desktop vs Server - the always-on Server profile is Linux-only).

### 1. Install Git

Open the **Terminal** app (press Cmd+Space, type `Terminal`, press Enter) and run:

```bash
git --version
```

If Git is not installed, macOS may offer to install the Xcode Command Line Tools (which include Git) - accept it and wait a few minutes. You can also run `brew install git` if you have Homebrew. No paid Apple Developer account is needed.

### 2. Pick a folder and download VAF

`git clone` creates a `VAF` folder inside the folder you are currently in. Terminal opens in your home folder by default, which is a good place (`~/VAF`). Avoid `/Applications`, iCloud-synced folders, and any path with spaces.

```bash
cd ~
git clone https://github.com/Veyllo-Labs/VAF.git
cd VAF
```

> The folder is self-contained, but if you move it after installing, run the installer again so the `vaf` command points to the new path.

### 3. Run the installer

```bash
chmod +x install.sh && ./install.sh
```

- **Do not use `sudo`.** The installer relies on Homebrew, which refuses to run as root, and it writes into your home folder - running it as root breaks the install. If macOS asks for your password during a Homebrew/Colima step, that's normal.
- If **Homebrew** is missing, the installer offers to install it - press **Y**. If it then can't find `brew`, open a **new** Terminal window and run `./install.sh` again (Homebrew needs a fresh shell on PATH).
- **Keep Terminal open** and the Mac awake until you see `INSTALLATION COMPLETE!`. Expect about 5-15 minutes.

What it sets up for you: Homebrew (if missing), Python (via `uv`, or an existing one that can unpack the local engine safely), Node.js, a free container engine (Colima, or your Docker Desktop if you already have it), system libraries (portaudio, ffmpeg), a Python virtual environment, the web UI, a `vaf` command, and a **VAF.app** in your personal `~/Applications` folder.

### 4. Start VAF

Start VAF - two ways:
- **Easiest:** open **VAF.app** (it's in your `~/Applications` folder - find it with Spotlight or Launchpad by typing "VAF").
- **From a terminal:** close and reopen Terminal (or run `source ~/.zshrc`) so the `vaf` command is available, then run `vaf tray`.

(`./run_vaf.sh` from inside the folder does the same thing.) The web UI is built on the **first** launch (on every Mac), so that first start takes a few extra minutes - this is normal. VAF then shows its dashboard (a desktop app window, or in your browser) at `http://localhost:8001` - continue with [First-run setup](#first-run-setup-all-platforms).

### Common macOS problems

- **`git: command not found`** (or a "command line developer tools" popup) - accept the install dialog, or run `xcode-select --install`, then retry the clone.
- **"Homebrew is required" and the installer exits** - press **Y** to install it; if `brew` still isn't found, open a new Terminal and re-run `./install.sh`.
- **You ran it with `sudo`** - don't; run `./install.sh` as your normal user (re-run without sudo to fix).
- **`vaf: command not found`** - run `source ~/.zshrc` or reopen Terminal; or run `./run_vaf.sh` from the folder.
- **"Container engine not ready" / Docker features unavailable** - Colima's VM may still be starting. Run `colima start` (or open Docker Desktop), then `vaf start` again. Check with `docker ps`.
- **"Python 3.10.11 cannot safely unpack the backend archive"** (or "the Piper archive") - VAF was installed with python.org's Python 3.10, too old to unpack the local AI engine safely. Stop VAF (`vaf stop`) and run `./install.sh` again: it rebuilds VAF's environment on Python 3.12.
- **Microphone / voice doesn't work in the desktop window** - a known limitation of the desktop window. Allow the app under System Settings -> Privacy & Security -> Microphone, or open `http://localhost:8001` in a normal browser.

---

## Windows

Works on Windows 10 and 11 (64-bit). The Windows installer always sets up **Desktop** mode (the always-on Server profile is Linux-only).

### 1. Install Git

Download Git for Windows from <https://git-scm.com/download/win> and run it - clicking **Next** through the wizard with the defaults is fine. (Or, if you have the Windows Package Manager, run `winget install Git.Git` in PowerShell.)

**Close and reopen** PowerShell afterwards, then check it worked:

```powershell
git --version
```

You should see something like `git version 2.x.x`. If you get "git is not recognized", reopen the terminal (or reboot) so it picks up git.

### 2. Pick a folder and download VAF

`git clone` creates a `VAF` folder inside the folder you are currently in. Use a **short, simple path with no spaces** - for example `C:\Users\<you>\VAF`. Avoid `C:\Program Files` (needs admin) and OneDrive- or Desktop-synced folders (syncing can lock files and corrupt the install).

```powershell
cd C:\Users\<you>
git clone https://github.com/Veyllo-Labs/VAF.git
cd VAF
```

> If you move the folder after installing, run the installer again so the launcher paths update.

### 3. Run the installer

The easiest way is to **double-click `install.bat`** in the VAF folder (in File Explorer). Or, in PowerShell from inside the folder:

```powershell
.\install.bat
```

- **Do not "Run as Administrator".** Run it as your normal user. If the Visual C++ runtime or Rancher Desktop still need installing, each shows a standard Windows UAC pop-up - just click **Yes**. (If your PC already has them, you won't see those prompts.) You never launch the whole installer elevated.
- If you try `.\install.ps1` directly and PowerShell says *"running scripts is disabled on this system"*, use `install.bat` instead (it handles that for you), or run `powershell -ExecutionPolicy Bypass -File .\install.ps1`.
- **Keep the window open** until it prints `INSTALLATION COMPLETE!`, and don't let the PC sleep. Expect about 15-40 minutes.

What it sets up for you: Python (via `uv`), a portable Node.js, the Visual C++ runtime, **Rancher Desktop** (a free container engine - an existing Docker is reused if you have one), the Python virtual environment, the web UI, and **VAF Agent** shortcuts on your Desktop and Start Menu.

### 4. Start VAF

Start VAF - two ways:
- **Easiest:** double-click the **VAF Agent** shortcut on your Desktop or in the Start Menu.
- **From a terminal:** open the VAF folder in PowerShell and run `.\run_vaf.bat tray`.

The terminal command is `vaf tray`, and the installer puts `vaf` on your PATH. On Windows only a terminal opened after the installation finds it; in the VAF folder `.\run_vaf.bat tray` does the same in any terminal (use `.\run_vaf.bat start` to run it in the background instead). It works regardless of PowerShell's script policy. The web UI was already built during install, so the first launch is fast. VAF shows its dashboard (a desktop app window, or in your browser) at `http://localhost:8001` - continue with [First-run setup](#first-run-setup-all-platforms). The tray icon may be hidden under the **^** (up-arrow) near the clock.

### Common Windows problems

- **"running scripts is disabled on this system"** - use `install.bat` (and `run_vaf.bat` to start), or run `powershell -ExecutionPolicy Bypass -File .\install.ps1`. You don't need to change your machine's policy permanently.
- **`git` is not recognized** - install Git for Windows (step 1), then close and reopen the terminal and retry the clone.
- **"Hardware virtualization is DISABLED" / WSL error 0x80370102** - the installer checks this first (no admin needed for the check): Intel VT-x / AMD-V must be enabled in the BIOS/UEFI. Reboot into the firmware setup (Settings > Recovery > Advanced startup > UEFI Firmware Settings, or F2/F10/DEL at boot), enable "Intel Virtualization Technology" or "SVM Mode" (often under Advanced / CPU Configuration), save, and run the installer again. On the full Hyper-V role: not required - VAF only needs the hypervisor platform (WSL2), which also works on Windows Home.
- **The container engine never starts / "WSL2 is not enabled"** - open an **admin** PowerShell (right-click -> Run as administrator), run `wsl --install`, **reboot**, then run the normal (non-admin) installer again. This is the only step that needs admin and a reboot.
- **A UAC "Run as Administrator?" pop-up appears mid-install** - expected when the Visual C++ runtime or Rancher Desktop need installing; just click **Yes**.
- **`vaf` is not recognized** - open a new terminal: the installer adds `vaf` to your PATH, and a terminal that was open before does not see it. The **VAF Agent** shortcut and `.\run_vaf.bat <command>` in the VAF folder (e.g. `.\run_vaf.bat tray`) always work.
- **Tray icon doesn't appear** - it's probably hidden; click the **^** up-arrow near the clock to reveal it.
- **Port 8001 already in use** - find the process with `netstat -ano | findstr :8001`, then `taskkill /F /PID <PID> /T`.

---

## First-run setup (all platforms)

The first time VAF launches, it shows a **setup wizard** (not a login screen) at `http://localhost:8001`. On a desktop install this appears in VAF's own app window; you can also open that address in any browser. The web UI is built on this first launch and, on the Full profile, the default model is downloaded with the first message, so the first start does some extra work.

The wizard walks you through:
1. **Language** - English or German (this only affects the UI).
2. **Admin account** - choose your username and password; this is the owner account. When the browser is not on the machine VAF runs on (a server opened over the LAN or a VPN), this step first asks for a setup code: run `vaf setup code` in a terminal on that machine (over SSH, as the user VAF runs as) and enter the code it shows. See [FIRST_RUN.md](FIRST_RUN.md#1-create-admin-account).
3. **Soul** - a short questionnaire that defines the agent's personality. Every field is editable.
4. **Veyllo API key** (optional) - paste one to use the hosted Veyllo models, or skip it: on the Full profile the local model is used, on the Lean profile you choose a provider under Settings -> AI & Model after the login. You can add providers there later on either.
5. **Two-factor authentication (required, and the last step)** - scan the QR code with your authenticator app and enter the 6-digit code. The earlier steps are saved only once 2FA succeeds. Save the ten backup codes it shows then: each one signs you in once without the phone.

After 2FA you land in the web UI, logged in, with your agent live. For a screen-by-screen walkthrough see [FIRST_RUN.md](FIRST_RUN.md).

> In **Server** mode (Linux) there is no window opened for you: open the LAN HTTPS URL shown by the installer or by `vaf status`. The certificate comes from VAF's own authority: install it on the device once (`vaf server ca` prints its fingerprint to compare) instead of accepting the warning ([NETWORK_FEATURES.md](NETWORK_FEATURES.md#eliminating-browser-warnings)).

### Optional: numbers in edited spreadsheets (LibreOffice)

When the agent edits an Excel workbook, VAF recalculates its formulas so totals show in the
viewer and in the downloaded file. It uses LibreOffice for that, found in one of two places:

- **The Docker services** (the Full profile and any install with Docker): the document
  service's image already carries LibreOffice, and VAF runs it in a throwaway container
  with no network. Nothing to install.
- **LibreOffice installed on the computer**, when Docker is not there: a default install is
  found on Linux (`soffice` on PATH, from your package manager), on macOS
  (`/Applications/LibreOffice.app`) and on Windows (`C:\Program Files\LibreOffice`).
  There is no setting for another folder; put its `soffice` on PATH instead. This lane runs
  LibreOffice as a local process with the account VAF runs as, not in a sandbox.

With neither, edited workbooks still save; their formulas stay empty until the file is
opened in Excel or LibreOffice, and the agent tells you why. The admin setting
`workbook_recalc` chooses the lane or switches it off
([CONFIG_SCHEMA.md](CONFIG_SCHEMA.md)). The Windows and macOS lanes are not yet measured on
those systems.

---

## Everyday commands

Once installed, these are the commands you'll use day to day:

```
vaf start      # start in the background
vaf stop       # stop
vaf status     # show what is running
vaf top        # live view in the terminal: state, load, services, log
vaf tray       # desktop tray + dashboard window
vaf run        # chat in the terminal: with the running VAF, or with an agent of its
               # own in the terminal when none runs or it cannot be reached
vaf update     # update to the latest release
vaf repair     # check the Docker services and fix a broken one
```

Started from a terminal, `vaf start` and `vaf tray` show that live view right
away instead of a stream of log lines. Leaving it with Ctrl+C stops VAF only
when you started it with `vaf tray`; otherwise VAF keeps running and `vaf stop`
ends it. Add `--no-watch` (start) or `--no-top` (tray) if you prefer the plain
output.

`vaf repair --check` reports the service status and changes nothing. The same
command exists inside the terminal app as `/repair`, and in the Web UI under
**Settings -> Advanced -> Update and Repair**.

On Linux and macOS, `vaf` is added to your shell - open a new terminal if it isn't found yet. On Windows it is on your PATH as well, also from a new terminal on; the **VAF Agent** shortcut and `.\run_vaf.bat <command>` in the VAF folder (for example `.\run_vaf.bat status`) work without that. In Server mode these same commands wrap the background service.

> **Running the installer again?** Stop VAF first (`vaf stop`, on Windows `.\run_vaf.bat stop`)
> and start it afterwards. The installer removes the web interface that was built before; on Linux
> and macOS VAF builds it anew at its next start, which needs a minute and the network when
> packages are missing.

> **What exactly is installed?** The Python packages and the web interface's packages in exactly
> the versions this VAF version was tested with, and every download is compared with a checksum
> that comes with VAF. A package in another version is moved to that one, packages you added
> yourself stay. `vaf update` downloads and checks the packages of the new version while VAF keeps
> running; if one cannot be loaded or does not match, VAF is not stopped and nothing is changed.
> On a Linux desktop the packages for the tray icon come after them, from a list of their own: they
> are built on your computer from checked sources, and when that fails the installer goes on without
> the tray icon. The step can be run alone, too:
> `venv/bin/python -I scripts/install_lock.py` (Windows:
> `.\venv\Scripts\python.exe -I scripts\install_lock.py`, server: add `--set headless`),
> and with `--set tray` for the tray icon.
>
> - **"A package did not match the checksum recorded for this VAF version"** - the file that
>   arrived is not the one VAF was tested with, so it was not installed. Often a proxy, a
>   package mirror or a virus scanner changed the download. Run the installer or the update again later or on
>   another network. If it stays, please
>   [report it](https://github.com/Veyllo-Labs/VAF/issues).
> - **"... was not found in the version VAF needs"** - no file of this package was offered for
>   your system and Python version. Compare them with the
>   [supported ones](#supported-systems-and-python-versions). If yours is there, a package mirror
>   or a proxy may not have the file (yet): try again later, or without it. If it stays, please
>   [report it](https://github.com/Veyllo-Labs/VAF/issues).
> - **"The packages for the desktop window ... are left out"** - on a Linux that is too old for
>   the window, VAF opens in the browser. On a newer one, a package mirror is the likely reason.
> - **"The desktop window, the tray icon and the terminal microphone keep the versions that are
>   installed"** - the same, on a computer where an earlier version of VAF brought an older window. It
>   still opens.
> - **"The packages for the tray icon could not be installed"** - often the headers of
>   gobject-introspection or cairo are missing; the lines before it name what was not found. See the
>   package list in [LINUX_SETUP.md](LINUX_SETUP.md).
> - **"pip reported no error, but the locked version of ... is not in this Python"** - a setting
>   of pip sends the packages elsewhere. `venv/bin/python -m pip config list` (Windows:
>   `.\venv\Scripts\python.exe -m pip config list`) shows the settings.
> - **Start over:** packages that are already installed in the right version are kept and not
>   checked again. To download and check everything, stop VAF, delete the `venv` folder and run
>   the installer. Settings, chats and memory are kept elsewhere.

> **Stuck on an old version (0.1.0a7 - 0.1.0a13)?** Those updaters could
> deadlock on a lockfile their own npm step had rewritten: `vaf update`
> aborts with "local changes to tracked files: web/package-lock.json".
> Run this once in the VAF folder, then update normally:
>
> ```bash
> git checkout -- web/package-lock.json
> vaf update
> ```
>
> From 0.1.0a14 on the updater restores such files itself.

> **The update says that the new version needs another Python?** VAF was not stopped and nothing
> was changed. Type the commands from the message one after the other in a terminal, in the VAF
> folder. They run the new version's installer, which replaces the Python environment (`venv`);
> your settings, chats and memory stay. The last command starts VAF again.
>
> **0.1.0a38 or older on Python 3.14** does not check this: the update fails with
> "pip install -e . failed" and goes back to the old version. Run the installer you have once,
> it replaces the Python environment, then update:
>
> ```bash
> vaf stop           # Windows: .\run_vaf.bat stop
> ./install.sh       # Windows: .\install.bat, server: ./install.sh --server
> vaf update         # Windows: .\run_vaf.bat update
> ```

---

## Alternative: install without git

If you cannot or do not want to install git:

1. Open the VAF repository on GitHub and click **Code -> Download ZIP**.
2. Extract it into a good folder (see the "Pick a folder" step in your OS section for where to put it and what to avoid).
3. Continue from the **Run the installer** step for your operating system.

`git clone` is still the recommended method, because `vaf update` (one-command upgrades) works best from a git checkout.
