# Local Network & Secure Access Portal

This document provides a detailed overview of the **Local Network** tab in the settings and the associated **Login Portal**. The core network functionality - LAN hosting via the integrated HTTPS proxy, automatic firewall opening, user management, and the live Network Map - is implemented and live. A few presentational elements (the Server Info cards, parts of the Login Portal) are still illustrative placeholders and are called out as such below.

---

## 1. Local Network Tab (Settings)

The **Local Network** tab is the central command center for managing local network access to the VAF instance. It allows the main user (Admin) to configure who can access the agent from other devices in the same network.

### 1.1 UI Structure & Features

#### **A. Global Toggle**
*   **Element:** "Enable Local Network Hosting" Switch.
*   **Behavior:** Starts/Stops the integrated HTTPS proxy that fronts VAF for the LAN. VAF's own web server, which serves the web interface too, stays bound to `127.0.0.1` (localhost only); LAN devices reach VAF exclusively via the proxy at `https://<LAN-IP>:8443`. The proxy binds the configured `local_network_https_port` (default 443) and automatically falls back to `8443` on any platform (Linux/macOS/Windows) when 443 is privileged/unbindable by a non-root user; the effective bound port is what the UI displays. On Linux the firewall port is opened automatically: VAF prefers `firewalld` and adds rich rules scoped to the admitted networks (the LAN subnet, admitted VPN networks, the admin's own) for the effective proxy port (e.g. `8443`), elevating via a `pkexec` polkit password prompt in a desktop session (or `sudo -n` headless); `iptables`/`ufw` are the fallback when firewalld is not running. A process that cannot gain root at all, like the server's systemd service, does not try; the installer and `vaf server provision` open the port there. Disabling hosting truly stops the proxy and the internal plain channel so LAN access closes (the permanent firewall rule remains, harmless, as nothing then listens on the port).
*   **Access URL for other devices:** The tab shows the full copyable LAN URL - including `https://` and the effective proxy port (e.g. `https://192.168.1.50:8443`) - that other devices open. The backend port (8001) is shown for reference but binds `127.0.0.1` and is unreachable from the LAN. The values come from `GET /api/network/access-url`.
*   **CLI alternative:** The same behavior can be triggered from the terminal: `vaf server on` (enable hosting + SSL), `vaf server off` (disable), `vaf server status` (show status and the access URL per LAN and VPN interface). The Tray observes config changes and restarts the backend automatically.

#### **A2. Remote access (VPN)**
*   **Element:** "Remote access (VPN)" section below the network settings (`web/components/settings/RemoteAccessSection.tsx`), admin-only like the whole tab, dimmed while hosting is off.
*   **Scope:** under the intro, always, the line that VAF is for the local network and the VPN only, never to be forwarded or published through a tunnel service. While hosting is on and the machine has a public IPv4 address (`public_addresses` in `GET /api/network/remote-access`), an amber banner (`role="alert"`, the lockout box's colours) names the address and says to keep the port closed in the hosting provider's firewall and connect over a VPN.
*   **Detected connections:** One row per LAN and VPN interface VAF found (`GET /api/network/remote-access`): name, a LAN/VPN badge, and the copyable access URL when its devices are admitted, else the address marked "not admitted". A VPN address that came up after the start is flagged as entering the certificate at the next start; a VPN interface with a single address (`/32`) is flagged as naming no network, with the hint to list its network by hand. When Tailscale or NetBird runs but is not admitted, a line says so.
*   **Who gets in:** "Local networks (home, office)" as a fixed row (crossed out under "VPN only"), a switch for Tailscale / NetBird (`100.64.0.0/10`), a "VPN only" switch with the warning that nobody else gets in while no VPN is up, and a list of the admin's own networks with remove buttons and an add field. Every change is saved at once through `PUT /api/network/remote-access`, together with the state the section last loaded. The note after a save says the access check applies at once, and then follows `firewall_after_save` in the answer: `automatic` (the firewall step is on and the running VAF may gain root, so it tries to apply the change; with firewalld a password dialog asks, ufw and iptables need passwordless sudo) says VAF tries to adjust the firewall without a restart; `provision` (a server, whose service cannot gain root) says the running VAF does not change the firewall and names `sudo -v && vaf server provision`; `manual` (the firewall step is switched off, or the process cannot gain root on an install that is not a server) says VAF does not change the firewall here and to bring its rules in line with the admitted networks by hand (open new ones, close removed ones, since an allow for a removed network stays). The provision command is never named off a server: it also switches server mode on and replaces the database passwords. A refused entry shows its reason in the person's language, and when the settings were changed elsewhere in the meantime (another admin, the CLI) the section shows the current state and asks for the change again instead of overwriting it.
*   **Lockout protection:** A change that would shut out the address the page is open from (switching to "VPN only" from the home network, removing the network one is connected through) comes back as `409`; the section shows "This locks you out" with the address and saves only on "Save anyway".
*   **What VAF does not do:** it runs no VPN server. The design, the detection rules and the named boundaries are in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#remote-access-over-a-vpn); the CLI half is `vaf server networks` / `vaf server vpn-only`.

#### **A3. Certificate**
*   **Element:** "Certificate" section below "Remote access (VPN)" (`web/components/settings/CertificateSection.tsx`), admin-only like the whole tab, dimmed while hosting is off, self-loading from `GET /api/network/certificate` and hidden on 401/403 like the section above it. The terminal half is `vaf server cert` and `vaf server ca`; the design is in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#your-own-certificate).
*   **In use:** whether the served certificate is VAF's own or the person's own, its issuer, the names it carries (wrapping chips), the date it is valid until with the days left (amber under 30 days, red once expired, which is still served), and its SHA-256 fingerprint in colon form with a copy button. Fingerprints wrap only after a colon. Below it, in amber, the admitted addresses and the host name it does not name, with the next step: open VAF by an address or name it carries. When a configured own certificate cannot be used, a red banner (`role="alert"`) gives the reason in the person's language and says that VAF serves its own until the file is fixed.
*   **VAF's certificate authority:** its fingerprint with copy, the line to compare it with what the device shows or with `vaf server ca` on the machine and never with a page loaded over the connection being checked, whether it is restricted to private addresses and names (green) or not (amber), and "Download" (`vaf-authority.pem` from `/api/a2a/ca.pem`, offered only while VAF's own certificate is served, because that route serves the authority of the served chain). An unrestricted authority offers "Restrict to private addresses", which opens an amber `alertdialog`: every device installs the new authority, rooms on other machines trust its new fingerprint, the old one can be removed from the devices, and the machine's names the new authority leaves out of VAF's certificate (`left_out_on_renewal`), with the address and `<host>.local` to use instead.
*   **Use your own certificate:** three file pickers (the certificate, which may carry the chain and the key; the private key; the intermediate certificates, with a line on what those files are), read in the browser with a 64 KiB cap each, under the hint to upload a private key only from this machine or over a connection already verified (else `vaf server cert set` on the machine). "Check" (`POST /api/network/certificate/check`) shows the report: errors in red, warnings in amber, and the subject, issuer, names, end date and the authority's fingerprint. "Use this certificate" is offered only for a report without errors, under the line that devices which do not trust the issuer warn from their next connection, this page included, and that a browser which opened VAF by its name before does not let anyone click past that warning (it has seen VAF's HSTS header), so the issuer goes on it first. The reset and the "Restrict" dialog say the same about VAF's authority. Commands in these lines (`vaf server ca`, `vaf server cert set`, `vaf a2a trust`, the `openssl` conversion) are set as code and wrap only between their words. Every code is worded in the person's language; a code the catalogue does not know shows the server's English text.
*   **Back to VAF's own certificate:** offered while an own certificate is configured, served or not, with the same warning before it; its confirm button says what it does ("Use VAF's certificate").
*   **Second factor:** for a signed-in admin (`step_up_required`), applying, going back and renewing the authority ask for the 6-digit code from the authenticator app first; a request without a token comes from this machine and needs none. A wrong code, too many codes and an account without 2FA each get their own sentence.
*   **After a change:** the note says whether the running VAF serves it now (no restart), once encryption is on, or that VAF still serves the previous certificate and needs a restart, and the section reloads its state.

#### **B. Network Topology Visualization**
*   **Element:** "Open Network Map" Button & Full-Screen Modal.
*   **Visualization:** Interactive node graph (`ReactFlow`) with the VAF Host at the centre and one node per remote device that currently has a live connection. The map polls `GET /api/network/connections` (every 4s while the full-screen map modal is open, 15s while the tab is open), de-duplicates by IP (keeping the most recently active connection), and filters out localhost/the host itself, so a device only appears while it is actually connected, and there is no separate offline state on map nodes.
*   **Device type:** Derived from each connection's User-Agent - `mobile` maps to a Smartphone icon (pink), `tablet` to a Laptop icon (purple), and everything else/desktop/unknown to a Monitor icon (green). Edges from the host to each device are animated blue lines.
*   **Identity:** Each device node shows the logged-in user's name (their alias, or an em dash if none) above the device's real internal IP in monospace; the central VAF Host node shows `host:port` (or `localhost` when no LAN host is known). The real client IP reaches the backend because the HTTPS proxy forwards it via the `X-Forwarded-For` header.
*   **Active devices count:** The count on the "Open Network Map" card reports connected remote devices only - it excludes the central host node and floors at 0.
*   **Future Logic:** Per-node bandwidth visualization remains future work.

#### **C. User Management (CRUD)**
*   **Element:** Searchable data table (columns centered).
*   **Columns:** Username, Role, Last active, Status, Actions.
*   The Status column reads **Online / Offline**, not Active/Inactive: it is presence, and the old wording was one dialog away from the account-enabled flag that uses the same two words. A row whose ACCOUNT is deactivated additionally carries a red "Deactivated" badge, so the two states are visible side by side and never substitute for each other.
*   **Status / Last active are REAL (not the account flag):** a user shows `Active` (green dot) when they currently have a live WebSocket connection; `Last active` shows `now` while online, otherwise the last login time (or a dash if the user never signed in). Source: `GET /api/users` returns an `online` field computed from the connection manager's live user scopes (with an admin-scope fallback so the local admin is detected reliably). This is distinct from the `is_active` account-enabled flag.
*   **Presence and account state travel as SEPARATE row fields** (`status` = presence for this column, `accountActive` = the `is_active` flag for the edit modal). They were one field once, and that was a live defect: the edit modal was filled from the table row and wrote `is_active = (status === 'active')` back on save, so editing any currently-offline user and saving silently deactivated their account. One shared `loadUsers()` maps the API shape for all four fetch sites (initial, create, update, delete) - three of them used to store the raw response, which dropped the mapped fields after every mutation.
*   **Lockout guards on `PUT /api/users/{id}`:** you cannot deactivate your own account and cannot remove your own admin role (another admin can do both to you), and nobody can deactivate, demote or DELETE the last ACTIVE admin. Three doors, one function (`refuse_dangerous_user_change`) and one shared counter, because the delete route used to hold its own rule: it counted admin ROWS, so with a deactivated admin row present the last ACTIVE admin could be deleted - leaving an instance where no admin can sign in, which flips it back to "needs setup" and re-opens the unauthenticated bootstrap endpoint to the LAN. Deleting a deactivated admin while an active one remains is still allowed; it was never a repair path. Self is matched by user id and by scope, because the tokenless localhost admin carries no id at all. The id comes from `request.state.user["user_id"]` - the middleware maps the JWT `sub` claim onto that name, and a guard reading `sub` gets None on every request (it did, until a review measured it; a wiring test now drives the helper with the middleware's real dict shape). The UI mirrors the guards: on your own account the deactivate toggle is not offered and the role selector is locked, with a hint saying why. Pinned in `tests/test_user_update_guards.py`.
*   **Actions:**
    *   **Create User:** Modal to add a local account (see Access presets below).
    *   **Edit User:** Update email, role, or reset credentials. A reset of the password or 2FA opens a dialog (`web/components/settings/ResetAccountDialog.tsx`), which also asks about paired Veyllo Apps when the account has any.
    *   **Delete User** (the bin in the row, or in the editor; not on your own account): opens `web/components/settings/DeleteUserDialog.tsx`, which asks what happens to the data every time. **Keep the data** is chosen beforehand; **Delete the data for good** says what goes, what stays (rooms somebody else is in, a guest from another computer included, the security log, backups) and that it cannot be undone, and its button is red. For the account of the owner of this computer only keeping is possible (`data_can_be_deleted: false` in `GET /api/users`). The access ends with either choice. Afterwards the dialog says what could not be removed yet. When no answer comes, it says that the deletion may still be running instead of calling it failed.
*   **Kept data of deleted accounts** (`KeptAccountsSection.tsx`, `GET /api/users/ended`): below the table, only when there is any. Each entry shows name and time, **Delete for good** after a second question, and for an unfinished one what is left and **Try again**. A connection whose keyring does not answer can be removed there, and in the dialog that appears when it keeps a new user name from being used. The list works while Local Network is off too: it stands outside of the greyed part, and a line above that part says what is needed to change the rest.
*   On a phone the table scrolls sideways and the row's buttons are always visible.
*   **Detail view:** Clicking a user reveals their profile (authorized tools, workflows, Memory DB usage).

##### Create User - Access presets

Instead of ticking ~95 individual tool checkboxes (overwhelming for a non-expert), the Add-User modal offers a single **Access** level. Presets are computed from the LIVE tool/workflow lists, so the admin's own **custom** tools/workflows are covered automatically - the rules match on the tool name, not a fixed list.

The tool list is the live registry (the `tools_list` the WebSocket pushes) plus the coding agent's own tools from `GET /api/users/tool-universe`, fetched once when an admin first opens this tab. The coder's `bash`, `run_tests`, `project_history` and `project_rollback` are not in the main registry, so without that half the admin could never grant or withhold them. The two lists overlap (the four git tools, `update_codex` and `add_memory` are in both), so they are merged by name and every tool appears once; a registry entry keeps its own description and flags (`mergePickerTools`). The merge and the preset rules below live in `web/lib/accessPresets.ts`, and the user manager reads them from there for both Add User and Edit User.

Until that request has answered, the list lacks the coder's tools, so a preset (Standard, Full, Read-only) cannot be saved yet: Create and Save are disabled and the section says the tools are loading. A failed request (the route answers `503` when it cannot read the coder's declaration, never an empty list) shows an amber notice with a retry button and keeps preset saves disabled; a Custom selection saves what is ticked. The request's state is `useToolUniverse`, the rule `presetSaveBlocked`.

| Preset | Tools granted | Workflows granted |
| --- | --- | --- |
| **Standard** (default) | all tools EXCEPT destructively-named ones (name contains `delete` / `remove` / `drop` / `clear` / `reset` / `uninstall` / `kill` / `destroy` / `wipe` / `purge` / `revoke`) and the tools granted only by name (`account_opt_in`: `host_bash`, `python_exec`, `ssh`, `ftp`). `project_rollback` is included: its name matches none of these words, and a rollback keeps the history (uncommitted work is committed as a backup first, then the project is reverted as new commits) | all workflows |
| **Full** | every tool, including custom ones | every workflow |
| **Read-only** | only viewing/reading tools (`list` / `read` / `get` / `search` / `view` / `show` / `fetch` / `find` / `query` / `describe` / `status` / `info` / `count`), excluding any destructively-named tool and the tools granted only by name | none (stored as `["!none"]`) |
| **Custom** | reveals the granular tool + workflow checkbox grids for manual selection; nothing ticked means no tools | manual; nothing ticked means no workflows |

The selected preset writes the resolved tool names and workflow ids into the user's `permissions` (`{"tools": [...], "workflows": [...]}`). **Full** therefore stores the complete current set of all tools and all workflows that exist; the default of **Standard** replaces the previous behaviour where a new user was created with zero tools selected.

**Nothing is not the same as no limit.** An empty stored list means that no limit is set, because that is what an account made through the API without a selection has. A selection with nothing ticked is stored as the reserved entry `"!none"` (`asStored`, `NOTHING_ALLOWED` in `web/lib/accessPresets.ts` and `vaf/auth/permissions.py`), and such an account may chat but its agent uses no tool. Under each grid the editor says which of the two holds; for an account with the Administrator role it says instead that administrators are not limited, because neither list applies to them. Opening an account and saving another field changes neither list. Accounts are not converted: one that was saved with nothing ticked, or as Read-only, before the entry existed holds `[]` and is shown as "no limit is set" until its selection is saved again. A program that uses `/api/users` writes `["!none"]` in `tools` or `workflows` to allow nothing and `[]` to set no limit; the entry comes back in the answers as it was stored, and names next to it win over it.

Standard and Full therefore include the coding agent's shell and test runner. The coder's `bash` never runs on this computer directly, so it is not an `account_opt_in` tool; `host_bash`, which does, is. Without a sandbox environment it runs in the project folder under bubblewrap or in a container, both without network. When the project has a sandbox environment, it runs inside that environment instead, with that environment's network (up to `open`, the default cap) and, for the coder, the root lane (see [SANDBOXING.md](../security/SANDBOXING.md)); Standard already granted the main agent's `sandbox_exec` and `sandbox_manage`, which reach the same environments. After an account is created the form returns to the Standard preset resolved again on the next render, from whatever list is current then, never to an empty list: an empty list is stored as no restriction, and the preset staying on Standard would not recompute it for the next account (`useAccessPreset`, whose `reapply` resolves inside the hook, so a list that arrived while the create request was pending is not lost). A list saved before the coder's tools were offered is not changed: such an account keeps its coding agent without a shell until the admin opens it and either picks the preset again, which replaces the account's whole current selection, or ticks the four tools under Custom. Pinned in `tests/test_user_access_picker_web.py`.

> Note: the per-user TOOL list is ENFORCED at runtime: the dispatch funnel resolves it per turn through the registered account-allowlist resolver (`vaf/auth/permissions.py`, registered at `vaf/main.py` import; short TTL, invalidated on admin update) and refuses blocked tools after the hard policy block and before the embedder's authorizer. Inside the coding agent the allowlist crosses the process boundary as `VAF_ALLOWED_TOOLS`; blocked tools are removed from the model's schema, with a dispatch refusal as backstop. Coder-internal names (`bash`, git tools) are offered to the picker via `GET /api/users/tool-universe`. Pinned semantics: `"!none"` alone = nothing; absent or EMPTY list = unrestricted, except for a tool granted only by name (`account_opt_in`: `host_bash` and `python_exec`, which are this computer, and `ssh`, `ftp`), which needs a list that names it; admins are never restricted; while the DB cannot be asked, the account's tools and workflows are refused, never opened. The per-user WORKFLOW list is enforced too: non-spawn workflow steps run through the same funnel (so the TOOL list holds inside workflows), and saved templates additionally pass a START gate in the workflow engine that checks the workflow ids in this list - once, at the point every entry lane converges, resume included.

#### **D. Server Info**
*   **Display:** Status cards for "Container Name", "Port", "Uptime".
*   **Live LAN status:** While hosting is enabled the tab polls `GET /api/network/status` (every 3s) and shows the real proxy state as a status dot - amber pulsing while the proxy comes up, green once it has actually bound, or red with the bind error if it failed to bind. The "authentication required" and "no public access" lines stay green.
*   **Future Logic:** Real Docker container stats (Container Name / Uptime) streamed via IPC.

---

## 2. Secure Login Portal (`/login`)

The Login Portal is the entry point for other devices on the network. It simulates a secure authentication flow required for local access.

### 2.1 Authentication Flow

#### **Step 1: Primary Authentication**
*   **URL (LAN devices):** `https://<LAN-IP>:8443/login` (TLS via the integrated HTTPS proxy; install VAF's certificate authority on the device first, after comparing its fingerprint, see section A3). The desktop app reaches the local UI directly at `http://127.0.0.1:8005` (the internal plain channel; with TLS off `http://127.0.0.1:8001`); both ports are localhost-only and not reachable from the LAN.
*   **UI:** Clean, branded login form.
*   **Inputs:** Username & Password.
*   **Logic:**
    *   Checks credentials against the local SQLite user database.
    *   **Security:** Rate limiting to prevent brute-force attacks on the local network.

#### **Step 2: Mandatory 2FA Setup (First Time)**
*   **Trigger:** Occurs immediately after the first successful password entry for a new device/user.
*   **UI:**
    *   **QR Code:** Generated securely for Time-based One-Time Password (TOTP).
    *   **Backup Codes:** Ten codes, displayed *once*. Each replaces the code from the app one time; Settings, Account makes new ones.
*   **Why:** In a shared office LAN, password sniffing is a risk. 2FA ensures that even if a password is compromised, physical access (smartphone) is required to log in.

#### **Step 3: 2FA Verification (Subsequent Logins)**
*   **UI:** Input field for the 6-digit TOTP code, with a switch to a backup code.
*   **Logic:** Verifies the code against the server's time window.

#### **Step 4: User Dashboard**
*   **UI:** A "Welcome" landing page for connected users.
*   **Features:**
    *   **System Status:** Green/Red indicators for Memory DB and LLM availability.
    *   **Activity Log:** Audit trail of recent actions (e.g., "Logged in", "Ran Workflow").
    *   **Main Console Button:** Redirects to the main Chat/Agent interface (`/`).

---

## 3. Role-Based Access & User Isolation

To ensure security and privacy, the system strictly separates "Infrastructure Configuration" from "Personal Customization". This concept is technically referred to as **User Profile Isolation**.

### 3.1 Settings Visibility Matrix

When a user logs in via the Local Network, the Settings Interface adapts dynamically based on their role (`Admin` vs. `User`). Standard users operate within their own isolated "sandbox" and cannot modify system-critical parameters.

| Settings Category | Admin (Host) | Standard User (Client) | Scope / Logic |
| :--- | :---: | :---: | :--- |
| **General** | Visible | **Hidden** | API Keys & System-wide secrets. |
| **AI & Model** | Visible | **Hidden** | Global LLM selection (Llama/OpenAI), plus sub-agent and thinker provider/model, set by Admin. |
| **Local Network** | Visible | **Hidden** | Only Admin can manage users and network ports. |
| **Persona**, **Voice**, **Interface** | Visible | **Visible** | **User-Scoped:** the person's own agent, voice profile, language, look and time. What holds for the whole installation (how many memories the agent uses, voice output, opening links and files by itself, sub-agent terminals) is offered to the Admin only. |
| **Connections** | Visible | **Visible** | **User-Scoped:** Integrations (WhatsApp, Discord) linked here apply *only* to this user. |
| **Automations** | Visible | **Visible** | **User-Scoped:** Users can schedule their own personal workflows. |
| **Advanced** | Visible | **Restricted** | Users see only personal settings; system management panels (Tools, MCP, Workflows) are hidden. |

### 3.2 The "User Box" (Data Scoping)

**"Scope"** determines where data is stored and who can use it.

1.  **Global Scope (Admin/System):**
    *   *Example:* The Admin configures the `OpenAI API Key`.
    *   *Result:* All users can *use* the AI to chat, but they cannot *see* or *change* the key. This is enforced server-side: `GET /api/config` (and the WebSocket config push) redact secret values for non-admins via `Config.config_for_user()` / `Config.is_secret_config_key()` (API keys, OAuth client secrets, encryption/KEK keys, the JWT secret, and the Memory DB / Redis URLs), so secrets never reach a non-admin client even if a settings panel is opened directly. Admins still receive the full config.

2.  **User Scope (Personal Profile):**
    *   *Example:* User "John" connects his personal **WhatsApp** account in the "Connections" tab.
    *   *Result:*
        *   The token is stored securely in `users/john/credentials.enc`.
        *   Only John's agent session can read/write to that WhatsApp account.
        *   The Admin or other users cannot access John's messages.
    *   *Analogy:* Think of it like a corporate email. The company (Admin) provides the server (Infrastructure), but your mailbox (Personal Scope) is yours alone.

### 3.3 Conflict Prevention & Instance Isolation
Crucially, isolation extends to **runtime execution**.
*   **Parallel Integrations:** If User A and User B **both** have WhatsApp integrations active, the system spawns two distinct, isolated instances of the `WhatsAppService`.
    *   User A's instance connects to Phone A.
    *   User B's instance connects to Phone B.
    *   There is **zero overlap** or conflict. The system routes incoming events (e.g., a message received) specifically to the correct user session based on the instance ID.

### 3.4 Task & Queue Isolation (The "Queues")
Workloads are managed to prevent one user from hogging the system.
*   **User-Specific Command Queues:** When a user initiates a task (e.g., "Research this topic"), it is pushed to their personal **Task Queue**.
*   **Fair Scheduling:** The central "Task Manager" distributes compute resources fairly. User A's long-running automation will typically run in a background worker, ensuring that User B's interactive chat remains responsive.
*   **Non-Blocking:** A heavy database query by one user does not freeze the interface for others. Each "box" runs its processes independently.

---

## 4. Future Implementation Roadmap

To turn these Dummy UIs into functional features, the following backend logic is required:

### **Phase 1: Database Schema**
*   Create `LocalUsers` table in SQLite:
    ```sql
    CREATE TABLE local_users (
        id UUID PRIMARY KEY,
        username TEXT UNIQUE,
        password_hash TEXT,
        role TEXT, -- 'admin', 'user', 'guest'
        totp_secret TEXT,
        permissions JSON, -- List of allowed tools/workflows
        is_active BOOLEAN
    );
    ```

### **Phase 2: Middleware & Auth**
*   Implement NextAuth.js or a custom JWT middleware.
*   Protect all API routes (`/api/*`) to check for a valid session token from the `LocalUsers` table.
*   **Network Restriction:** Allow Login page access from any IP, but restrict Admin Settings strictly to `localhost` (the host machine) for safety.

### **Phase 3: 2FA Logic**
*   Integrate `otplib` for TOTP generation and verification.
*   Store `totp_secret` encrypted in the database.

### **Phase 4: Docker Networking**
*   Update `docker-compose.yml` to expose ports securely. The integrated HTTPS proxy port (`8443`) is the only port exposed to the LAN; the backend (`8001`, which also serves the web interface) and its internal plain channel (`8005`) stay bound to `127.0.0.1` and are not LAN-reachable.
*   Implement a helper script to detect and display the Host Machine's LAN IP address automatically in the Settings UI.

---

## 4. User Experience (UX) Summary

The goal is a security model suitable for a local application.

1.  **Admin** opens Settings on their PC, enables "Local Network", creates a user `colleague`.
2.  **Colleague** installs VAF's certificate authority on their iPad (fingerprint compared with the one the admin reads in section A3) and opens `https://<LAN-IP>:8443` (TLS via the integrated HTTPS proxy).
3.  **Colleague** logs in with temp password.
4.  **Colleague** is forced to scan a QR code with their iPhone and enters the code.
5.  **Colleague** chooses a password of their own, saves the backup codes and gains access to the specific Tools/Memories allowed by the Admin.

This ensures that VAF can be used securely in team environments without exposing the full system to everyone on the WiFi.
