# User Isolation in VAF (Multi-Tenant Security)

This document explains how VAF isolates users from each other when running as a cloud service with multiple authenticated users. It covers every layer of the stack, documents the security mechanisms in place, and provides guidelines for developers building new features.

## Overview

VAF uses a **`user_scope_id`** (UUID) as the universal isolation key. Every user who authenticates receives a unique `user_scope_id` from the auth database. This ID flows through the entire stack - from the WebSocket handshake down to the database row - ensuring that one user can never access another user's data.

```
┌────────────────────────────────────────────────────────────────────┐
│                     USER ISOLATION LAYERS                          │
├────────────────────────────────────────────────────────────────────┤
│                                                                    │
│  Layer 1: Authentication & Identity                                │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  JWT token → request.state.user → user_scope_id (UUID)  │      │
│  │  Server-side extraction only (never trust client)        │      │
│  │  Access JWT honored before any localhost short-circuit   │      │
│  └──────────────────────────────────────────────────────────┘      │
│                              │                                     │
│  Layer 2: Application Logic (FastAPI)                              │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  Depends(get_current_user_scope) on every route          │      │
│  │  All CRUD operations filter by user_scope_id             │      │
│  └──────────────────────────────────────────────────────────┘      │
│                              │                                     │
│  Layer 3: Caching (Redis)                                          │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  Cache keys prefixed with user_scope_id                  │      │
│  │  e.g. "memory_graph:<scope>:<limit>"                     │      │
│  └──────────────────────────────────────────────────────────┘      │
│                              │                                     │
│  Layer 4: Database (PostgreSQL + RLS)                              │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  Row-Level Security (forced, fail-closed) on memories    │      │
│  │  RLS forced; app data role cutover to vaf_app pending    │      │
│  └──────────────────────────────────────────────────────────┘      │
│                              │                                     │
│  Layer 5: Filesystem                                               │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  <data_dir>/scopes/<scope>/ per account (mail, messages) │      │
│  │  Automations, reminders, trust: one store per scope      │      │
│  └──────────────────────────────────────────────────────────┘      │
│                              │                                     │
│  Layer 6: Sandbox (Docker)                                         │
│  ┌──────────────────────────────────────────────────────────┐      │
│  │  Own container per environment, labelled with its owner  │      │
│  │  Labelled owner, non-root, own network                   │      │
│  └──────────────────────────────────────────────────────────┘      │
│                                                                    │
└────────────────────────────────────────────────────────────────────┘
```

## 1. Authentication & User Scope Extraction

### How `user_scope_id` is established

When network mode is enabled and a user logs in, the auth system issues a JWT containing the user's `user_scope_id` (UUID), `username`, and `role`. The `AuthMiddleware` (in `vaf/auth/middleware.py`) validates the JWT on every HTTP request and populates `request.state.user` as a consolidated dict:

```python
# Set by AuthMiddleware after JWT validation
request.state.user = {
    "user_id": "<sub>",
    "username": "<username>",
    "role": "<role>",
    "user_scope_id": "<uuid>",
}
```

Routes do not read `request.state.user` themselves. They ask `vaf/auth/caller.py`: `request_account(request)` gives the account the request acts for (`user_id`, `user_scope_id`, `username`, `role`), `caller_is_admin(request)` whether it has admin rights, `signed_in_identity(request)` whether there was a sign-in at all. A sign-in has to name its account by scope and by name; one without either is refused with 400 at the door while Local Network is on, from this machine too, and by `request_account` behind it, and nothing is filled in. Which token a request carries and whether it lets somebody in has one reader as well, `vaf/auth/access_token.py`. `tests/test_one_reader_of_who_asks.py` refuses a second one of either. The WebSocket lane resolves the same identity **once, at the handshake**: the presented token is decoded and the scope from its payload is stored on the connection (`web_interface.set_connection_user`). Every later handler asks the connection, never the message:

```python
# vaf/harness/web_server.py - inside a WebSocket handler
user_scope_id = manager.get_connection_user(websocket)
```

The connection keeps that identity until its endpoint has ended: whoever closes it (a revocation, a sign-out, a slow or broken line) only shuts it out (`leave`), and no command is taken from it after that. A connection that was opened for an account and has none any more is not the same as one that never had an account: the getters raise `IdentityGone` and the command loop answers `access_denied`. The trust in this machine (an expired token of its own window) is decided at the handshake and gives the connection the local admin's account there.

**Critical rule**: identity is never read from message content. No field of a chat payload is consulted for `user_scope_id`, so a client cannot present another user's scope - there is nothing to strip, because nothing client-sent is ever trusted as identity in the first place. This is the same rule the tool dispatcher applies to model output, where a tool's declared `identity_kwargs` are **assigned over** whatever the model produced rather than defaulted, and an identity key the tool does not declare (and does not list as its own parameter, in which case it is the model's argument and never the caller's identity) is **removed** from the call.

The integrated HTTPS proxy relays WebSocket traffic to the backend with `max_size=None` so large `history_update` frames are not truncated; this loopback-proxy path is where the JWT-over-loopback identity handling lives. See [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md) and [WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md) for the transport detail.

The resolved scope is then bound onto the agent for the turn (`vaf.core.identity_binding.bind_identity`, called by the headless runner) and propagated to all downstream services (memory, tools, automations).

**Token before localhost short-circuit.** `AuthMiddleware` extracts and honors a presented access JWT **before** any localhost short-circuit, so a valid token always establishes the real identity regardless of peer IP. A tokenless localhost request leaves `request.state.user` unset (internal IPC / single-user desktop). This is what lets a LAN user proxied over loopback by the integrated HTTPS proxy get **their** scope instead of the local admin's: because the token is read before the localhost branch, a remote user arriving over the loopback proxy is identified by their own token rather than inheriting the local-admin identity.

**"Localhost" means REALLY local, not just a loopback peer.** The integrated HTTPS proxy terminates TLS on `0.0.0.0` and relays every LAN device to the backend over loopback, so the raw socket peer is `127.0.0.1` for remote users too. Trusting the peer alone therefore treated the whole LAN as local: a tokenless LAN request reached every non-exempt route and the route floors below promoted it to the local admin. The middleware now resolves the client through `vaf.network.binding.effective_client_ip(peer, x_forwarded_for)`, which honors `X-Forwarded-For` **only** when the immediate peer is loopback (a relay on this machine), and reads the RIGHTMOST hop that is not loopback: a relay appends what it saw, a client can only write to the left of it, and a loopback hop names this machine. The polarity is fail-safe: a forwarding hop **removes** trust and never grants it, so a client can make itself look more remote but never more local. Such a relay connects from `127.0.0.1`: a relay on this machine pointed at the frontend port reached the backend through the Next.js `/api` door with no hop at all, because that door passed on no `X-Forwarded-For`, and every visitor had the owner's tokenless trust (measured on a test server: the account list, 200). That door is gone: the backend serves the web interface itself, so no second server relays `/api`. The HTTPS port switches uvicorn's own proxy-header handling off: it trusted the addresses in the `FORWARDED_ALLOW_IPS` environment variable, and with `*` a LAN device that wrote `X-Forwarded-For: 127.0.0.1` was this machine (measured), so the resolver alone decides there ([The HTTPS door holds](../setup/NETWORK_FEATURES.md#the-https-door-holds)). Requests with no hop at all, or only loopback hops - internal loopback IPC (`/api/subagent/stream`, `/api/workflow/update`, `/api/heartbeat`) and the desktop window on its loopback address - are unchanged and still pass without a token. NAMED BOUNDARY: a raw TCP forward on this machine (`ssh -R`, socat) writes no header, so its clients are this machine; never put one in front of VAF ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#who-the-client-is)). The two event routes take ONLY that caller: they require an admin identity (`require_admin`), which the tokenless local process is, because they trust what they are sent (the named session, the named file, a broadcast to every connection); an account's token is refused there. The same resolver backs the WebSocket handshake (`web_server._ws_client_ip`), the OAuth callback loopback exception (`oauth_session_binding._real_client_ip`), the admission check (`AdmissionGuard` in `vaf/network/admission.py`, which judges HTTP requests and WebSocket handshakes alike) and the addresses written to the security log, so none of them can disagree about who the client is. They reach it through `binding.connection_client_ip(conn)`, the only place in `vaf/` that reads a connection's client address; `tests/test_client_address_has_one_reader.py` refuses a direct read anywhere else. The IP check was the site that still read the peer: it passed every request the proxy relayed, a public address included.

### The account rows are sealed

The accounts live in `local_users`, in the same PostgreSQL as the memories, and whoever can write that table could otherwise set their own password hash and `requires_2fa_setup`, sign in and enrol a fresh second factor. Writing it takes the database password (the published default until `vaf secure rotate-db`), and the database is reachable from every process on the machine and from the containers on the stack's network. So every row carries `seal`, an HMAC-SHA256 under `account_seal_key` from the data keyring, over the columns that grant a login or authority (`SEALED_COLUMNS` in `vaf/auth/account_seal.py`). A row whose seal does not verify grants nothing: the login (checked after the password, so a stranger learns nothing about a row, and before the terminal door's hash copy and any token), `/setup-2fa`, `/verify-2fa`, `/me`, the per-request standing check (a token whose account was changed answers "tampered" and is refused), the tool permissions (no account) and the account directory (inactive) all ask it, and each refusal is the security event `account_seal_broken`. Every ORM write re-seals the row through a mapper hook, so no writer seals by hand; the hook checks the OLD seal first, so a harmless write (a login time, an admin's edit) cannot launder a row changed outside VAF: such a row is frozen, the admin's edit and resets answer 409, deleting it stays possible, and a terminal on the machine re-establishes it (`vaf users reset-password NAME`, which shows such a record and asks first, and writes nothing when the record changes while the new password is typed: the reset reads the row again under a lock and compares it with what was shown). The sealed `permissions` also carry what the sign-in remembers, under `sign_in`: the hashes of the backup codes and whether the password has to be replaced (`vaf/auth/sign_in_state.py`, their only reader and writer). Columns of their own would change every seal, so an account written by this version could not sign in after going back to the one before; a row without the key has no codes and nothing due. Two writers of one account take turns: whoever writes a sealed column reads the row under its lock first (`account_seal.row_for_update`, `SELECT ... FOR UPDATE`), so the second one seals what the first one stored instead of what it had read before; passwords are hashed before the lock, and a password reset that finds the password changed meanwhile answers 409 `record_changed_meanwhile` and changes nothing. A change that can take an administrator away (role, active, deletion) locks every active administrator with the row, in the order of the ids, before it counts who is left (`user_admin.row_and_admins_for_update`), so the last administrator cannot be removed, also when two do it at once. A deletion takes the lock on the names (`names_held`, which can take a minute) before those rows, never the other way round (`tests/test_account_row_lock.py`). The hook reads the old values from the ORM's attribute history, so a writer assigns a NEW value to a sealed column: a value changed in place (the loaded `permissions` dict) is read back as the old one, and the hook refuses the write as changed outside VAF (`tests/test_account_permission_writes.py` drives every permission edit through the real seal). Rows that predate the seal are sealed once, at the first start that has it (trust on first use); that this happened, and that the installation has had an admin, is recorded in the keyring, so nulling the seals or deleting every admin row does not reopen anything: the web setup (`/needs-setup`, `/setup-code`, `/bootstrap`, `/test-veyllo-key`) stays closed and only `vaf setup` in a terminal can set an admin up again. Before the first admin exists, a browser that is not on this machine needs the setup code `vaf setup code` prints in a terminal on it ([NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md)). Making a token for programs asks the seal too (`mint_program_token` in `vaf/auth/sessions.py`), so a row changed in the database cannot be turned into a long-lived credential. NAMED BOUNDARY: whoever can read the keyring (the VAF system user, root) can seal, the same boundary as the JWT secret.

### Local mode fallback

The local-admin floor of the routes is one function, `request_account` in `vaf/auth/caller.py`, and it is **unconditional**: with no `request.state.user` it returns the local admin, by the scope and the name the owner is configured with, regardless of `local_network_enabled`. That is deliberate - in single-user desktop mode the auth middleware does not run, so the floor is the only identity source for the entire app. What keeps that floor out of LAN reach is `NetworkModeLayers` (`vaf/auth/middleware.py`), registered in every mode and deciding on every request: in network mode the auth middleware challenges any request that is not really local, and with Local Network off any request that is not really local is refused outright (403, a WebSocket with 4003). It used to be the auth middleware alone, added when the backend was imported and only if Local Network was on then, so a VAF started with it off and switched on in the settings served other devices as the local admin until a restart (measured: the whole configuration and the account list, 200). The one exception is `get_current_user_scope` in `vaf/memory/routes.py`: while Local Network is on, a request without a sign-in gets no scope there and sees no memories.

**"Really local" also means "not another web page".** A browser on this machine is a loopback client whatever page it shows, and the `vaf_token` cookie goes to every localhost port. So a page served from another localhost port, a LAN address, or a DNS name rebound to `127.0.0.1` reached these floors, and the cookie, as the owner. `ForeignOriginGuard` (`vaf/auth/middleware.py`) is registered in every mode, single-user included, and refuses what the browser marks as coming from a page that is not VAF's own (`Origin`, `Sec-Fetch-Site`, the dialled `Host`) before any identity is resolved, on HTTP and on the WebSocket handshake. Clients that send no browser marks (CLI, IPC, the tray) are not judged. The rules are in [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#origin-guard-every-mode).

When running locally without authentication (CLI or Web UI without JWT), VAF uses the scope and username from config:

- **`local_admin_scope_id`**: Default `00000000-0000-0000-0000-000000000001` (the placeholder VAF works under while no account exists). When the first admin is created - in the browser via `POST /api/auth/bootstrap`, or in the terminal via `vaf setup` - the shared layer `vaf/auth/user_admin.py` gives the account this scope, so everything kept under it stays its owner's, and writes the account's scope here so CLI and localhost use the same identity as the logged-in admin. An account that has or had the placeholder keeps it alone: a later first admin gets a random scope, and so does one set up again after a lost database, because a token issued for the recorded scope must stay refused (`_first_admin_identity`). The placeholder is an address and never a permission: rights come from the signed token and the account row.
- **`local_admin_username`**: Default `admin`; set to the first admin's username when that account is created (either route). It is a real username, not the literal `admin` - the agent workspace under `~/.vaf/users/<username>/` is keyed on it. What was kept under the owner's former name (that folder with the profile, the soul, the front office and the WhatsApp login, the messenger history, the waiting sends, the GitHub activity, the name in the whitelists) moves to the new one: `owner_claim.claim_names`, never for a name another account has, and only when the accounts can be read or none was ever made. An owner who got another name under an earlier version has no former name on record; what lies under `admin` is then looked for once (`admin_done`), and never when an account is or was called that at the first look or the deletion of such an account is unfinished; the WhatsApp login there stays where it is. A former name is refused for new accounts, also when everything under it has moved, because the owner's chats go on under it. The id of the agent's chat with a WhatsApp or mail contact carries the name: that chat goes on under its earlier id while its record names the owner (`session.chat_goes_on_in`). Discord's rows keep the literal name `admin`, which that lane writes and reads; without a scope it always means the owner's store (`channel_message_store._db_path`). A Discord turn runs under the owner's present name (`config.present_lane_name`), so it reads the owner's profile, time zone and Front Office rules. A front office profile stays where another account's name gives the same folder. "Local Admin", the owner's name before `admin`, is refused for new accounts, and its folder is the owner's only while no account has had that name. A paired Veyllo App device is not renamed: the device list answers the owner's present name (`devices._public`). The WhatsApp login moves only while no bridge process writes into it.

Use `get_local_admin_scope_id()` and `get_local_admin_username()` from `vaf.core.config` instead of reading config directly. This keeps data scoped consistently and avoids a split between "logged-in" and "local" identities.

**Who counts as an admin: `is_admin_identity(role, user_scope_id)`.** Admin is two halves and both are load-bearing. The **role** half covers every admin account: VAF supports more than one admin (user management refuses only to delete the *last* one) and each carries their own scope UUID. The **scope** half covers the machine owner when there is no role claim at all - the tokenless desktop, the CLI and automations resolve to `local_admin_scope_id`. Only one scope can ever be the local admin, so a scope-only check silently demotes every additional admin, and a role-only check locks the owner out. The role is read exclusively from a signature-verified JWT claim (issued from `LocalUser.role` at login) and, for tools, is **assigned** by the dispatcher over whatever the model put in the arguments - never honored as model input. Use this helper rather than rebuilding the comparison: the file gates below were the three places that had rebuilt it scope-only and drifted (guarded by `tests/test_admin_identity_is_role_aware.py`).

**Where the binding happens.** For channel and WebSocket clients the headless runner applies this fallback through its turn binding (`bind_turn` in `vaf/core/turn_binding.py`, which calls `bind_identity`; the queued task's identity comes from `_task_turn_binding` in `vaf/core/headless_runner.py`). All three runner lanes bind that way before their turn: a queued task as the task's identity, an agent room's turn as the account whose room it is, and the summary of finished sub-agent work as the chat's owner, with admin rights from the account (`config.is_admin_account`), because a session file carries no role. The interactive CLI (`vaf run` and `vaf prompt`) does **not** go through the queue - it calls `Agent.chat_step()` directly - so it binds the local-admin scope and username explicitly at agent creation, via `_make_cli_agent()` in `vaf/cli/cmd/run.py`. Without this the CLI would run under scope `None` (the `"default"` bucket) and diverge from the WebUI admin: a stale `last_interaction` and memory/RAG that cannot see the admin's data. The binding is re-applied on every agent (re)creation, because `Agent.__init__` does not set a scope.

### Hybrid Scoping Strategy (Local Mode Stability)

To bridge the gap between strict multi-tenant isolation and a low-friction local experience, VAF uses a **Hybrid Scoping Strategy**. This is especially important for long-lived connections like Email and WhatsApp.

**The Problem:** In local mode, a user might set up Email under one UUID, then clear their browser cache, getting a new UUID. Without fallbacks, the Agent would think no accounts are connected.

**The Solution:**
- **Read Operations (Lookup):** Tools follow a lookup chain (Scope → Legacy → Single-other-scope). This makes the system "self-healing" against UUID changes in local mode.
- **Write Operations (Update/Auth):** Refreshed tokens are written back under the **requested scope** (the scope the caller passed in, with the local-admin scope normalized to the legacy bucket); see `get_valid_access_token()` in `vaf/core/oauth_pkce.py`. The lookup chain makes subsequent reads find the fresh entry; a credential found under a legacy fallback key is not migrated or deleted, so a stale legacy entry can linger until the account is removed.

**Best Practices for Developers:**
1.  **Trust the Fallbacks:** Use helpers like `get_valid_access_token()` or `_get_email_config()` which already implement the fallback logic. Do not implement manual string comparisons with `"admin"`.
2.  **Propagate the ID:** Always pass the `user_scope_id` down to internal transport functions so they can choose the correct credential bucket.

### The end of an account

A scope is an id no later account gets, so what lies under it is out of reach once its account is gone. A NAME can be given again, and some stores are keyed by it. Measured before: a new account named like a deleted one read its identity and assistant instructions, its Front Office briefing, its old contacts, its cloud, GitHub and mail connections and a cloud token stored under the name. `vaf/core/account_end.py` ends an account; every row of the store list (`vaf/core/data_stores.py`) says in its column `account` whose its entries are, and `tests/test_data_stores.py` refuses a row without it.

| `account` | Entries are found by | Data kept (the default) | Data deleted for good |
|---|---|---|---|
| `scope` | the scope | kept where they are, unchanged | the entries that are named exactly like the scope are removed |
| `name` | the account name (`users/<name>/` in both roots) | the folder is renamed to `<name>.ended-<UTC time>`, a link itself and not what it leads to | the folders set aside are removed, a link itself and not what it leads to |
| `chats` | the chat, and the chat by the owner written in it | kept. A messenger or mail chat, whose id is built from the name or from the messenger's own id, moves unchanged into its owner's chat archive, because the next account of that name or messenger would continue it. A chat file is named after its id, so a second one of the same id goes into a numbered folder in that archive. One that names no owner is the account's when the name written in it, or else the name in its id, is the account's; one that may be the machine owner's or a standing account's stays. The server writes the machine owner into chats without an owner at its start (`claim_unscoped`); such a chat is still the ended account's when both the name written in it and the name in its id are. It goes into the folder `no-owner` of the archive, which no reader opens | the chats whose owner is the scope, with their attachments, copies, waiting drafts and summaries, its deleted chats, and the ones set aside at the end |
| `rows` | one store for all accounts, with their entries inside | kept, except what gives access or is found by the name: connections and registered numbers in the config, chat addresses, and the scope in the lists of shared tools and skills | the entries of the scope: messages and held sends, mail, calendar, reminders, notes, tag links, memories (`DELETE ... WHERE user_scope_id = <scope>`, under row level security), sandbox environments with their volumes, the browser profile, and the rooms nobody else is in |
| `access` | scope or name: logins, stored passwords, keys, browser logins, paired devices, tool grants, sign-ins at tool servers | removed | removed |
| `ages`, `none` | short-lived files, and the installation's own | unchanged | unchanged; the first go on their own |

**The choice.** `DELETE /api/users/{id}?data=keep|delete`, the page's dialog and `vaf users delete NAME [--delete-data]` all call `user_admin.delete_account`; only an administrator may, and without `data` the data is kept (another value answers 422 and changes nothing). A request that deletes data for good also carries the account's name as `name`, or it is refused and nothing is deleted (400 `name_needed`); the page and the terminal send it. The page asks every time with "keep" chosen, and says before what goes, what stays and that it cannot be undone. Kept data is listed below the user table (`GET /api/users/ended`: name, time, state, what is left; no scope, no folder, nothing of the content) and in `vaf users kept`, and deleted from there (`DELETE /api/users/ended/{id}`, `vaf users delete-kept CODE`, the first eight characters of the entry's id, which stay the same when another account is deleted). When nothing is left the entry goes as well, and names like the account's are free again. `vaf/core/account_data.py` holds the removal: an entry is only removed when it names this account and nobody else, and every doubt leaves it and names it. The answer is "deleted" only when everything is proven gone. A file that cannot be read, a Docker that keeps a volume, and a database that does not answer are each named, the entry stays, and the next start or **Try again** goes on. The ids of the chats and rooms that went stay in the entry until then, because what is stored under them is found by nothing else. The database is asked with the memory switched off as well; only where none was ever set up on this machine is there nothing to ask.

**The order.** The record (`<data_dir>/ended_accounts.json`, encrypted) is written before anything else, and without it nothing is deleted. Then the account row goes, then the running work stops, then access, then what lies under the name. The credentials go before the connection lists, because a keyring cannot be listed and those lists name its entries. The running work is stopped as a step of its own right after the row is gone, so it does not depend on anything after it, the list of the standing accounts included: when that cannot be read, access ends all the same and what lies under the name waits. While the system's keyring does not answer, `left` says so and the list that names a connection stays, when the keyring may hold its key: the key was in no encrypted file, or this installation has had a keyring that answered (`<data_dir>/keyring_used`, written the first time one does), so an older key can lie there beside the one in the file. Which keys were in a file is written into the record before the first of them is removed, so an end that is interrupted between the keys and the lists finishes on a machine without a keyring too. A step that fails is named in `left`, the others still run, and the server tries again at its next start (`resume_account_ends`); a record whose account still stands is withdrawn once the process that wrote it is gone (it is named in the record), so a second process does not take the record away from a deletion that is still running. The server tries up to four times within about 13 minutes, and goes on doing so after a tray restart within the same process, also when the four tries were used up before it. `DELETE /api/users/{id}` runs this as a task of its own, so a client that hangs up does not leave it half done, and answers `message`, `data` (`"kept"`, `"deleted"`, `"partly_deleted"`), `left` and `kept_id`. With the choice to delete, the data goes last, after the access and outside the lock on the names, because it takes as long as the files take. It has a lock of its own (`ended_accounts.json.removing.lock`), so one removal runs at a time, also with `vaf users` beside the server; a second process waits up to a minute, then answers that data is left and why, and changes nothing; the record stands until nothing is left, so a crash, or a database or a Docker that does not answer, is finished by the next start or by another try. A row of `left` has `what` and `why`, `part` (its kind, for an interface that words it itself), `shared` for what another account uses as well and `entries` for connections whose keyring is silent.

**A folder of a standing account is never moved.** Whose a folder is, is asked by name, by the reduced forms the Front Office and contact stores make of a name (`al.ice` opens the file in `alice`), and by asking the file system about every spelling a standing account opens. A standing account's folder that is a link is followed step by step: the folder or link it leads through or into stays. Where the answer is doubtful the folder stays and `left` names it: without an account directory nothing under a name is touched, and without a readable config nothing is deleted at all.

**Before a name is given again** (`free_the_name`, called by `create_local_user` before the row exists; the last look at the names, this step and the commit happen under one lock, `names_held`, which every end takes as well) an unfinished end of that name is finished, and what an account deleted by an earlier version left is set aside as `<name>.previous-<UTC time>` and recorded; when only a part of it could be moved the record stays open and the next start or the next try goes on. When something the name would open can be neither moved nor told apart from another account's, the creation is refused (500 `login_leftover`). While the keyring does not answer and may hold a key under that name, the refusal is 500 `keyring_silent` with the place in the settings in `entry`: start VAF where the keyring is unlocked, or, if that keyring is gone for good, remove the entry in the page (the dialog that says so, and the list below the user table, offer it after a second question; `POST /api/users/ended/forget-connection` with `{"entry"}`). Taking it out of `config.json` by hand while VAF is not running does the same. A name that shares files with another account's is refused too (409 `username_taken`): older Front Office profiles (`front_office.json`) and contact lists saved by name (`contacts.json`) lie under a form of the name without dots, spaces and other signs, which `al.ice` and `alice` share. That holds next to a standing account, the machine owner, and a deleted account whose data is kept; the deleted account's own name may be given again. The name of a folder that is kept is refused as well (409 `username_reserved`). All of these are rules of one function, listed under "What a new account may be called" in section 6. The first admin keeps its folder: the owner set up again after a lost database is the same person.

**A stored file that cannot be read** stops account creation for every name, because nobody can say what it holds for that name. The answer is a 500 with the file's name in `file`:

| `code` | File in `<data_dir>` | What to do |
|---|---|---|
| `passwords_unreadable` | `email_credentials.enc`, `cloud_credentials.enc`, `github_credentials.enc`, `user_secrets.enc` | Restore the file or its key from a backup, or move the file away. Then everything stored in it has to be entered again, for every account |
| `ended_accounts_unreadable` | `ended_accounts.json` (stops deletion too) | Restore the file or its key, or move the file away. The kept data stays, but VAF no longer knows which accounts it belongs to: an unfinished end is not finished, and the folders set aside keep only their names |

Named boundaries:
- The machine owner's account: its data is the machine's own, which the desktop without a sign-in uses. Deleting that account ends its running work and its WhatsApp and moves nothing; no ordinary account can take its name. Its data is never deleted for good, neither with the account nor later (400 `owners_data`), and that holds for the scopes the owner had before (`local_admin_former`). Nor is it given to anybody: the administrators who stand after that do not get it, and it stays what the desktop without a sign-in uses. Only the first setup of an installation without any administrator (a lost database) counts who is set up there as the same owner and hands on what the owner had. What other deleted accounts left is not part of that; it stays in the list of kept data.
- A room somebody else is in stays, with its shared folder and what the account wrote in it, until the last account in it is gone. A guest from another computer counts as well: while one is in the room it stays, also when no account here is in it any more, and the answer names it (`a room with a guest`, `shared`). VAF does not remove such a room by itself later. A room or a chat file, among the deleted chats too, that cannot be read is named, and the entry stays open.
- Folders of names that look alike (`Alice` and `alice`): a folder with the exact name of a deleted account is that account's. One that only looks like it stays when it may be somebody else's, and is named. Where the file system keeps one folder for both names, it goes with the last of the accounts.
- A folder of the account that is a link to another place: the link stays, what it leads to stays, and the entry stays open and names it on every try. Once an administrator has removed the link (and, if it is wanted, what lies there), the next try finishes the deletion. A link to an entry beside it, or to nothing, is just removed.
- A copy left by a write that a hard stop cut off (VAF writes a file under a temporary name first): the removal clears those in the folders the accounts share once they are five minutes old, whoever wrote them, because nothing reads them. A younger one can belong to a write that is running. It is waited for, then named, and the next try takes it. In a store folder that is a link to another place such files are named and stay, because they can be somebody's own there.
- A copy of a long chat that names neither an account nor a chat, or cannot be read, may be this account's: the entry stays open until the cleaning of old copies (14 days) has taken it. Copies name the account they were made for, and one that names another account stays. One that names a chat alone is found as long as that chat was there when the account was deleted; if the chat had been deleted before, the cleaning takes the copy.
- An account an earlier version deleted has no scope on record. Of it, only what lay under its name can be deleted: folders, and chats that name it. What is stored under its scope cannot be told from another account's.
- Working notes of runs without a chat name no account. They stay.
- Backups are not changed: they hold the data until they are removed (see [BACKUP_RESTORE.md](../setup/BACKUP_RESTORE.md)).
- Kept data keeps the profile volume of a personal browser (`vaf-browser-profile-*`) too. It is addressed by the scope; the deletion for good removes it.
- Two accounts from before such a pair of names was refused (`al.ice` beside `alice`) each write their own `front_office.json` and `contacts.json`, in the folder of their own name. An older file under the form they share is read by the account whose name is that form (`alice`); when neither's is, nobody reads it, because the file does not say whose it is. Capitals alone do not count as such a difference: `Alice` keeps the older file `alice` beside `al.ice`, unless an `ALICE` stands as well. When one of them ends, the file goes with the account that is called like the folder, whether its data is kept or deleted for good; a file that is nobody's by name stays while one of them stands, and an empty file `of-more-than-one-account` beside it (`account_names.SHARED_MARK`) keeps it from becoming the last one's, also when the record of the ended account is gone. One thing is taken from a file that is not read: whoever is **blocked** in it stays blocked for every account it could have belonged to (`contacts_store.blocked_before`), because answering somebody who was blocked cannot be taken back. Only the account's own decision about that person lifts it (`sender_access`); a record the channel sync wrote, which decides nothing, does not. When the account that is called like the folder ends, its blocks go with it. Named boundary: an account with such a name can tell whether an address it entered itself is blocked in the shared file, because the contact book says that the assistant does not answer there; no name and nothing else of the file is shown. On macOS and Windows two accounts from before that differ in capitals alone open one folder by their own names, and the empty file does not separate them there.
- While no keyring answers, a listed connection whose key was never stored cannot be told from one whose key is in a keyring out of reach. The end of its account stays open (`left` names it) until the keyring answers or the entry is removed, in the page or in the configuration. A password that is in such a keyring after all stays there, and nothing in VAF names it any more.
- An installation whose keyring has been out of reach since before `keyring_used` was written has no such note. A key in a file is then taken for the only one.
- A chat the machine owner was given at a start stays when only one of the two names is the ended account's: it may be the machine owner's.
- A link deeper inside a standing account's folder is not followed; only the folder itself is.
- Kept data is given to nobody; it can only be deleted. An administrator with access to the machine can copy files by hand; encrypted stores are not readable that way.

Pinned by `tests/test_account_end.py` (every kind above, a crash after each step, a full disk, an unreadable record, and a seeded fuzz over names, twins and links), `tests/test_account_data.py` (every store after a deletion for good, a second account unchanged, and a seeded fuzz over several accounts, orders and shared rooms) and `tests/test_account_end_web.py` (the page).

## 2. Memory System Isolation

The memory system is the most data-sensitive component. Every memory operation is scoped.

### Fail-closed scope resolution

Memory reads fail **closed** when no scope is available. `RagPipeline.search()` returns `[]` for an empty scope in **both** the vector and the lexical/hybrid lanes - a missing scope means **no results**, never "search all". `run_memory_search_sync` resolves a concrete scope up front and **denies** (returns nothing) when no scope is present in server/multi-user mode, flooring to the local-admin scope only in genuine single-user/local mode. An unparseable scope is treated as a deny as well, so a missing or malformed scope yields no results rather than searching across all users.

**Reading ACROSS a user's own chats has a stricter ownership rule than listing them.** `SessionManager.list()` filters leniently: a session with no `user_scope_id` passes every scope's filter, and its callers add the ownership they need. The chat lists (`SessionManager.list_conversations`, behind the sidebar's `list_ui`, `vaf run`'s and `vaf chat`'s lists and the facade's `vaf.list_sessions`) apply the owner rule `is_session_owner`: a session with no owner is the machine owner's (one from before accounts existed, or one saved by a lane that records no owner; see [SESSION_MANAGEMENT.md](../memory/SESSION_MANAGEMENT.md)). Reading its **content** is a different question, so `SessionManager.iter_owned_sessions()` / `list_owned()` answer the strict one: the caller's scope and the session's scope must both be non-empty and equal. Three consequences that are easy to get wrong, and are pinned by tests:

- **An unowned session belongs to nobody**, not to everybody.
- **Being an admin does not widen it.** The websocket ownership gate answers "may this identity act on that session" (for an admin: on all of them); "is that session this scope's" is a different question and must not be answered with the gate's verdict.
- **Scopes are compared as strings, never parsed.** The configured local-admin scope is bound unparsed on purpose and real stores carry non-UUID spellings, so a UUID gate would silently return nothing on those installations.

`SessionManager.search()` runs on the same walker and takes a mandatory scope; it previously globbed the whole store with no scope at all. Cross Chat Hint (`vaf/core/cross_chat.py`) is the first feature that lifts message text out of one chat into another chat's prompt, so it also refuses conversations with **other people**: a channel session whose endpoint matches a known contact is skipped, and the engine does not ask for hints at all on a front-office turn, a background or automation run, or a voice call. Its push to the browser (`cross_chat_hints`) goes through `push_update_to_user` and is dropped when the scope is unknown, exactly like the snippet push below. Long-term memory treats a contact's chat the other way round: it IS learned, but only into that chat's own namespace, which no other lane reads (the second partition above). The snippets a Front Office turn retrieves from it are pushed to the owner's own RAG-Snippets panel, which is the owner's data. A contact's turn runs under the OWNER's identity, so the identity gates cannot bound what it reaches (an admin owner passes `admin_only` and is exempt from the account allowlist): it is held to the Front Office tools by the engine's allowed set instead (`agent.set_allowed_tools`), which the schema and the dispatch funnel both enforce, for every identity. A tool outside the set is neither offered nor run, so no contact reaches the owner's memory, contact book, chats or mail through a tool (see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#tool-restriction)). The same set tells the engine the turn is not the owner speaking, although it runs on the owner's scope: a contact's turn neither sees nor answers the owner's open background question (its proposal, details and handoff stay out of the prompt, the request stays open), does not set the ask-first latch (kept per account on the agent, and a contact's turn runs on the owner's account; such a turn's prompt also carries no profile digest without the owner's switch, no machine paths and no cross-chat hints; one agent serves every account of a worker, so one account's message neither answers nor holds another account's open question), and carries no line about the owner's last interaction in its system prompt (`Agent._turn_is_from_the_user`). A failed turn's internal error never comes back into a contact chat's context either: `chat_step` does not commit it, and the stored copy the web UI shows is marked so no replay, compaction or Telegram and Discord message index reads it, the index `contact_history` answers from on the contact's own turn (`session.model_text`, see [FRONT_OFFICE.md](../agents/FRONT_OFFICE.md#when-front-office-activates)).

**Retrieval scope alone is not enough - the UI push must be scoped too.** Retrieved snippets are shown in the web UI's "RAG-Snippets" panel via a WebSocket event. That push was previously a *global* broadcast to every connected client, so a correctly-scoped search under user B's scope (including a background thinking or automation run) surfaced B's snippets in user A's open panel even though B's data at rest stayed correctly isolated. The push is now routed to the owning user's connections only and dropped when the scope is unknown (fail-closed); the same applies to the `real_context_payload` X-ray, which carries the full prompt including the memory-context block. The engine publishes the snippets (`agent_events.announce_to_account(user_scope_id, "rag_results", ...)`), the X-ray and the cross-chat hints as agent events stamped with the owner's account, and the web interface's listener (`_deliver_agent_event` in `vaf/harness/web_interface.py`) is the point that enforces it: it sends them with `push_update_to_user` to that account only and drops one without an account. The same holds for the other account events (the notifications, the speaker question, the refetch signals of the inbox, rooms, calendar and Veyllo App room). An account event published inside a tool call of an agent that serves ANOTHER account (a room invitation for the invitee) reaches the process's listeners only, never that agent's own, and its data is masked by the producing chat's credentials first. Real-time events that carry user content must be scoped at the emit site, not only at retrieval.

### CRUD Operations (`vaf/memory/rag.py`)

All memory access methods accept and enforce `user_scope_id`:

| Method | Scope enforcement |
|--------|-------------------|
| `get_memory(id)` | Filters by `Memory.user_scope_id == user_scope_id` |
| `update_memory(id)` | Filters by scope before allowing update |
| `delete_memory(id)` | Filters by scope before soft-delete |
| `search_memories()` | Filters query results by scope; an empty scope returns `[]` (fail-closed) in both vector and lexical/hybrid lanes - never "search all". Both lanes also leave every `chat/<session id>` namespace out unless the caller names one with `chat_key`, which no request body can do |
| `store_memory()` | Stamps `user_scope_id` on new records |
| `get_all_memories()` | Filters listing by scope |

If a user tries to access a memory ID that belongs to another user, the query returns `None` (not found) - the same response as if the memory doesn't exist. This prevents information leakage through error messages.

**Scope is not the only partition.** Inside one scope, what the agent learned in a messenger chat with a
contact lives in that chat's own namespace (`meta.source = chat/<session id>`, see
[MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md#chat-memory-namespaces-what-a-contact-chat-teaches-stays-in-that-chat)).
Every ordinary lookup of the owner's own agent leaves those rows out in SQL; only a turn inside that chat
and the Composer for that chat name the namespace, `update_memory` cannot move a row across the boundary,
and the namespace is deleted hard, as one unit, from the Memory page.

**Tidying is scope-bound and general-lane only.** `RagPipeline.find_near_duplicates`, `merge_memories`,
`retag` and `tag_counts` (behind the `memory_tidy` tool and the background run's tidy offer) take a
mandatory scope and raise on a missing one, filter every query on `Memory.user_scope_id`, and select only
live general-lane rows (one eligibility rule, `RagPipeline._tidy_rows`): never a chat namespace, the Front
Office knowledge, the attachment lane, learned document text or a row stored on another agent's request.
Only a chat agent loads the tool. Every id a merge is given must be the caller's (a foreign id reads as not found, nothing is written). A retag is per scope, and
the tag links it follows, as every save of a memory does, are the account's own (`vaf/memory/tag_links.py`). The decrypted texts the
tidy offer hands the background run's model are the account's own memories, for that account's own run;
the request store keeps only their ids.

### Graph Connections (`vaf/memory/graph.py`)

Memory auto-connect (which links semantically similar memories) is scoped:

```python
# Only find candidates within the same user's memories
if memory.user_scope_id is not None:
    scope_filters.append(Memory.user_scope_id == memory.user_scope_id)
else:
    scope_filters.append(Memory.user_scope_id.is_(None))
# Never wire an ordinary memory to what was learned inside a messenger chat.
scope_filters.append(not_chat_lane())
```

Manual connection operations (`update_connections`, `move_memory`, `get_tree_children`) all validate that both source and target memories belong to the same user.

### Routes (`vaf/memory/routes.py`)

Every memory API route uses FastAPI dependency injection to extract the scope:

```python
@router.get("/{memory_id}")
async def get_memory(
    memory_id: UUID,
    user_scope_id: Optional[UUID] = Depends(get_current_user_scope),
    ...
):
```

The `get_current_user_scope` dependency is `request_account` as a UUID, with one exception: when no user is authenticated and Local Network is on (`local_network_enabled` true) it returns `None`, so the RAG layer fails **closed** (an unscoped request must never see another user's data). Only in genuine single-user/local mode does a request without a sign-in get `local_admin_scope_id`. A sign-in whose scope is no UUID is refused with 400: no memory can be filed under it.

### What the owner has under an earlier scope

`owner_data.claim_owner_data` (`vaf/auth/owner_data.py`) is the one claim both starts call, the web server and the terminal app, before automations, bridges and the calendar begin. It brings what the machine owner has under an earlier scope to the present one: the chats (`claim_unscoped`), every store below, what is kept by name (`claim_names`), and the memories.

Whose data it is, is decided once, by `config.claimable_owner_scopes`: an earlier scope counts only while the account directory answers, knows the owner, and no account has or had that scope. In every doubt (accounts or settings that cannot be read, a second process that holds `owner_claim.lock`) nothing is touched and the next start asks again. A store that cannot be read or written is logged by name and does not stop the others.

| What | How it comes along |
|------|--------------------|
| Automations, their run logs and trash, reminders | Into the owner's folder. One-time automations whose time has passed stay switched off, overdue reminders are marked as missed: see [AUTOMATIONS.md](../platform/AUTOMATIONS.md#automations-from-before-the-first-account) |
| Calendar | Into the owner's `calendar.db`. A change that was waiting for Google or Microsoft is not sent by itself and not overwritten at the next sync: it stays in VAF as `push_failed`, also when the provider never had the event, and goes out when that event is edited again. An edit that moved the event arms its reminder again. When both calendars have an event of the provider it is there once. A deletion that was waiting is dropped |
| Mail | The whole store when the owner has none with an account. Otherwise, for every mail account both have, the cases, the ids of sent mail and the unsent mails, and the earlier file stays beside as `mail.db.before-account-...`. Either way a mail that was waiting to leave is marked as failed with its text and a draft stays a draft; nothing leaves by itself. Unsent mails of an account the present store does not have stay in the earlier file, and one notification lists recipient and subject (ten at most, then how many more). Changes to the mailbox that were waiting (read, moved) are not sent: with the whole store they are undone, and the next sync shows what the provider has. The agent answers no mail that was in the store or at the mail server before the takeover (`inbound_cursor`, `inbound_from_ts`: the moment the server received it, the mail's own date only where the server names none), although the cases came along |
| Open questions and suggestions of thinking runs, sign-ins of MCP servers, messaging addresses, sub-agent ledgers, handoff bundles, browser sessions, skills, custom tools, agent rooms, paired devices, voice profiles, the scope in the settings | The entry or file gets the owner's scope. What both sides have stays as the present owner has it |
| Notes and to-dos | Merged on first use, see "Automation planner" below |
| Sandbox environments | Stay, and are found under the earlier scope as well, while `claimable_owner_scopes` answers it |
| Files in `VAF_Projects/<first 8 digits of the scope>` | Stay, because chats hold absolute paths into it. Chats and rooms find them there |
| Memories and their chunks (PostgreSQL) | One transaction in the background through the owner connection (`rag.reown_memories`), because the application's role cannot change a row's account. When the database does not answer, the next start does it |
| SSH, FTP, notifications, spending, autosuggest, thinking notes | Nothing to do: the owner's entries there have a key of their own |

Each step makes the new place complete before it lets go of the old one and finds its own work when it is repeated, so a start that was cut off loses nothing, and a start with nothing left to do writes nothing. `owner_data.CLAIMS` has an answer for every store of `data_stores.py` that holds an account's entries; `tests/test_owner_claim.py` compares the two lists, so a new store without an answer fails.

Named boundaries: in an agent room the owner joins under a new handle, because the old one stands in signed records; the personal browser asks for its sign-ins again; a voice confirmation that was waiting is asked again. When a device was paired again since, the chat of the Veyllo App is the new one, and the earlier one is an ordinary chat in the list. The stamps in the subject and the Message-ID of earlier mails are made from the scope and prove nothing any more; a reply still finds its case by the ids of the sent mails. What lies under the name `admin` without a record that the owner was called that counts as the owner's while no account has the name and no deletion of one is unfinished; the WhatsApp login there is not taken over and WhatsApp is linked again. The notification list keeps two days, and a notification that was not written before VAF was ended is not written later; the terminal app shows the same text below the conversation at the start that brought something along. Writers of reminders, requests, suggestions, automations, devices, rooms and settings wait for the claim, in other processes too. The lists of messaging addresses, skills and custom tools are locked in one process only, and a program that still has the earlier calendar or mail file open can write into it after the last look at it: an entry made in those milliseconds of the one start that finds something is lost.

### Web UI session isolation

Chat sessions in the Web UI are isolated by `user_scope_id`:

- **Session list:** `SessionManager.list_ui(limit, user_scope_id=...)` is called with the connection's user scope (from `manager.get_connection_user(websocket)`): the account's rooms, then its conversations (`list_conversations`). Users only see sessions whose `metadata.user_scope_id` is theirs; a no-scope (legacy) session is the machine owner's (`is_session_owner`) and listed for the machine owner's scope only, so the list and the ownership gate agree: the gate treats a no-scope session as admin-only when acting on it (subscribe/chat/delete/rename/hide/edit), and a tenant's sidebar no longer shows a chat it could not open. A second admin account (role `admin`, its own scope) can open a no-scope session at the gate but does not see it in its sidebar, as it does not see other accounts' chats there: the list is per scope, the gate's admin pass is not. A list asked with no scope is the machine owner's, never every account's. The same rule decides which chat an embedder's `vaf.Agent(session=...)` and `Agent.load_session_context` accept under a `user_scope`. Scope-less sessions CAN occur on disk: an automation delivering to a messenger contact before that user ever wrote inbound used to create the channel session without a scope (an audit finding). The outbound-first creators, `_record_outbound` in `messaging_connections.py`, `send_discord.py` and `send_telegram.py`, now stamp the owner scope at creation, matching the inbound lane; so do the document tools (`document_viewer`, `cloud_storage` `show_in_viewer`) when they open a document into a chat that has no file yet, and the web's first message into a fresh chat that carries side context, which writes the file before the runner sees the turn. Each of them creates the chat through `SessionManager.load_or_new(session_id, user_scope_id=...)`, whose owner is a required keyword (the send tools and `_record_outbound` through `append_background_message`, which uses it), and `tests/test_chat_creation_names_its_owner.py` scans `vaf/` and refuses a site that builds a chat by name (`Session(...)`, or `Session.from_dict(...)` outside the store) instead of going through `load_or_new` or `new`, and a `new` or `load_or_new` that does not name the owner (a construction reached through `getattr` or `importlib` is its named boundary). A chat without an owner is then the machine owner's own, which is what the boot claim (`claim_unscoped`) assumes. Sessions created before that fix stay admin-only under this gate.
- **The claim at the start (`claim_unscoped`):** gives the machine owner their chats without an owner and those under an earlier owner scope (`config.claimable_owner_scopes`), and no other. Every earlier scope, the placeholder included, counts only while the account directory answers, knows the owner and has no account with that scope, and never once an account with it was deleted (`ended_accounts.json`; while that record cannot be read, nothing counts); the placeholder also never once `local_admin_former` says an account had it. In doubt the chats keep their owner until the next start, and the log says so. The three keys the answer rests on (`local_admin_scope_id`, `local_admin_username`, `local_admin_former`) leave every settings save (`Config.ROUTE_OWNED_KEYS`): a page sends its old copy of them back, and with it one account's chats went to another administrator. Owners are compared exactly, and with settings that cannot be read nothing is claimed. Two processes that start together take turns (`owner_claim.lock`), and a link inside the archive is not followed. An archived chat lies in the archive of the owner its record names, whoever archived it, and a deleted one among that owner's [deleted chats](../memory/SESSION_MANAGEMENT.md#deleted-chats), which are claimed with the others. Every function and route for deleted chats takes the account from the sign-in and reads the owner inside the file again. Nobody, an administrator included, sees, brings back or removes another account's. Of chats that could not be read when they were deleted, and so name nobody, an administrator learns the number and can remove all of them at once, nothing else. Details in [SESSION_MANAGEMENT.md](../memory/SESSION_MANAGEMENT.md). The owner's other data follows the same answer, see [What the owner has under an earlier scope](#what-the-owner-has-under-an-earlier-scope).
- **Session-command ownership:** A single shared ownership gate runs before the first side effect of every Web UI session command - chat (before subscribing to the session stream), load, delete, rename, hide, and artifact edit. The session's `metadata.user_scope_id` must match the current user, or the connection must be admin (connection role `admin` or the local-admin scope). A session with no recorded `user_scope_id` is treated as admin-only for these commands. One exception for `delete_session`: a chat whose first turn still runs has no file yet, and it belongs to the account when every turn of it, running or waiting, is that account's. On denial the server logs and replies with `{"type":"error","message":"Access denied"}` and keeps the connection open. The refusal names no cause, and must not: another account's chat, a chat whose file cannot be read and an id the caller may not claim answer alike, because a different answer for each would let an account test which channel chats (`telegram_<id>`, `whatsapp_<user>_<jid>`) and which other accounts' default chats exist. The document panel's `sidebar_documents_denied` follows the same rule (`access_denied` for every gate refusal) and names a cause (`unreadable`, `not_owned`) only after the gate let the caller through, for an id it may claim or a chat it may open, where the cause tells it nothing about anyone else's chats. **`delete_session` and `hide_session` have a second refusal that is not a denial**, reached only AFTER the gate has passed: without `confirmed`, a chat the record says is not empty (`is_untouched` in `vaf/core/session.py`) is not removed but answered with `session_delete_result` / `needsConfirm`, so the browser has to show its dialog first. It is a data-loss guard rather than an isolation one, and it never reports anything about a session the caller does not own, because the gate has already refused those.
- **What may name a session (`check_session_id`, `session_access_allowed` in `vaf/core/session.py`):** an id is the name of the session file, so one that is not a single plain entry (a path separator, `.` or `..`, a leading dot, a control character, a drive prefix such as `D:x`, surrounding spaces, more than 250 bytes, the file-name limit minus `.json`) is refused by the gate for everyone, the admin included, and by every read and write of the store, so `../escape` never reaches a file outside it. It is refused, not rewritten: a rewritten id names another chat. For an id that has no file yet, a non-admin passes only with an id the server hands out, a minted `<colour><6 digits>` or their own default chat; the first message would otherwise create a free id with the caller's scope and keep it, so `telegram_<id>` before that chat's first message, another account's default chat or a variant of an existing chat's id could be claimed. The admin keeps every missing id. A chat claimed that way before this rule stays with whoever holds its file, and reaches only its own working memory (see the agent context store below). Named boundary: account names are free text, so an account named with `/`, `\` or a tab gets WhatsApp chat ids the rule refuses, and one named with `:` gets ids that name an NTFS alternate data stream on Windows; that takes a username grammar, not a wider id rule.
- **Owner re-stamp (defense-in-depth):** When a queued chat is processed, the runner stamps `user_scope_id` onto the session only if the session has none yet; it never relabels an already-owned session, so a queued chat cannot take over another user's session behind the gate.
- **Default session:** When no session is selected, the fallback session ID is per-user (`web-default-<scope>`, built by `default_session_id` in `vaf/core/session.py`), not a shared global ID.

**Which session is a run for.** Three answers, and they are deliberately different:

- **A named session.** A chat turn or a channel turn declares it (`set_current_session_id`) before
  it dispatches anything, and everything it touches resolves to that one.
- **Nobody.** A scheduled automation has no browser tab behind it and says so, by declaring `None`.
  That is a real answer, not a missing one: it means the run addresses no session, so it has no live
  view and no Stop button - correct for something nobody is watching. Before this was explicit, such
  a run inherited whatever a live chat turn had left in the process and wrote its deliverable into
  that tenant's workspace, notified their browser and persisted the path into their session record.
- **Not yet told.** Only a spawned child is in this state, and only until it bootstraps: it reads
  `VAF_SESSION_ID` from the environment its parent built for it and declares it into its own
  context. In the parent, "not told" resolves to nothing.

**The per-user file jail is not a backstop for a misplaced write.** It is consulted only from inside
`is_safe_path`, and `document_writer`, `document_agent`, `research_agent` and `python_sandbox` call
that zero times - they write with a raw `open()` or a container copy into a directory they resolved
themselves. `filesystem.py` calls it fourteen times, which is why `write_file` IS covered. So a
wrong session id upstream is not caught downstream: the directory decision is the boundary.
- **Broadcasting:** Updates are sent only to connections subscribed to that session (`broadcast_to_session`); session list refreshes are sent only to that user's connections (`broadcast_to_user`). See [SESSION_MANAGEMENT.md](../memory/SESSION_MANAGEMENT.md).
- **Events that name neither chat, room nor account:** only what describes the machine all accounts share may go to every connection: `model_state`, `stats` without a chat, the two frames of a model download, `maintenance_progress` and `tts_state` (the loudspeaker of the host). `WebInterfaceManager.broadcast` sends the types of that one list (`_EVERY_CONNECTION`) and drops and logs every other, whoever calls it, the two internal endpoints included; a new type is closed until it is listed. `stats` that name an account alone go to that account's connections. A new connection is sent the last `stats` that belong to no chat, no room and no account, and no turn's status. So a background run without a chat shows its steps to nobody. A held draft's signal (`outbound_held`), which carries no text, goes to the connections of its account, and a chat's unread mark (`session_unread`) to those of the stored chat's owner. Guard: `tests/test_agent_events_web_sink.py`, which walks the whole wire contract, and the audience fuzz in `tests/test_user_signals_fuzz.py`, with sockets of two accounts.
- **The output of a workflow:** while a workflow runs in the server process, its mirror (`vaf/core/web_ticker.py`) replaces the process's stdout, through which every chat's prints pass. It forwards only what its own run printed (a context variable the step threads carry); the log keeps the rest. Guard: `tests/test_workflow_ticker_filter.py`.
- **The tool list (`tools_list`):** built per connection by one function (`_tools_list_for` in `web_server.py`), without the custom tools shared with others and what the account may not run, and on a thread, because the account's permissions are read from the database and the event loop must not wait for it. While they cannot be read the account gets an empty list, and the right one follows by itself. No list is kept or sent to all. Guard: `tests/test_tool_list_respects_account.py`.
- **Narration lines (`new_log`):** VAF's status lines (the router, the context, the runner's steps, a tool's progress) are events of the port (`vaf/core/narration.py`), stamped with the producing tool call's agent or with the chat, account and room the publishing thread declared, and masked like every event, so a credential typed into a message shows as `[redacted]` in them. The person's own input is never a narration line, because it is published before the turn holds its credentials for masking: the classic terminal echoes a spoken or argument message with `UI.echo`, which prints and publishes nothing. The web listener sends a line to its chat, else to its room's proven tenant, else to its account, else to nobody: never to every connection. The server keeps no copy: the first frame of a new connection (`state_full`) used to carry the last 1000 lines of every account, a measured leak (a line of one account's chat, typed input included, reached a socket of another account at connect), and carries none now.
- **The live record of a chat (`vaf/harness/live_view.py`):** every event a chat emits is also recorded per session, so a chat opened again shows what its running turn and workers did meanwhile (the `live_replay` frame, [WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md)). It is keyed by session id alone, never read for prompt content, and read only by `load_session` AFTER the ownership gate above and by the connect-time auto-load of the connection's own newest chat, so a replay reaches the people the live events reached and nobody else. A second account that asks for the chat by id gets `Access denied` and neither the transcript nor the replay (pinned in `tests/test_live_view_server.py`).
- **What the browser keeps of a chat, and where.** The per-chat copy of the messages the page shows on a switch and the per-chat composer drafts live in the page's memory and are gone with the tab. The workflow panel (its steps and console lines) is kept in the tab's `sessionStorage` (`vaf-workflow-state`, `web/components/workflows/stores/workflowStore.ts`) so a reload of the tab finds it; it is cleared at sign-out, when the app finds its session ended, whenever the sign-in page opens (a session that ran out reaches it through the page gate, past the app's own clearing), and right before the page reloads for another account (`forgetWorkflowState`). A tab whose socket reconnects as another account reloads before it applies anything of that connection: the socket's first frame (`auth_state`) names the connection's account, and the page compares it with the account of its first connect (`web/lib/socketAccount.ts`); it hides the screen at once, clears that stored panel (a reload keeps `sessionStorage`), and the reload drops every in-memory copy. When the page load's first socket closed before its `auth_state`, a later socket has nothing to compare with and reloads the page once (a `sessionStorage` mark keeps it from repeating; an adopted account clears it). No other key the page stores holds account content: the rest are interface preferences (theme, language, cursor, dock width, currency, voice gate), "seen" marks and timestamps, and the update and first-run progress. Older versions wrote up to 4 MB of chat messages to `localStorage` (`vaf_session_cache_v1`), keyed by chat id alone and never cleared at logout, so a second account on a shared browser could see the first one's cached transcript of a scopeless chat before the server refused it; the page now removes that key on its first load (`purgeLegacySessionCache` in `web/lib/sessionCache.ts`).
- **Agent context store:** Each chat's working memory - intent, plan, tasks, notes, and team state - is stored per session under `~/.vaf/main/sessions/<folder>/`, and no two session ids share a folder, so it is isolated between chats (and therefore between users). The folder is the id itself when the id is a plain name (only `A-Z a-z 0-9 _ . -`, no `..`, a letter or digit first and last, at most 128 characters), otherwise `_` plus 40 hex digits of the id's SHA-256 (`MainPersistenceManager._safe_session_dir`). The earlier mapping trimmed and rewrote characters, so `red654321.` and `red654321` shared one folder while the ownership gate read them as two chats: an account that held the variant read and wrote the other account's goal, plan, tasks and notes. Two server-minted WhatsApp ids folded the same way (accounts named `anna m` and `anna_m` writing to one contact). Every id the old mapping kept unchanged keeps its folder; a chat whose id it folded starts with an empty working memory once, and the old shared folder ages out with the collector's sweep. An agent room's turn has a store of its own per room and account (`<room_id>.<peer_id>`), declared for its tools too, in a folder apart from the chats' (`~/.vaf/main/conversations/`): a web chat names its own id and a room's key is visible to its members, so a store under the chats' folder could be opened as a chat by another account. A note written in a room turn never lands in a chat's store or in the store of a lane without a chat, and no chat id reaches the room's. Such a lane (an automation, a one-shot prompt, an application's agent without a stored chat) has a store per account and per folder VAF was started in (`~/.vaf/main/folders/`): the service runs the automations of every account from one folder, and each account's runs read and write only that account's notes. The account is the scope the turn is bound to (`Agent._keep_store_with_account`), and for the store tools the `user_scope_id` the dispatcher assigns, never a value the model wrote. An application that names no account has the folder's store without one, which no account's run opens. The context manager's state (the compressed summary, key decisions, goal, and the files and errors noted) is per chat too, although one agent and its one manager serve every chat of a runner worker: `load_session_context` clears it before the chat's own saved state is restored, so a chat without one, a contact's first message on a channel included, starts empty. It used to keep the previous chat's state, which then went to the model with every message of the new chat and was saved as that chat's own, across accounts; the start-up sweep drops such stored copies once (any context state identical in two or more chats). See [SESSION_MANAGEMENT.md](../memory/SESSION_MANAGEMENT.md) and [CONTEXT_GLUE.md](../memory/CONTEXT_GLUE.md).

## 3. Cache Isolation (Redis)

All Redis cache keys include the user scope to prevent cross-user cache poisoning:

```python
# In vaf/memory/cache.py
scope_key = user_scope_id or "global"
key = f"{CacheKeys.MEMORY_GRAPH}{scope_key}:{limit}"
```

This applies to:
- Memory graph cache
- RAG query cache
- Embedding cache

Without this, User A could receive cached search results or graph data that was generated for User B.

The graph key carries no chat dimension: a chat namespace is part of the owner's graph, so emptying one (`DELETE /api/memory/chat/{chat_key}`) invalidates the graph cache the same way a single delete does, and the node is gone on the next fetch.

### The local model server's prompt cache (named boundary)

The one local model server is shared by every account of the installation, and so is its
prompt cache: llama.cpp keeps a prompt cache (`--cache-ram`) and per-slot KV state, and the
vLLM engine an automatic prefix cache ([VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)). A request
whose prompt starts like an earlier one reuses that prefix's KV cache, whoever sent it. No
text of another account is returned from it; what can leak is timing: a prefix seen before
answers its first token sooner. VAF sends no per-account cache key (vLLM's `cache_salt`;
llama.cpp has none) and keeps the server on 127.0.0.1, reached by the accounts of one
installation over the local or VPN network only. An API provider's prompt cache is that
provider's.

## 4. Database-Level Security (PostgreSQL RLS)

PostgreSQL Row-Level Security (RLS) is enabled and forced on the `memories` table.

**Status (important):** on a default install the application data connection (`memory_db_url`) still runs as the table **owner role `vaf` (superuser), which bypasses RLS** (`config.py`; `database.py` notes both DSNs are the owner role until the cutover). So today the application-layer scope filter (Section 2, also fail-closed) is the active enforcement; the RLS policy below is created and fail-closed by design but only becomes the enforced **second** line after the **cutover**: set `memory_db_url` to a non-superuser role (`vaf_app`, `NOSUPERUSER`, `NOBYPASSRLS`) and `memory_db_owner_url` to the owner DSN. The owner connection is used for DDL, migrations, global maintenance, and one admin-gated aggregate lane: `get_admin_isolation_metrics()` (`vaf/memory/database.py`) runs on it to serve `GET /api/security/overview` with cross-scope metadata only (per-scope memory/chunk counts and sizes, never memory content); that lane bypasses RLS by nature and must never be exposed on a per-user route. The policy is fail-closed:

```sql
ALTER TABLE memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE memories FORCE  ROW LEVEL SECURITY;

CREATE POLICY user_isolation_memories ON memories
    USING      (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid)
    WITH CHECK (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid);
```

### How it works

1. Before each database transaction, the application sets a transaction-scoped variable:
   ```python
   await session.execute(
       text("SELECT set_config('app.current_user_scope_id', :scope, true)"),
       {"scope": str(user_scope_id)}
   )
   ```
   `set_config(..., true)` is the transaction-scoped form of `SET LOCAL`. It is used instead of a literal `SET LOCAL app.current_user_scope_id = :scope` because asyncpg rejects bind parameters in a literal `SET LOCAL` statement.
2. The RLS policy checks this variable against each row's `user_scope_id`.
3. A row is visible or writable only when its `user_scope_id` equals the per-transaction GUC. With a concrete scope set, other users' rows are invisible even if application-level filtering has a bug. With no scope set the GUC is empty, so the policy matches no rows and an unscoped transaction sees and writes nothing (fail-closed); a row whose `user_scope_id` is NULL is not blanket-visible. After the cutover (see the status note above), when the data connection runs as the non-superuser `vaf_app` role, the database enforces this independently of the application filter; until then the owner role bypasses the policy and the fail-closed application filter is the enforcement.

### Policy logic

| `app.current_user_scope_id` | Row `user_scope_id` | Visible / writable? |
|------------------------------|---------------------|----------|
| Not set / empty              | Any                 | **No** (unscoped session is denied all rows) |
| Set to UUID                  | NULL                | **No** (a NULL-scope row is not blanket-visible) |
| Set to UUID                  | Same UUID           | Yes |
| Set to UUID                  | Different UUID      | **No** |

**Important**: The GUC is set with `set_config(..., true)` (transaction-scoped) on every memory data path - `get_db(user_scope_id=...)` threads the scope through all callers - so it is scoped to the current transaction and never leaks between concurrent requests sharing the connection pool. After the cutover to the non-superuser `vaf_app` role, an unscoped transaction is denied at the database, not merely filtered in the application; before it, the fail-closed application filter is what denies the unscoped transaction.

**Note**: the RLS policy is fail-closed by design - a row is visible or writable only when its `user_scope_id` exactly equals the per-transaction GUC; an unset or empty GUC matches nothing (an unscoped transaction sees and writes zero rows), and a row with `user_scope_id IS NULL` is not blanket-visible; RLS is `ENABLE`d and `FORCE`d on `memories`. **But on a default install the application data connection is still the owner role `vaf` (superuser), which bypasses RLS**, so today the fail-closed application-layer scope filter (Section 2) is the active line of defense and the RLS policy is a genuine second line only after the cutover switches `memory_db_url` to the non-superuser `vaf_app` role. Until then, do not rely on RLS as an independent backstop.

## 5. Filesystem Isolation

### Scope-based paths (preferred)

User-scoped data stores use UUID-based directories. This is the preferred path for all data isolation:

```
<data_dir>/scopes/<user_scope_id>/     # data_dir = Platform.data_dir(): ~/.local/share/vaf on Linux, see PLATFORM docs
├── email_sync.db              # Synced email messages, legacy store (SQLite)
├── mail.db                    # Synced email messages, v2 mail store (SQLite; MailStore, see EMAIL_CLIENT.md)
├── calendar.db                # The user's calendar (SQLite; CalendarStore, see CALENDAR_INTEGRATION.md): events,
│                              # the per-account sync state, the push target and default reminder
├── contacts.json              # User's contact list: per contact the channels, personal file, status, company, role, tags,
│                              # source and created_at, dated notes, events and channel links. The contact timeline and
│                              # key figures read only this same user's message and mail stores, keyed by the same scope
├── channel_messages.db        # Message history of the messaging channels (SQLite); whatsapp_messages.db is the legacy
│                              # file name, migrated into channel_messages.db once on first open
└── ...
```

The local admin's data remains at the legacy root paths (`<data_dir>/email_sync.db`, `<data_dir>/contacts.json`, `<data_dir>/channel_messages.db`) since `local_admin_scope_id` maps to the global location. The two newer stores do not follow that rule: `mail.db` and `calendar.db` give the local admin a scope directory like everyone else (`MailStore`, `CalendarStore`), so a store is always keyed by an explicit scope and fails closed without one; the calendar's sync supervisor collects accounts per scope from `email_config` and `email_config_by_scope`, never from the legacy `email_config_by_user` lane. That root file is a read candidate for the local admin ONLY: `contacts_store._contacts_path_candidates` walks a caller's own scope and username paths and appends `data_dir/contacts.json` only when the caller is the local admin (by scope when a scope is given, by username otherwise). A tenant with no or an empty contacts file therefore reads an empty book; it never falls through to the admin's, and no write copies the admin's book into the tenant's path. The bulk routes ignore ids outside the caller's own file for the same reason. The WhatsApp bridge's inbound allow list follows the same rule: `_get_allowed_phones_for_user` reads the caller's scope and legacy username file and never adds the admin's scope on top (it did, so the admin's Front Office contacts could write to every user's agent number), and the reply gate resolves a missing scope from the account name rather than defaulting to the admin's.

### User workspace (legacy)

Each user also has a username-based directory tree. This is the legacy layout, preserved for backward compatibility. New features should prefer scope-based paths above.

Because this tree is keyed by the **username** string, a background run must bind the user's **real** account username. Thinking Mode and scheduled Automations resolve the username by `user_scope_id` from the account directory (`set_account_directory_resolver`; VAF registers its `local_users` table), and fall back to a synthetic `scope_<account key>` on an unknown scope - **never** the literal `"admin"`. A directory name is taken only when no other account could have it (`config.account_name_for_scope`): one entry name that opens only itself on Linux, Windows and macOS (`path_jail.portable_entry_name`: no `owner/`, `./owner` or `..`, no trailing dot, which Windows drops, only the composed Unicode form, which macOS compares, no format characters such as a zero-width space, no Windows device name such as `CON` or `COM1.txt`, not the shape of a Windows 8.3 short name such as `ALEXAN~1`, which opens the long-named folder, and at most 255 UTF-8 bytes), not `"admin"` or the machine owner's name (`is_local_admin_name`, and `path_jail.portable_name_key`), not starting with `scope_` (the synthetic names), and carried by exactly one scope in the directory, compared by `portable_name_key` (NFC, casefolded, NFC again), so two accounts never get names that one of these file systems opens as one `users/<name>` folder. Anything else, including an error while checking, gives the synthetic name. A new account's name follows these rules from the start (`account_names.check_account_name`, section 6), so they decide here for rows created before that check and for a directory of an embedder that does not ask it. The Front Office profile and the contacts saved by name (`front_office_profile`, `contacts_store`) were once kept under the name reduced to letters, digits, `_` and `-`; an account reads such an older file only while no other name has that form (`account_names.readable_folder`), and writes into the folder of its own name. Default-ignorable characters that are not format characters (U+034F, the Hangul fillers, the variation selectors) are kept here, for accounts that have such a name already: they make two names look alike in a display, but each such name is a folder of its own. A new name with one is refused. Handing a non-admin run the username `"admin"` would make `get_user_workspace("admin")` read `~/.vaf/users/admin/user_identity.json` and inject the admin's personal identity/profile (name, preferences, dos/don'ts, timezone) into that user's system prompt and RAG query seed - exposing the admin's data to that user, even though the memory database itself stays correctly scope-isolated.

```
~/.vaf/users/<username>/       # Config.APP_DIR (vaf/auth/user_workspace.py)
├── user_identity.json         # Personal preferences
├── identity.json              # Agent persona config
├── soul.md                    # The agent's character for this person
├── logs/
├── whatsapp/                  # The linked WhatsApp login (vaf/core/whatsapp_auth.py)
└── whatsapp_avatars/          # Contact pictures, rebuilt on demand
```

The other per-person stores are not in this tree. Automations are keyed by scope, not by
name: `~/.vaf/automations/<user_scope_id>/`, one `.json` per task. The Telegram and Discord
bot logins are in the data keyring, the mail, cloud and GitHub sign-ins in the OS keyring or
the encrypted `*.enc` files in `<data_dir>`. And `<data_dir>/users/<username>/` is a second,
older tree with the same name: the legacy per-name contacts, message and mail databases.

A one-time migration script (`scripts/migrate_users_to_scopes.py`) copies data from `users/<username>/` to `scopes/<user_scope_id>/`. The old directories are preserved for verification and can be removed manually.

### Generated projects (`vaf/tools/coder.py`)

When the Coding Agent creates a new project (website, script, document, etc.), it writes to a user- and chat-scoped subdirectory inside the `VAF_Projects` root:

```
~/Documents/VAF_Projects/
├── <user_scope_id[:8]>/         # per-user subdirectory (authenticated users)
│   └── <session_id>/            # per-chat subdirectory (e.g. green123456)
│       ├── My Website/          # project created in this chat
│       └── Game Space Shooter/
└── Demo Website/                # legacy path (local/admin, no session context)
```

- **Authenticated users** (`user_scope_id` present in session metadata): projects are placed under `VAF_Projects/<first-8-chars-of-uuid>/<session_id>/` (both levels below).
- **Per-chat isolation:** with a session id, each chat gets its own folder, so projects from different chats never mix. The workflow engine builds its project paths the same way.
- **All file-creating sub-agents use the chat folder:** `chat_output_dir` / `resolve_agent_output_dir` (`vaf/core/session.py`, over `get_session_workspace_dir`) is the shared resolver - the document writer and document agent (previously `VAF_Documents/`), the research agent (previously `VAF_Research/`) and the WebUI workspace browser all resolve through it. Without session context the agents fall back to their legacy directories. A chat's folder is used and made only where its name says: with a link in the place of the account's or the chat's folder nothing is saved or made there, an administrator's run included, and every tool answers that this chat has no folder to save into and what to do, instead of saving into the legacy directory. One exception: where the account's folder is no place to make one, a chat that still has its flat folder from before the per-account level saves there; where a folder below the account's exists or can be made, that one is used. `write_file` answers the same for a relative path and still takes an absolute one.
- **Local/admin mode** (no `user_scope_id`): projects go into `VAF_Projects/` (with the `<session_id>/` level when a session id is available).
- **Workflow runs** get one folder per run in the same place (`VAF_Projects/<uid[:8]>/<session_id>/<workflow name>/`). A `workflow_project_path` handed in through a workflow's variables is accepted only below the run's own `VAF_Projects/<uid[:8]>/` (decided by `vaf.contained_path` on resolved paths, so a link inside that folder does not count); anything else, another account's folder included, gets a fresh folder. The run's folder, and one handed in, must lie where its name says (`folder_where_it_lies`, `chat_folder_for_write`), an administrator's run included: with a link in the place of the account's or the chat's folder the run has no project folder, and none is made, and a step of such a run that names a new file by a relative path (`write_file`, `move_file`, `send_to_user`) is refused with the reason; a folder handed in through a link gets a fresh one. `VAF_Projects` itself may be a link. The folder is bash's workspace in a workflow and the folder the temporary-file cleanup walks. A step may not name `workflow_project_path` as its output (refused before the run), the cleanup reads the folder the engine decided (`WorkflowResult.project_path`), never the outputs a step writes, and it refuses any folder outside the caller's own `VAF_Projects/<uid[:8]>/`. NAMED BOUNDARY: a run with no scope at all (the local single-user owner, no session scope and no `user_scope_id`) is bounded by `VAF_Projects/` as a whole, both for an accepted folder and for the cleanup; that owner reaches the whole area with every other tool too.
- **The chat level, one folder per chat:** `<session_id>` above is `chat_folder_name` (`vaf/core/session.py`), the only place that makes it. An id of up to 32 characters from `A-Z a-z 0-9 _ -` is its own folder name. Any other id (a messenger or mail chat: longer, or with other signs) gets its first 21 plain characters, `-` and 10 hex digits of the id's SHA-256. A chat stored before this rule keeps its folder (the id without the other signs, cut to 32), because its files lie there: the chat record says which rule it has (`folder_rule`), a record that cannot be read counts as an old one, and nothing is moved. Two such old chats of ONE account can share a folder, and the thinking runs of an account have one on purpose. Across accounts none is shared: the folder sits below the account's own, and the flat legacy root `VAF_Projects/<folder>` (from before the account level) is searched only for a chat without a recorded scope, or for one with a scope when `<folder>` is the id itself, so an id such as `red654321.` never reaches the legacy folder of `red654321`. An id that cannot name a session has no workspace at all. A legacy folder records no owner: an account that starts a chat under exactly the id of a deleted chat whose legacy folder still holds files reaches it (it would have to know that id; a fresh installation has no legacy folders).
- **The account level, one folder per account:** `<uid[:8]>` in this document is `account_names.account_key(scope)`: the first 8 characters of the account's id when the account holds them, otherwise all 32 hex digits. Ids whose first characters are not random (UUIDs of version 1, 6 or 7, or an application's own) can begin alike, so `<data_dir>/account_folders.json` records which account holds which 8 characters. They are given once: to the one account whose chats or stored data show that it has used them, else to whoever asks first. Chats weigh most: what they say counts also while the account directory cannot be read, and for a random id as well. A chat started by an account that does not have the short name says so in its metadata (`account_folder`: `undecided` or `whole id`) and is no evidence that the account has used it. Where several accounts have used the same ones they belong to nobody: the folder stays as it is, only an administrator opens it, the log names it, and each of these accounts gets a folder of its own. Nothing is moved or renamed. A lost or damaged file is built again from the stored chats, the accounts and the stores kept by scope. While whose folder it is cannot be said (the accounts or a chat cannot be read, and the id is not random) the account has no project folder and is told so; it never gets another one's. A random id (UUID version 4) has the short name meanwhile, for the first account that asks and without a record, unless something readable names another account that begins like it. Its default chat and learning records take the whole id for their name then, and its `scope_...` folder does when none lies under the short name (otherwise the tool that asked for it is not run); they keep those names afterwards, and only a project folder under the whole id counts as a decision. The server looks this up once while it starts; without a server it happens at the first use. Every folder, default chat (`web-default-...`), synthetic name (`scope_...`) and learning record of an account is named by this key, and ending an account removes its folder under either name. No other line under `vaf/` may cut an id to make a name, and no other line may make a chat's folder name: `tests/test_one_folder_rule.py` reads the syntax tree for both.

The prefix is derived from `session.metadata["user_scope_id"]` at project creation time. Existing projects are never moved; only newly created directories use the prefix.

**Unsafe-directory guard:** `is_unsafe_project_dir()` (`vaf/core/workspace_guard.py`) rejects the user's home directory itself, the standard user directories (Documents, Desktop, ...), VAF's own state (`~/.vaf`, the data and the config directory, `vaf.is_vaf_state`) together with every folder that contains part of it, the home directory's configuration (its dot entries such as `~/.config` and `~/.local`, a set `$XDG_CONFIG_HOME`/`$XDG_DATA_HOME`, `%APPDATA%`, `%LOCALAPPDATA%`, `~/Library/LaunchAgents`, the PowerShell profile folders; `vaf.is_host_config`) together with every folder that contains part of it, the folder set as VAF's web interface ([SANDBOXING.md](SANDBOXING.md#the-folder-set-as-the-web-interface)) together with every folder that contains it, and the VAF program tree as agent work directories - for the CWD heuristic, explicit `project_path` arguments, paths extracted from task text and `git init`. Unsafe paths fall back to the `VAF_Projects` flow. When a passed or extracted path names a FILE (existing file, or a nonexistent path with a known file extension), the coder first splits it into directory + target-file hint (`_split_explicit_path`) and the guard judges the DIRECTORY part - so "create `~/report.html`" falls back to `VAF_Projects` (home itself is unsafe) while keeping `report.html` as the deliverable name. `git init` additionally refuses any path that is not an existing directory.

**Workspace window endpoints:** `GET /api/session/workspace`, `POST /api/session/workspace/upload`, `POST /api/session/workspace/mkdir` and the workspace file-delete endpoint (`vaf/harness/web_server.py`, all via `_resolve_session_workspace`) ask the one session ownership rule, `session_access_allowed` in `vaf/core/session.py` (the rule the WebSocket gate `_ws_session_owner_ok` asks), handed the session they loaded: the session's `metadata.user_scope_id` must match the requesting user, and a session with NO recorded scope is **admin-only** (legacy/pre-isolation sessions belong to the local admin, they are never open to every authenticated user), otherwise 403. Admin is detected role-aware via `is_admin_identity` (role `admin` OR the local-admin scope). An earlier version treated scopeless sessions as owned by everyone here; that hole is closed, and `/api/image/describe`'s session check asks the same rule. Both used to compare the two scopes as text by hand, without the rule's clause that the caller's scope is not empty, so a caller without a scope matched a chat recorded under `""` (or under the text `None`). For these two routes the caller's scope is always filled in (an HTTP caller without one is answered as the local admin), so that clause changed nothing for them; the rule now decides for them. One answer did change, deliberately: a chat file whose recorded id differs from its file name (copied or renamed by hand, or written without an id) is refused for every caller, the admin included, because it loads as a chat of that other id and saving it would write there; VAF itself writes every chat under its own id. `GET /api/file` additionally refuses downloads from another user's `VAF_Projects/<uid[:8]>/` subtree (any admin exempt; legacy flat projects unaffected); this check is **fail-closed**: if ownership cannot be verified it denies. Containment inside the workspace is decided by the framework primitive `vaf.contained_path` (`vaf/core/path_jail.py`) on RESOLVED paths, so a symlink planted inside a chat's workspace cannot carry a browse, an upload, a delete or a mkdir to its target; an earlier version compared normalized strings, which accepted exactly that. The workspace's real path is taken once, when the session is resolved, and carried: every lookup below it, every listing, upload, new folder and delete compares with that path and never asks the name again (`_in_workspace`, `_workspace_walk`), and a delete acts in the folder that was judged (`remove_below` in `vaf/core/path_jail.py`). An upload, a new folder and a delete ask one thing more, for an administrator too: the folder must lie where its name says (`_written_where_it_lies`), so where a link stands in the place of the account's or the chat's folder they answer 409, or 404 where that link leads outside the caller's own tree, also while the chat has no folder yet; `VAF_Projects`, Documents and the home folder may be links. A missing folder is made only where its name says, so opening the window behind such a link shows an empty workspace and makes nothing. Deleting a chat removes its empty folder under the same rule (`folder_where_it_lies`, `remove_below`). Deleting a link to something in the same workspace removes the link, never what it leads to; a link that leads out of the workspace is not listed and not deleted (400). Entry names go through `vaf.safe_entry_name`, so a separator, a relative marker, a hidden name or a control character is a 400 rather than an internal error. A `subpath` longer than 4096 characters or an entry name longer than 255 is a 400 before anything resolves (`vaf.is_overlong_path`): no file system opens one, and resolving and comparing it cost time that grows with the square of its length, on the event loop every other request waits for (measured 1.3 s for 32 KB). A folder the OS cannot even look at (a path too long for it once joined to the workspace) is a 404, where it used to escape as a 500.

**Central Data Explorer endpoints:** `GET /api/workspaces`, `GET /api/workspaces/search`, `POST /api/workspaces/rename`, and `POST /api/workspaces/delete` (`vaf/harness/web_server.py`) back the WebUI "all my workspaces" view. They derive the per-user root `VAF_Projects/<uid[:8]>/` solely from the authenticated user's scope (never a client value), so a user can only ever list, rename, or delete their own workspaces, and they return opaque session-id handles rather than absolute paths. While nobody can say which folder that is, they and `GET /api/session/workspace` answer 503 with the reason. The list includes **orphaned** workspaces (folders left behind when a chat is deleted; deleting a chat removes only the session JSON, not the files), detected by comparing the folders with those of the live chats (`chat_folder_name`). Rename is **display-label only**: it writes a `.vaf_workspace.json` label inside the folder (the on-disk folder keeps its name, which the resolver keys on; `sessionId` in these routes is a folder name from the list or a chat's id, never a path) and survives session deletion, so orphans stay renamable. Delete removes the whole folder, boundary-checked to the caller's own root. The four take the root's real path once and work in it the way the workspace window does; a workspace whose name is a link is not deleted (400), and is not listed when it leads out of the root. Where the root itself is a link, rename and delete answer an administrator 409 and any other account 404. Guarded by `tests/test_workspace_folder_carried.py`.

**Error replies carry no host path.** An operating-system error quotes the absolute path it failed on (`[Errno 36] File name too long: '/home/user/.../VAF_Projects/<uid8>/<session>/bbb...'`), so a reply built from `str(e)` told the caller the home folder, the account name and the data folder's layout. Text alone reaches it: a name over 255 characters makes `is_file()`, `mkdir` and `write_bytes` raise exactly that on Linux and macOS (on Windows `open` answers EINVAL, `Invalid argument`), and it reached a remote room member through the shared-folder routes and the global exception handler. Every reply now answers with `vaf.describe_error(e)` (`vaf/core/path_jail.py`): an OS error gives the operating system's words for its errno ("File name too long", "Permission denied"), never a `strerror` its raiser wrote; another library's OSError text (shutil, Pillow, requests) is withheld as "<ClassName> (details in the server log)", or "<ClassName> (HTTP <code>)" for an HTTP error; and the full text goes to the server log. The global handler (`json_exception_handler`) answers an unhandled exception that way and logs its traceback with the request path, never the query (an A2A seat rides it); the file routes (`_allowed_file_path`) and the A2A fetch answer 404 for a path the OS cannot even look at, and an A2A push answers 400 "path is too long for this host" or 500 "could not store the file: <reason>". `tests/test_error_replies_carry_no_path.py` scans `web_server.py`, `vaf/memory/routes.py` and every `vaf/api/*_routes.py`: inside an `except` that can catch an OSError the exception's text (also through an `x = e` alias, `getattr` of a text attribute, or a format string in a variable) may be an argument only of a log call (`log`, `log_*`, `*_log`, `logger.<level>`), of `describe_error` or of a comparison, judged by the nearest call, and is never an argument of an exception that is raised (`raise RuntimeError(e)` reached the global handler, which passed the wrapper's text with the path), and traceback text and `sys.exc_info()` only of a log call or `describe_error`. It fails closed (an exception name it cannot resolve counts as catching an OSError) and has no exemptions. Named boundaries: text that is not an OSError's passes unchanged, because its raiser wrote it, and some raisers write a path. Measured: `Path.relative_to`'s `ValueError` (in route modules it runs only on paths already contained); python-docx's `Document()` and python-pptx's `Presentation()`, whose `PackageNotFoundError` (a file that is not a package) and `ValueError` (a valid package of the wrong type: a workbook or deck renamed to .docx, a template or a macro file saved as .docx, the reverse for .pptx) quote the absolute path they were handed, so every call site opens the package from its bytes (`vaf/core/office_package.py`, at most 100 MB, the largest upload VAF takes) and answers with "not a valid Word file" or "not a valid PowerPoint file" (a workbook goes through `open_workbook` there too, which also caps what the package unpacks to, and answers "not a valid Excel file"): the two conversion routes (`/api/file/as-html`, `/api/file/docx-model`), both upload lanes (the sidebar documents and the chat text, which named the temporary folder, under `C:\Users\<name>` on Windows) and the file tools; VAF's own `PathEscape` from `open_folder`, `open_for_read` and `vaf/core/persistence.py`, which no route calls; and VAF's own exceptions that wrap a caught error's text, of which the two that reach a reply build it with `describe_error`: the first-setup answer (`UserAdminError`, the config file that could not be written) and the admin's backup status (`BackupError`, which names a folder it could not read relative to its store root, such as `projects/ab12cd34/locked`). The guard does not follow, and the scanned modules do not contain: an exception handed whole to a helper that builds the reply (measured: two in scope, neither for an OSError), one saved and read after the handler, an alias made by a walrus, unpacking, a conditional or a container, `str(e or "")`, `str(*[e])`, `attrgetter`, `__cause__` and `__context__`, `sys.exception()`, `print(e, file=buf)`, `json.dumps(default=str)`, a comprehension over the exception, a `TracebackException`, and a call named like a log that also replies (`log_and_reply`); `vaf/api/*_bridge.py` and `vaf/tools/*` give their text to the account's own agent or keep it as internal status, not as a reply; and `verified_download.py` raises an `OSError` naming the folder it could not remove, which `describe_error` passes as VAF's own text, for the machine-level installs an admin runs, which no route replies with.

### Session workspace (`vaf/core/session.py`, `vaf/harness/web_server.py`)

Each chat session has a **stable workspace root** stored in `Session.project_path`. This field is set once (on the first `file_created` event for that session) and never overwritten, giving the session a permanent home directory regardless of how many sub-projects are created later.

- `session.project_path` is only set for paths inside `VAF_Projects/` (temp dirs and one-off outputs are excluded).
- **The anchor is written by ONE shared setter** (`record_created_file`, `vaf/core/session.py`), called by the announcement itself (`vaf.announce_file`, in `vaf/core/agent_events.py`) from the path as written, before the event is masked for its observers: in the announcing process (the server, the terminal), or, for a sub-agent child, by the `/api/workflow/update` endpoint, which writes the `file_record` the child relays (`vaf.core.parent_relay.FILE_RECORD`). A sub-agent child never writes the session itself: it would otherwise be a second, unlocked writer of its parent chat's session file. Only a file that exists on disk anchors (`last_project_path`, `project_path`), and its folder is resolved only then: every announcer writes before it announces, so a path that is not there is not a project. A created file whose own path contains a credential the person typed is stored with its real path, so its chip opens after a reload; the chip shown live is the observer copy, carries the masked path and opens only after that reload. The record holds the chat's append lock (`_append_lock`) for its load and save, the lock the runner's turn-end save holds, so neither overwrites the other. A live view (a coder, research or browser window) without a chat is sent only to a proven room, never to every connection: locally the event's room must prove a tenant, and the server's `/api/subagent/stream` drops a post whose room it cannot prove (a room deleted or unreadable while its child streams) when it carries no session either, for every type. The relaying listener and that endpoint read the address with one function (`parent_relay.address`), so a chat or room id of spaces is no address at either end. Historically only the HTTP path anchored, so chats whose files were written in-process never got the `[SESSION WORKSPACE]` note; the headless runner additionally derives the workspace deterministically (`get_session_workspace_dir(task.session_id)`) when the anchor is missing but the folder exists.
- **Session-derived prompt content must key on the session id, never a process-global pointer**: a process-global belongs to whichever lane touched it last, and that needs no non-default configuration - the chat worker, thinking and the automation scheduler are all unconditional threads in one process. There is no such pointer any more (`get_current_session_id()` answers per context; `VAF_SESSION_ID` is the process-boundary channel for spawned children only), but the rule stands for anything that would reintroduce one. `build_prompt(session_id=...)` carries the chat's own id for the "this chat's workspace" line, and `document_writer` receives `_session_id` from the tool dispatcher for its output-dir resolution (a fresh chat's prompt once advertised ANOTHER chat's folder and the model saved the deliverable there). The line names the chat's folder even before it exists (`get_session_workspace_dir(..., planned=True)`, the folder `create=True` would make, which it does not create), with wording that does not change when the folder appears: a chat on a lane without the web workspace chip (the CLI, a messenger, the app, a bare `/ws` client) has no folder until its first saved file, and was told only the placeholder `VAF_Projects/<this-chat>/`, so asked for its files the model listed `VAF_Projects` and opened the newest folder, the user's previous chat. The line also says that the other folders under `VAF_Projects` belong to the user's other chats. A messenger chat's session file is written only at the end of its first turn, so on that turn the resolver finds no owner; the prompt then passes the caller's scope as `unsaved_scope_id`, which counts only while the chat has NO record: a recorded chat keeps its recorded owner (or none) and an unreadable record gets no scope, so a caller's scope never moves an existing chat into another account's tree. The dispatcher resolves `write_file`'s workspace by the same rule (`resolve_agent_output_dir(..., unsaved_scope_id=...)` in `_chat_session_plumbing`), so the first turn's write lands in the folder the prompt names: resolved without it, an admin's write made the flat folder, which the prompt's existing-folder-first lookup then named from the second turn on, and a non-admin's write fell outside its jail. Named boundary: eight other writers still resolve their folder without a scope (`document_writer`, `document_agent`, the `python_sandbox` export, `research_agent`, `download_file`, `render_check`, `ssh`, `environments`), so one of them run on an unsaved chat's first turn still makes the flat folder. A prompt built without a chat id keeps the placeholder; every chat turn rebuilds its prompt with its own id.
- `runtime_state["last_project_path"]` continues to track the most recently created or edited project within the session. Unsafe directories (home dir, `~/.vaf`, ...) are never recorded. Neither a stored `last_project_path` nor a stored `project_path` is served or re-injected unless it is a folder the caller may use as a project: the web workspace resolver (`_resolve_session_workspace`, behind the browse, upload, delete and mkdir routes) asks `vaf.project_dir_refusal` for the requesting account and skips a refused record, so the chat falls through to its own folder (with `create`) or to none; the headless runner (`_chat_project_paths`) asks it for the chat's owner, so a refused record becomes no `[ACTIVE PROJECT]`, no turn project folder and no `VAF.md` from it. A record written before the coder asked the account half can name another account's folder; measured, it served that folder to the browse routes and read that account's `VAF.md` into the prompt. The record itself is not rewritten. The same check applies to the legacy flat `VAF_Projects/<session>` folder: for a scoped account that is not an admin it lies outside that account's tree, so it is skipped the way the coder already refuses that folder: such a chat's workspace window shows no folder until its per-account `VAF_Projects/<uid8>/<session>` exists (an upload or mkdir creates it), and the files in the legacy folder stay on disk untouched. Sessions that stored an unsafe path before the guard existed self-heal the same way. Guarded by `tests/test_session_workspace_fallback_jail.py`.
- The agent receives both values as `[SESSION WORKSPACE]` and `[ACTIVE PROJECT]` context lines at the start of each turn (injected by `vaf/core/headless_runner.py`).

### The folder a terminal's message was typed in

A message from a terminal attached to the service names the folder it was typed in
(`workFolder` in the `chat` frame), and the agent works there for that turn
(`vaf/core/work_folder.py`). Any signed-in client can write that field, so it is a claim:

- It counts only from this machine (`binding.is_localhost`, the rule the sign-in uses), and one
  handler writes it into a task (`_chat_fields` in `vaf/harness/web_server.py`).
- The runner judges it for the TASK's account when the turn starts
  (`workspace_guard.claimed_work_folder`): the real path must be an existing folder the
  account's file jail lets it write in (`jail_allows(..., mode="write")`), so a link is judged
  by where it points. The account is asked before the disk, and the refusal is the same
  whether or not the folder exists. An admin reaches every folder, as with an absolute path.
- It opens nothing. The file tools, the coder and the project tools judge each path for the
  account as before; the folder only says what a relative path means.
- Only a message a person typed over the web lane has one, and the turn that reports the end of
  a background command started in such a turn, for which the folder is judged again. A contact's
  message, a messenger chat, a request of the Veyllo App's agent, an agent room and every other
  turn VAF starts itself have none, whatever their task carries, and nothing keeps it after the
  turn (`end_turn`).
- The project's `VAF.md` is read into the prompt only when the account may read the file,
  because the folder can be a room's, which lies below another account's root.

### The service's own folder

An automation, a thinking run and an agent an application builds have no chat folder, so "here"
is the folder the process runs in, and in VAF's service that folder is the machine owner's. What
the prompt of a regular account takes from it:

- The text of a `VAF.md` there: never. The account check of the previous section holds on every
  lane (`Agent._project_context_block`), also for an application's agent with a `user_scope`. The
  machine owner's own runs and an agent that names no account read it.
- Its path and its project root, as the two lines of the `<workspace>` section that every chat's
  prompt has; no name and no text of a file in it. The path opens nothing: the file tools judge
  every path for the account.
- The working memory of an agent without a chat is named after the folder and the account, so
  two accounts in one folder have two (`MainPersistenceManager`).

Guarded by `tests/test_vaf_md_of_the_service_folder.py`.

The texts of files named as `@path` come with the message (`atFiles`). The server opens none of
those paths, and only a file the stored line names reaches the agent.

### Librarian agent (`vaf/tools/librarian.py`, `vaf/tools/filesystem.py`)

The `librarian_agent` reads the local filesystem to answer "find / list / summarize my files" tasks. By default `is_safe_path` (`vaf/tools/filesystem.py`) only blocks the VAF program tree and a few system directories - it is not user-aware - so without an extra guard the librarian - and the main agent's own read tools - could read across every user's `VAF_Projects/<uid[:8]>/` tree and the whole home directory. Before any of that, `is_safe_path` refuses a path longer than 4096 characters (`vaf.is_overlong_path`, `PATH_TOO_LONG_REFUSAL`; every check below resolves or compares it, in time that grows with the square of its length, and no file system opens it), then a network share or a Windows device path as the caller spelled it (`vaf.is_remote_path`, `REMOTE_PATH_REFUSAL`): its own checks resolve the path, and on Windows resolving `\\host\share` opens an SMB connection to that host with the account's NTLM login attempt, from an argument the model wrote and a page or a mail can steer. After those two, a path with a null byte in it is refused as "Invalid path" on every system: no file system opens one. The two tools that touched their path before the screen (`codesearch` resolved it, `download_file` probed a folder) ask it first too, and `tests/test_remote_path_refused.py` refuses any function that screens a path with `is_safe_path` and reaches the disk with that same argument directly before the screen (the guard follows the argument's variable names, not a value copied into another name first). A folder alias joins only a relative rest (`DOCUMENTS///host/share` is `Documents/host/share`, never the share), and the project-folder check (`is_unsafe_project_dir`, `project_dir_refusal`, behind the coder's project path, `run_project_git` and the workspace runners) and `vaf.jail_allows` refuse a share path first, for every caller, the owner included. The lanes that probed a folder before acting on those answers ask first as well: the coder's `project_path` (`_looks_like_file_path` answers a share path from its text, `_project_path_refusal` and `_choose_base_dir` refuse it), a share in its task text (never used) and its stored last project (screened before probed), `run_project_git` (every refusal before the existence probe), `run_in_workspace` and a sandbox environment's mount. The coding agent's loop answers a `write_file`, `edit_file` or `read_file` call on a share path with `REMOTE_PATH_REFUSAL` (`_remote_path_refusal`) before its own checks on that path (read-before-edit, search-before-build, the diff preview, and the tracking after the call); the duplicate-write check of the regex fallback for a malformed `write_file` runs earlier and judges a share path as text (`_identical_rewrite`), so it probes nothing. `git_add_commit` takes its files through `vaf.contained_path` (an absolute path, `..`, a drive, a share or a link leading outside is refused and nothing is staged), and the four git tools, `update_codex` and `add_memory` refuse a share path as their folder (`tool_work_folder`). That folder is judged by `project_dir_refusal` for the caller the tools declare, so on the main agent too a non-admin works only in its own projects and the shared folders of its rooms (see "The same tools outside a run" below). The static guard's exemptions name a function with its class (`CodingAgentTool.run`), and an exemption that no longer suppresses a finding fails the guard. The static guard covers functions that screen with `project_dir_refusal`, `is_unsafe_project_dir` or `jail_allows` too, and counts a disk call as early until the screen's answer is acted on as a whole. NAMED BOUNDARY: the host shell (`host_bash`) runs commands that reach whatever the machine reaches; it is not a path screen and is not covered here. `is_safe_path` also **resolves symlinks and re-asks itself about the real target**, for every caller, jailed or not: the static checks alone ran against the unresolved path, so a link inside an allowed folder used to smuggle in a protected target (the downstream `open()` follows the link). Guarded by `tests/test_is_safe_path_symlink_recheck.py`. On a Mac every check that compares folders (this screen, VAF's state, the home directory's configuration, VAF's code, project folders and mounts) recognises a folder under its other names as well, and blocked names are recognised in any letter case on macOS and Windows (`vaf.core.data_stores.one_name`, `tests/test_one_name_per_folder.py`). **Writes into VAF's own state are refused for everyone, the machine owner included.** The state roots are `vaf.core.data_stores.roots()` without the projects: `~/.vaf` (or `$VAF_CONFIG_DIR` in Docker mode), the data directory and the config directory. That is where VAF keeps what it executes or obeys later: `custom_tools/*.py`, which runs at every agent load and is reloaded on the next turn when it changes; `mcp_servers.json`, whose commands VAF starts; the tool grants under `trust/`; the messaging endpoints; the skills and workflows. Each has a writer of its own that checks what it saves (`create_agent_tool`, `create_skill`/`update_skill`, `create_agent_workflow`, the MCP and trust registries), and none of them goes through the file tools. An owner has no per-account jail, so before this rule `write_file` on a messenger chat, a workflow or an automation could plant a custom tool. The decision is `vaf.is_vaf_state` (`vaf/core/data_stores.py`), compared component by component in every spelling: as given and resolved (a home behind a symlink), case-folded (macOS and Windows open `~/.VAF` as `~/.vaf`), with trailing dots and spaces and an NTFS stream suffix cut, the way Windows opens them. `is_safe_path(path, read_only=False)` asks it unless the caller says it only reads; the default is the write rule, so a caller that forgets the flag can only lose a read, never gain a write. The callers that pass `read_only=True` are a frozen list in `tests/test_vaf_state_writes_refused.py`. **Reading VAF's own state is refused too, for everyone, the machine owner included** (`vaf.is_vaf_state(path, mode="read")`): the same roots hold every account's messages (`channel_messages.db`), mail and calendars (`scopes/`), the contacts, the key files (`*.key.json`), the MCP server list, the messaging endpoints and the tool grants, and in Docker mode the configuration folder with the API keys. A credential read out through a chat prompt, or sent on as an attachment by injected text (every outgoing sender resolves its attachment with `is_safe_path(read_only=True)`), outlives anything this instance can revoke, and the owner reads settings through VAF's own screens, never through `read_file`. The exceptions are the store rows marked `agent_readable` in `vaf/core/data_stores.py`: `skills/` (`use_skill` hands out the paths of a skill's files), `workflows/` and the data directory's `custom_tools/` (`create_agent_tool`'s edit replaces a tool's whole source, so the model reads the source it edits). They are compared case-exact, so another spelling of them is refused; any other `.vaf` folder (a project's own `.vaf/`) stays unreadable, its name case-folded. Guarded by `tests/test_host_config_and_state_reads.py`. **Writing the home directory's configuration is refused for everyone as well** (`vaf.is_host_config`, `vaf/core/workspace_guard.py`): every entry of the home directory whose name starts with a dot and everything below it (the shell start files, `~/.config` with autostart, systemd user units, `environment.d` and pip, `~/.local` with `bin`, the Python user site and the desktop entries, `~/.gitconfig`, `~/.npmrc`, `~/.pypirc`), plus explicit roots outside a dot folder (a set `$XDG_CONFIG_HOME`/`$XDG_DATA_HOME`, `%APPDATA%`, `%LOCALAPPDATA%`, `~/Library/LaunchAgents`, `~/Library/Python`, `Documents/PowerShell` and `Documents/WindowsPowerShell`). A file there runs at the next login, shell or Python start, outside every VAF containment, and the file tools run unconfirmed on the messenger chats, workflows, automations and background runs. Reading those files is unchanged. The owner's own way is a terminal, or `host_bash`, which asks first and is kept off chats. Per role:

| Caller | Read VAF's state | Write the home directory's configuration | Another account's folder (project, workspace, shell) |
|---|---|---|---|
| Desktop owner, admin account, tokenless local desktop, CLI/TUI | refused, except skills, workflows and custom tools | refused | allowed, as before (an admin reaches every tree) |
| LAN user, guest | refused (also by their jail, unchanged) | refused (also by their jail, unchanged) | refused |
| Their sub-agents, workflows, automations, background runs | as their caller | as their caller | as their caller |
| Contact turn (front office) | its attachment path is a read: refused like its owner's | no write tool offered | not applicable |
 The same question keeps a project, a container mount and a sandbox `copy_out` out of VAF's state: `is_unsafe_project_dir` and `assert_safe_workspace` refuse a folder that is state or contains it, and `copy_out` checks every entry of the stream before it writes the first. A **per-user jail** is additionally layered on top of `is_safe_path`:

- The agent's tool dispatcher injects the caller's `user_scope_id` **and `user_role`** into the `librarian_agent` call (`vaf/core/agent.py`); `LibrarianTool.run` installs it as a **contextvar** (`set_librarian_scope`) for the duration of the run only, so a caller that installs no jail of its own (the coder) is unaffected. `document_viewer` and `learn_document` now enter the same jail themselves via `user_jail(..., mode="read")` before deciding on a path. When the librarian runs in a separate sub-agent terminal, both values travel to the child as `VAF_USER_SCOPE_ID` / `VAF_USER_ROLE` so the two lanes reach the same verdict.
- While the jail is active, `is_safe_path` additionally enforces: a **non-admin user** may read only inside their own `VAF_Projects/<uid[:8]>/`; an **admin** (see `is_admin_identity` above - the DB role or the local-admin scope) keeps full access (their personal `Downloads`/`Documents`/… included). Any path under another user's `VAF_Projects/<other-uid[:8]>/` is **always denied**.
- **An allowed folder counts only where it really lies.** The caller's own folder and a room's
  shared folder below `VAF_Projects` are allowed under their own real path; one whose name is a
  link, at any level below `VAF_Projects`, allows nothing (`folder_where_it_lies` in
  `vaf/core/session.py`). The jail asks this for every allowed root, so the file tools, the web
  file routes and the project-folder check have the same answer; a room names no shared folder
  then, and the workspace explorer, the page renderer and a workflow's project folder start
  there no more. `VAF_Projects` itself, the Documents folder and the home above it may be
  reached through a link (a moved Documents folder, `/var` on macOS), and an admin is not
  confined. To keep the projects on another disk, move `VAF_Projects` or Documents as a whole,
  or mount the disk at the account's folder. Guarded by `tests/test_allowed_folder_lies_there.py`.
- **Two questions, for two kinds of path.** `jail_allows` (`vaf/tools/filesystem.py`) is for text
  from outside, a model or a request: it refuses the spelling of a share and an overlong path
  before anything asks the disk. `account_reaches`, the account rule behind it, is for a folder VAF
  put together itself: the workspace explorer, the page renderer, a workflow's project folder and
  its cleanup ask it, because the home folder of a profile on a server is spelled like a share.
  A workflow's project folder is judged as a whole, the chat's folder on the way to it included.
- The check is **fail-closed**: if the scope cannot be resolved, access is denied. The contextvar is reset in a `finally`, so the jail never leaks into a later run.
- **The main agent's `write_file` reuses the same jail:** the funnel assigns the caller's `user_scope_id`, `user_role` and chat (`session_id`, for the Web-UI emits) to every `write_file` call it declares them for, and the chat lane adds the chat workspace for relative paths; `WriteFileTool.run` installs the jail contextvar itself, inside the tool. The reason is not that a dispatcher-set contextvar would fail to arrive - `vaf/core/bounded_run.py` copies the caller's context into the worker thread precisely so that it does - but that a dispatcher is not always in the picture: `edit_file` calls `WriteFileTool().run` directly for its own write (`vaf/tools/filesystem.py`). A non-admin user can therefore only write inside their own `VAF_Projects/<uid[:8]>/`; an **admin keeps home-wide access** - decided by the shared `compute_user_jail`, so the librarian, `write_file` and `send_mail` attachments cannot disagree about who an admin is. Both injected keys are **assigned, never defaulted**: `tool_args` starts out as the arguments the model produced, so a prompt-injected `user_role: "admin"` is overwritten with the session's real role before the tool runs. The coder (`_coder_funnel`), the librarian (`_make_caller`) and the workflow engine, which runs an automation's workflow too, dispatch `write_file` through their own `ToolCaller` funnels, so they get the same assignment from their own caller; only the chat lane adds the workspace. The workflow engine assigns the declared identity keys from the workflow's owner, controlled by `workflow_identity_injection` (`legacy` / `declared` / `off`). Under `legacy` it uses, for the runs of the machine owner and of administrators, the historical hardcoded name list, which never carried `user_role` at all; under `declared` (the default) it reads each tool's `identity_kwargs`, so a workflow step is jailed exactly like the chat turn that a step's tool would otherwise have been called from. **Known limit - the role does not reach every lane.** `is_admin_identity` says yes for an admin ROLE or for the local admin's SCOPE, so the role only decides for a *second* administrator: someone with the role but not that scope. Seven places construct a `WorkflowEngine` with an identity. **Four pass the role**: the three that hold a live agent, the saved-template lane behind `execute_workflow` (`vaf/tools/workflow_executor.py`), the router / `@workflow` lane (`vaf/core/agent.py`) and a `create_agent_workflow` plan that runs inline, and the workflow CLI subprocess, to which whoever starts a background workflow hands it over (a `create_agent_workflow` plan that runs in the background included). **Three do not**: the headless and the CLI resume path read a paused record that has no such field (so the `getattr` is always `None`), and an automation reads its stored task, which carries a scope and no role. In those three, a second administrator is jailed to their own tree inside a workflow, and the account's tool list applies to its steps. The same applies under `workflow_identity_injection="legacy"`: that byte-frozen rollback lane injects scope and username but no role into the messenger senders, so a second administrator attaching a file there is confined to their own tree until the lane is retired. The direction is restrictive, never permissive - nobody is freed by a missing role - which is why it is recorded here rather than fixed by widening what those stores persist.
- **`edit_file` is jailed the same way, around its WHOLE body.** It is the other half of the main agent's file-writing surface (surgical search/replace on an existing file) and delegates the actual write to a nested `WriteFileTool()` call that carries no scope of its own - so for a while the jailed and the unjailed path sat next to each other in the same tool list, and a tenant confined to their own tree could rewrite anyone's file. Editing is the sharper end of that: the denied `write_file` could only have created a new file in a foreign tree, while `edit_file` silently changes content that is already there. It is also a **read** primitive - when a search block misses, the tool answers with a "nearest region" slice of the file to help the model retarget - so the contextvar is installed in `EditFileTool.run` before the target is opened, not merely around the delegate. Guarded by `tests/test_edit_file_jail.py`.
- **`move_file` is jailed for all three places a move touches:** the source, the target, and
  where the entry lands when the target is an existing folder. The source is asked the `write`
  rule too, because a move takes the file away from where it lies. The move then works in the
  two folders that were judged or not at all (`move_below` in `vaf/core/path_jail.py`): a folder
  that is a link by then is refused on either side, for administrators too, and a link below
  `VAF_Projects` that leads out of a chat's folder is no place to move from or to. The link itself
  can be moved by whoever may write in the folder it lies in: a link in another account's folder is
  not the caller's, wherever it leads, for `write_file` and the downloads as well. The shared folder of a room stays in its place for everybody (`is_room_folder` in
  `vaf/core/a2a/room.py`); what lies in it can be moved, and so can a folder above it. It is not one of the chat's
  own tools; the librarian and workflow steps run it, each through a funnel that hands on its
  caller. Guarded by `tests/test_move_file_jail.py` and `tests/test_move_below.py`.
- **A tool that takes a path declares `file_access`, or is named with the reason.**
  `is_safe_path` knows the caller only while a jail is installed, so asking it is not enough on
  its own. `tests/test_file_access_declaration.py` goes over every tool in `vaf/tools` and
  refuses one with a path parameter, or with an `is_safe_path` call of its own, that neither
  declares the mode nor stands in its list with another boundary.
- **An automation's report and attachment stay in the account's data.** The runner writes and
  sends after every tool returned, so no tool's jail is around it. It asks `jail_allows` for the
  task's account itself (`vaf/core/automation.py`): before it makes a folder or writes the
  report, and before it names or attaches a file (`_sendable_file`, asked again right before
  the sending, where `_open_sendable` opens the attachment). The default and the folder names mean the account's own folder
  (`VAF_Projects/<uid8>/Documents`), a stored path outside the account's data ends there as
  well, and `create_automation` and `update_automation` refuse such a path before they store
  it. The role: a stored task holds a scope and no role, so only the machine owner's scope, or
  none, has the machine owner's folders; an administrator other than the machine owner is held
  to their own, the known limit above. A folder name at the start of a workflow step's file path
  means the account's own folder as well (`_account_step_args`); the step's tool judges the
  path. Guarded by `tests/test_automation_report_stays_in_the_account.py`.
- **`document_editor` does not tell what lies outside.** It opens nothing; `/api/file` decides
  what is served. It asks the same jail before it looks at the disk, so a path outside the
  account's data gets one answer, whether there is a file or not.
- **A tool that walks a folder judges every entry, not the folder alone.** `walk_allowed`
  (`vaf/tools/filesystem.py`, on the facade as `vaf.walk_allowed`; the mechanics are
  `JudgedWalk` in `vaf/core/path_jail.py`) asks for each file and folder below the start what a
  direct read of it asks, `is_safe_path` with the installed jail, for its path and for the path
  without links. A refused entry is left out and counted, a refused folder is not opened, a
  linked folder is never entered. Links that lead in a circle, through more links than a
  system follows, or over more text than a path may have, are refused before anything resolves them, by `is_safe_path` itself
  (`links_without_end`). Each folder is listed through a handle whose kernel path must
  be the one that was judged, and files are opened the same way (`open_for_read` with
  `expect_folder`), so something renamed or linked in between is refused instead of followed.
  `codesearch`, the linter, `find_files`, `tree`, `list_files`, `folder_size`, the librarian,
  the copies into a sandbox (`run_tests`, `sandbox_transfer`) and into the browser's workspace,
  the folder uploads of `ssh` and `ftp` and what the coder reads of a project before it plans
  or documents all go through it, and so do the workspace lists of the web server, with "inside
  this workspace" as the rule; the answers name how many entries were left out, never which.
  Below a folder that holds none of the places the rule knows (VAF's data, the system folders,
  the accounts' folders) only names can still be refused, so an ordinary name takes its
  folder's answer there, which keeps a large project affordable;
  `tests/test_walk_allowed.py` compares both ways over random trees, tries every walking tool
  on one project and refuses a new walk in `vaf/tools` that does not go through it.
- **A tool that reads one file opens the file it judged.** The same entry, for a single path:
  `walk_allowed(path).start()` judges it once and `entry.open()` opens the file that was
  judged. `read_file` and the librarian (every file type, the preview of a large file
  included), the raw bytes of `document_viewer`, the attachments of `send_mail` and the
  single-file uploads of `ssh` and `ftp` read this way, and hand the open file, not the path,
  to the PDF, Word, PowerPoint and workbook readers. When the file is no longer the judged
  one, the answer says that it changed and names no other place. A file in a folder that may be
  entered but not listed (mode 0711) is refused, because the folder itself is opened: give it
  read permission. Guarded by
  `tests/test_checked_file_is_opened.py`.
- **A learning run reads for the account it learns for.** The document is judged for that account
  and opened as the judged file at every read (`open_stored`): the first pages `learn_document`
  looks at, the checksum and the page count, and each batch. A learn child installs the file jail
  from the scope and the role it was started with, and the learn button judges the stored file
  before it starts one. Both are the caller's, never a value of the process's environment. A
  scope that is no UUID, unless it is the configured owner's, learns nothing, and neither does a
  role other than `admin` without a scope. Guarded by `tests/test_learn_reads_for_the_account.py`.
- **What is sent is the file that was judged.** `send_telegram`, `send_discord`, `send_whatsapp`,
  `send_veyllo_app`, `send_to_user`, `send_mail` and `cloud_storage` (`save`) take a file through
  the same entry, and the automation runner does so for its result with the rule of the task's
  account (`_open_sendable`). The open file travels as an `OutgoingFile`
  (`vaf/core/outgoing_file.py`) with the name the receiver sees, also through the Telegram
  queue, and is closed after its attempt. The Veyllo App gets the bytes of one read. WhatsApp's
  Node process reads by path and gets a private copy, in a folder only this user can open,
  which goes when the send has its result; one whose result never came goes after an hour, at
  the next document or start of the bridge. A WhatsApp message that waits for the person's
  decision keeps an encrypted copy of its file beside the account's message store, judged with
  the caller's scope and role when the draft is written, and the decision sends that copy;
  without one nothing is sent. The copy goes with the decision. When the account is deleted,
  it stays with the kept messages, readable by that account's scope alone. A file that changed
  while it was being opened is refused and nothing is sent; an automation then delivers its text
  without the file. Guarded by `tests/test_sent_file_is_the_checked_file.py` and
  `tests/test_draft_keeps_its_file.py`.
- **The read tools are jailed too, and their allowed roots are WIDER.** `read_file`,
  `list_files`, `tree`, `find_files` and `folder_size` were the unjailed half of the file
  surface: a tenant who could not write outside their own tree could still read any path the
  static checks allow, another tenant's included. Reading is also where listing leaks - a
  folder's file names are a leak without a single file being opened. `compute_user_jail` now
  takes a `mode`: `write` (the default, and what every earlier caller keeps) stays at the
  caller's own `VAF_Projects/<uid[:8]>/`, while `read` adds **the folders of the skills
  visible to that user**. That addition is required, not generous: `use_skill` prints a
  skill's bundled files as absolute paths and tells the model to open them with `read_file`.
  It is also carefully bounded - every skill folder lives in one directory, so allowing
  "skills" wholesale would hand over a skill kept private to somebody else;
  `get_visible_skill_ids_for_user` (the `shared_with` manifest) decides which folders enter
  the jail, and the lookup fails closed to none of them. Those roots stay out of `write`
  mode: seeing a shared skill is not authority to rewrite it (that is `can_user_edit_skill`).
  Uploaded attachments need no special case - they land inside the caller's own root
  (`get_session_attachments_dir`) - and cloud-synced files need none either, because
  `cloud_storage` is a separate tool that never hands out an absolute `cloud_sync` path. A
  cloud file it shows in the Document Viewer (`show_in_viewer`) is saved like an upload, in the
  attachments folder of the caller's own chat (`save_chat_attachment`), after the known-bad check
  and only up to the upload limit of 100 MB. Like an upload, this copy is an ordinary file in the chat's
  folder. It stays while a deleted chat can be brought back, and goes when the chat goes for good. Bytes an older version kept in the chat itself
  become such a file too (`attachments_on_disk`), in the folder of the chat's owner and not of an
  administrator who acts in the chat, so the owner can still read them.
  `analyze_image` sits under the same `read` jail (`file_access = "read"`): its
  `image_path` hands a file to the vision model, which is a read by another name, so it may
  name exactly the files `read_file` may and no others. It used to be held to the chat
  workspace alone, which was safe and too narrow: a screenshot in the caller's own tree could
  be read but not looked at. Guarded by `tests/test_analyze_image_path.py`.
  An image attached to a chat is kept there as a path, so that path is judged each time the
  picture is read, for the account whose turn it is, and the bytes come from the file that was
  judged (`load_image` in `vaf/core/vision_infer.py`): for `analyze_image`, for the one-time
  description and for both ways of `vision_mode = "inline_multimodal"`. In a turn another room
  member woke, `analyze_image` sees the room's shared folder only, like every file tool there.
  Guarded by `tests/test_chat_image_is_judged_when_read.py`.
  `edit_spreadsheet` sits under the `write` jail (`file_access = "write"`): it reads the
  workbook it is pointed at (screened with the read rule before anything touches the disk)
  and writes the agent's own file in place or a copy into the caller's own chat workspace,
  and a new file wherever the write jail allows. A workbook that is not the agent's
  own (an upload under `attachments/`, another folder of the person's, a room's shared
  folder) is never written; its edited copy, `<stem> (bearbeitet).xlsx`, lands in the
  caller's workspace, and a source in a skill folder, which only the `read` jail opens, is
  refused. A formula it writes is model text, which a mail or a page can steer, in a file
  the person opens in Excel, so a function that fetches from the network or runs a program
  on opening (`WEBSERVICE`, `IMAGE`, `RTD`, `CALL`, `REGISTER`, `EXEC` and the others in
  `REFUSED_FUNCTIONS`), a reference to another workbook or a path in any qualifier, a
  function called through one, a DDE link and a `HYPERLINK` with a computed, file or share
  target (a click would carry the sheet's data or the account's login) are refused, and so
  are hidden whitespace and invisible characters that could hide a function from the check
  (docs/documents/EXCEL_WORKBOOK.md, "Editing"). Guarded by
  `tests/test_spreadsheet_tool.py`.
  The grid editor's save (`POST /api/file/save-xlsx`) follows the same copy rule: a chat
  attachment is never written by either lane. Its edit lands in the chat's own workspace as
  `<stem> (bearbeitet).xlsx`, one rule for both (`chat_attachment_workspace` in
  `vaf/core/session.py`, `workspace_copy_path` in `vaf/core/file_revision.py`). Whether a
  file is an attachment is decided from a folder built from the CALLER's scope
  (`VAF_Projects/<uid8>/<chat>/attachments/`, and the flat `VAF_Projects/<chat>/attachments/`
  of a chat from before the per-account folders), so another account's chat id or file never
  names an attachment of the caller's; that account's file is the write jail's to refuse
  (403). The decision needs no chat id (`is_chat_attachment`): a workflow step, a sub-agent
  or an automation calls the tool without one, and still never writes an attachment. The
  chat id the editor sends must be the caller's own
  (`session_access_allowed`), because the copy's file chip is written into that chat's
  record. Guarded by `tests/test_chat_attachment_copy.py`.

### The coder acts as its caller

The coding sub-agent runs in its own process, and until 2026-08-01 nothing identity-shaped
crossed that boundary: the child executed every inner tool with no scope and no role, which
the shared jail rule answers as "the machine owner" - for every caller. Seven of the
coder's eight inner tools already declared `identity_kwargs` and `file_access`; the
machinery was attached and permanently resolving as the owner.

The caller's scope and role now travel as DATA in the spawn environment
(`VAF_USER_SCOPE_ID` / `VAF_USER_ROLE`, the librarian's pattern) and are ASSIGNED to every
inner tool that declares them - never `setdefault`, so a prompt-injected admin role is
overwritten. For the machine owner nothing changes; a tenant's inner file tools are
confined to their own tree.

**The folder the run works in is the caller's too.** Jailing the inner tools did not decide
WHERE the run works: the folder was screened by `is_unsafe_project_dir` alone, which knows the
home directory and VAF's own data but no account. Measured as one account against another's
project: the history shortcut printed the other account's commits, a rollback wrote two commits
into its repository, and in a run rooted there `bash` read and created files, `update_codex`
wrote its `.vaf/codex.md` and `git_status` listed it. Every folder the coder may work in now
asks `project_dir_refusal` (`vaf/core/workspace_guard.py`), which is `is_unsafe_project_dir`
plus the file jail's own `jail_allows(..., mode="write")` for the caller, so a project folder
and a file write cannot disagree about whose tree a path is in:

- an explicit `project_path` outside the account's folders (its own `VAF_Projects/<uid8>/` and
  the shared folders of the rooms it was admitted to) is refused at the top of
  `CodingAgentTool.run`, before the history and rollback shortcut and before a child process
  is started. The child runs the same `run()` with the identity from its environment, so the
  gate holds there as well;
- a path from the task text that is refused falls through to the account's own folder (the
  file-name hint is kept); the chat's last project and the cwd are skipped when refused; the
  folder settled on is asked once more before anything is created;
- a generated folder is always under the caller's own `VAF_Projects/<uid8>/`: the prefix used
  to come from the saved session only, which on a chat's very first turn has no scope yet and
  left the flat shared root;
- `project_history` and `project_rollback` declare `user_scope_id`/`user_role` and refuse a
  folder the caller may not write before they look whether it exists or is a repository, so
  those answers say nothing about another account's tree. Inside a run the base-folder
  wrapper shows the wrapped tool's declaration to the coder's funnel, so a model-written
  `project_path` is judged for the caller too;
- the run's own tools ask again at run time, so a future caller that hands them a foreign
  folder fails closed: the jailed shell (`run_in_workspace`, behind `bash`) asks
  `project_dir_refusal` for the identity bash was built with (in a workflow, the run's
  identity, bound by `WorkflowEngine`), and the base-folder wrapper
  (the git tools, `update_codex`, `add_memory`, the history tools) asks it for the run's
  caller before every call. A content-only run's throwaway folder is marked scratch and
  allowed only inside the system temp folder, because it lies outside every account's tree.

**The same tools outside a run.** Six of the run's tools are registered for the main agent as
well: the four git tools (`git_init`, `git_add_commit`, `git_status`, `git_log`), `update_codex`
and `add_memory`. There they serve the chat, the messengers, automations, workflow steps and a
room turn the account itself started, and a content-only coder run registers the two notes
tools without the base-folder wrapper. In all of these `base_dir` is the model's. Measured as
one account (role "user") through the chat lane's funnel: `git_log` printed another account's
history, `git_add_commit` committed into its repository, the notes tools wrote its
`.vaf/codex.md` and `.vaf/memory.md` (which the coder reads back as its own context), `git_init`
and the notes tools created `.git` and `.vaf` in any folder, and a call that named no folder
worked in the process's working folder, which for the installed service is VAF's own checkout.
The six now declare `user_scope_id`/`user_role`, and `tool_work_folder` asks
`project_dir_refusal` for `base_dir` (default `.`) before anything probes or writes it:

- a non-admin (role user or guest) works only in its own `VAF_Projects/<uid8>/` and the shared
  folders of the rooms it was admitted to;
- an admin, the machine owner and a direct consumer with no account reach every folder except
  the home directory, a standard folder itself, VAF's own data, the home directory's
  configuration and VAF's code;
- so a call that names no folder while VAF runs from its own folder or from the home directory
  is refused for everyone, and the answer asks for the project folder as `base_dir`, which the
  six schemas now declare;
- the role is the one the dispatcher assigns, never the model's, and the refusal names the
  folder as given, never its resolved path;
- an allowed folder is used exactly as it was judged (`~` expanded, resolved): a
  `~/Documents/...` used to be judged as the account's folder and then written as a folder
  named `~` below the working folder, VAF's program folder for the installed service;
- the notes go only into the project's own `.vaf` folder. Code in the project's sandbox
  (`sandbox_exec`, the coder's jailed `bash`) can put links there, and measured in the
  account's OWN project, a `.vaf/memory.md` linked to `~/.bashrc` took a note as a shell line,
  a `.vaf/codex.md` linked to another account's file took the codex text, and a `.vaf` linked
  to another project's `.vaf` took both. `PersistenceManager` (`vaf/core/persistence.py`) now
  refuses a `.vaf` that is a link, opens every file it writes (the notes and the coder's
  `tasks.json`) through `vaf.open_for_write` pinned to that folder's real path (a link as the
  last part, or a folder swapped for a link later, is refused), and the notes tools ask the
  caller's file jail again for that real path. The coder reads `codex.md` and `memory.md`
  into its prompt; that read opens the `.vaf` folder first, compares the handle's kernel path
  with the checked folder and opens the file relative to that handle without following a
  link, so a `.vaf` swapped for a link and back around the read cannot carry another
  account's file into a run. A `.vaf` deleted during a run is made again at the same real
  path, never resolved anew. On Windows (no folder handles) the read refuses a link at the
  name, requires the opened file to be the very file it checked before the open
  (`samestat`, so a file or folder link swapped in only for the moment of the open is
  refused) and compares the resolved folder after the open. NAMED BOUNDARY, Windows: a
  `.vaf` folder link that is in place over both the check and the open and gone again
  before the folder comparison is still read (simulated on Linux with that branch forced and
  a racer exchanging `.vaf` and a link in one step: 635 of 20000 reads, 7053 without the
  `samestat`); comparing the opened handle's final path (`GetFinalPathNameByHandleW`) would
  close it and needs a Windows host to verify. A hard link is not seen, as for every writer
  (a sandbox cannot make one to a file outside its mount);
- a project's `.vaf/snapshots` is untrusted input for the same reason, and for one more: a
  cloned repository can carry it. `undo` and `vaf snapshot` (`vaf/core/snapshot.py`) judge
  every id and file name in it before they read, write or delete anything: nothing outside the
  project and nothing below its `.git` or `.vaf` is restored, `clean` deletes only folders
  inside `.vaf/snapshots`, a `.vaf`, `.vaf/snapshots` or `index.json` that is a link is not
  used, and a file snapshot neither follows nor holds links. In a git project a snapshot is a
  commit and `undo` is git's checkout of the project folder without `.vaf`, so the project
  notes, the coder's `tasks.json` and the list itself stay as they are. git replaces a link
  that lies where it restores a file (nothing is written through it), and a link the commit
  holds comes back as a link. The home folder keeps no snapshots (its `.vaf` is VAF's own
  state), nor does a folder that holds its configuration, such as `~/.local`; a project below
  a dot folder (`~/.dotfiles`, `~/.config/app`) keeps them. What stays the folder's: a stored
  snapshot can still hold any text for the project's own files, among them files other
  programs read as settings, so an `undo` in a folder from somebody else restores what they
  put there. In a folder without git it says how many files it wrote, in a git project which
  commit git went back to; the names a commit holds are looked up by git alone. git gets 60
  seconds. When it is ended there, or another git works in the project, `.git/index.lock` stays
  or stands in the way: `undo` names that file and says when to delete it, and VAF never deletes
  it, because another git may hold it.

**git and the notes work on the folder that was checked.** A process of the account can
swap its OWN project folder for a link into another account's project in the moment between
a check and the work on it; its sandbox environment is such a process (it mounts the
account's project or project root and can rename and link below the mount). Measured before
the fix with a loop that renamed a non-admin's project folder away, put a link to another
account's project in its place and swapped back: `git_log` printed the other account's
commit in 21 of 300 calls, and a new notes manager whose `.vaf` was missing left an empty
`.vaf` in the other project in 6 of 1076 calls. Closed now:

- every lane resolves the folder once, judges that text and passes it on as the folder it
  judged: `tool_work_folder` (the four git tools, `update_codex`, `add_memory`; a folder
  swapped between its first answer and the resolution resolves elsewhere and is judged
  again), `project_git._resolve_project` (`project_history`, `project_rollback`, the
  `code_audit` tool) and the coder's run folder (`_choose_base_dir`, and a content-only run's
  temporary folder);
- `run_project_git(expect_folder=)` opens that folder as a handle, compares the handle's
  kernel path with the judged text, requires a `.git` in that folder itself (no walk up to
  a repository above it, which nobody judged: with a `.git` renamed away in that moment,
  `log` printed a parent repository's history, and `add -A` would have staged the parent's
  whole tree; the folder is decided once, so a racer flipping `.git` got the parent's
  history in 0 of 269 answered calls, 242 of 418 while the runner still looked twice) and
  opens `.git` without following a link. On Linux every git process of the call (the
  driver reads, the gitlinks read, the command) then runs in `/proc/self/fd/<top>` with
  `--git-dir=/proc/self/fd/<git>`, `--work-tree=/proc/self/fd/<top>` and `GIT_COMMON_DIR` on
  that handle (`pass_fds`): one folder for the whole call, and a `.git` swapped for a link
  after the check is not followed. Measured with a racer looping rename-and-link, 1000 calls
  each: `git log` 0 leaks of 930 answered calls (6 of 992 before), `git status` 3 of 570 (10
  of 629), `git diff` 10 of 868 (20 of 865);
- `.vaf` (and a missing project folder) is made relative to the checked handle of the folder
  above it (`mkdir` with `dir_fd`), so a swap at that moment leaves nothing in the other
  folder (`vaf/core/persistence.py`).
- git's own text walk, where the private mount lane runs (Linux with a bubblewrap that can
  start a namespace; `vaf/core/folder_mount.py`): git keeps the git directory as the handle
  but turns the work tree into a path and changes into it for every command that reads or
  writes the files, and `git init` writes by path. The git command of every call now starts
  in a namespace whose root is its own tmpfs, with the top folder bound at its real path and
  checked inside, before git starts, to be the folder the handle holds (`dev:ino`); the
  read of the repository's own drivers starts in the same view (a read outside missed a
  filter an include through `/proc/self/task/2/` defines, and the command ran it, measured),
  and only the global and system config and the index are read on the handles. Under
  the same racer, 1000 status calls: 0 leaks of 963 answered (2 of 957 with the handles
  alone), and `reset --hard` wrote into the other folder in 0 of 300 calls (2 of 247 before).
  The person's global ignore and attributes files are bound too, so the agent's commits skip
  what they hide, as before.
- hooks the project's config defines (git 2.54: `hook.<name>.command` and `.event`): not
  files in the hooks folder, so the empty `core.hooksPath` and `--no-verify` did not stop
  them, and they ran on every git call VAF made there, status included (measured, reaching
  the host's loopback; the same before this change, then on the host). Every hook event is
  now pinned off, and every hook name the config defines too, on every platform; the git
  namespace also has no network.
- the jailed shell's `--bind <path>`: the coder's `bash` jail binds the same held folder and
  runs the same check before the command (0 of 289 starts showed the other folder under the
  racer; 3 of 1000 with the plain bind), and its docker fallback runs the check in the
  container on a daemon that shares this kernel.
- a sandbox environment's mount: every start (create, a restore's `readopt`, a restart after
  an idle stop, which resolved the stored path anew and mounted whatever it named) opens the
  stored path as a handle with itself as the expected real path, and on a daemon that shares
  this kernel the host's kernel is asked what is mounted at `/workspace` (through
  `/proc/<the container's process>/root`; a `stat` planted in the container by a root command
  passed the earlier in-container check with another folder mounted, measured). It must be
  the handle's `dev:ino`, else the container is stopped (killed if a stop does not take) and
  the start refused. Until the check passed, the start is marked unverified, and any other
  request or process that finds the container running checks the mount itself before its
  command; a container whose stop failed stays refused.
- the code audit (`code_audit` tool, the coder's audit after each commit, `vaf audit`): a run
  decides its folder once (the tool and the coder pass the folder they judged as
  `expect_folder`) and checks every git call, every file read (`path_jail.open_for_read`,
  the file's folder compared by its kernel path) and its state under `.git/vaf-audit` (made
  and written relative to checked folder handles) against that one folder, which must also
  be the same folder at the end; a swap fails the review with nothing reported or saved.
  Under the same racer, 1000 audits each: the other repository's text reached the model
  through a file the audit read in 11 runs before (3 more through git's output alone, from
  a start that followed a link already in place) and its state was written there in 8; with
  `expect_folder` 0, 0 and 0. `vaf audit` without it works on the folder the typed path
  leads to when the run starts (1 of 1000 runs started through the racer's link), reviews
  that repository and saves its notes there. The state is written only into the folder the
  run decided on (its identity is compared when the state folder is opened, and the file is
  opened relative to that folder's handle), and any other refusal of the git runner ends the
  run instead of reading as an empty answer; the runner marks which failure it was
  (`ProjectGitFailed.kind`), because a refusal quotes names the repository chose and a link
  named like the timeout message passed as a timeout.

NAMED BOUNDARY, what remains, with the numbers above:
- no lane: macOS, Windows, and Linux where bubblewrap is missing or cannot make a user
  namespace (measured: refused inside a default Docker container; Ubuntu's AppArmor
  restriction on unprivileged user namespaces is unmeasured). git's own text walk then stays
  as the handles leave it: status 3 of 570 and diff 10 of 868 leaked, `reset --hard` wrote
  into the other folder in 2 of 247 answered calls, `git init` writes by path. The same holds
  for a linked worktree (`linked_worktree=True`), which git reaches through its `.git` file.
- inside the namespace git reads only the person's global config files it is given and the
  ignore and attributes files they name: any other file an include of them points to is not
  read there.
- a folder inside a folder the namespace binds read-only (/opt, a git install prefix) gets no
  namespace (below that bind a swap showed inside, measured): git keeps the handles alone
  there, and the shell takes its container.
- a docker daemon in a VM (Docker Desktop, Rancher Desktop): containers see other folder
  numbers, so the shell's fallback and an environment mount by name, unchecked. A daemon that
  runs containers under another user (rootless, userns-remap): whether the host can read the
  container's root is unmeasured; where it cannot, a start with a project folder is refused.
- the `:z` relabel at docker's start: docker relabels the source it resolved before the check
  can refuse, so a folder swapped in during the moment between VAF's open and docker's start
  is relabelled (`container_file_t`). A relabel through the held handle would close it and
  needs its own SELinux measurement.
- what runs at an environment's start, before the check: the container's own command. An
  environment keeps its filesystem, so a program a root command left there in place of
  `sleep` runs then; together with a folder swapped in during that moment, it could reach the
  swapped-in folder, whatever folder the link names, until the check stops the container,
  about 100 ms later (114 ms measured). It needs
  the root lane and a process winning that moment. A `docker start` made outside VAF is not
  checked.
- `-v` creates a missing source as an empty root-owned folder: a folder renamed away in the
  moment between VAF's open and docker's start can leave one behind (the start is refused).
- an entry written inside `.git` after the runner scanned it: an `objects/info/alternates`
  can let `cat-file` read the other repository's object for that call, a `commondir` file
  makes `rev-parse HEAD` print the other repository's commit id (its objects stay out of
  reach).
- macOS (no `/proc`): the folders are opened and compared the same way and checked again by
  `samestat` before each git process, but git runs by path; Windows (no folder handles):
  the folder must still resolve to the judged text before each git process, and `.vaf` is
  still made by path (an empty one can appear in a swapped-in folder; nothing is written
  into it). Neither is measured on its own platform.
- the code audit checks each operation by real path plus the folder's identity at the start
  and the end: a folder swapped and restored between two of its operations, or replaced at
  its name by another folder of the account in between, holds only what the account itself
  could write there, and a file whose folder is renamed away only for the moment it is read
  is listed as not readable. The test runner's copy of the project (`sandbox_test_runner`)
  and `sandbox_transfer` still read by path.

The chat's own store tools (`update_intent`, `update_working_memory`, `add_task`, and the
coder's `request_clarification`) used to take a `base_dir` from the call as well: one account
wrote `user_intent.md`, `working_memory.json` and `team_state.json` into another account's
project, a folder no reader of the store looks at. They now write the store the system
prompt, the agent and the brain routes read (`~/.vaf/main`), and a `base_dir` in the call is
ignored.

Thinking runs no longer have `git_init`, `update_codex` or `add_memory` (they had only the three
other git tools excluded), because a propose-only background run must not create files.
Guarded by `tests/test_coder_project_dir_jail.py` and, for the writers in
`vaf/core/persistence.py`, `tests/test_writes_do_not_follow_links.py`.

Admins and the scope-less machine owner reach everything the unsafe check allows, so nothing
changes for them or on a single-user machine. A tenant's project from before the per-user
prefix (a flat `VAF_Projects/<name>`) cannot be attributed to an account and is refused for a
non-admin; nothing is moved or deleted, and an admin can move it into the account's folder.
Guarded by `tests/test_coder_project_dir_jail.py` and `tests/test_project_git.py`.

**`bash` is a named exception, in both directions.** It declares no identity and no
`file_access`, deliberately: the coder must be able to build, test and install at full
strength, and the containment for a user who should not have that power is the per-user
tool permission - which IS enforced now (see "The per-user tool permission is enforced"
below). An admin can withhold the coder entirely, or allow the coder and withhold `bash`
by name. What remains true by design: a tenant who is allowed `bash` has an unjailed
shell, so granting it is the decision. What that shell can reach on the host is measured:
the jail mounts its workspace read-write and system folders read-only, no other part of
the home directory and no docker socket (a `docker` command is refused before the jail
starts, `_invokes_docker` in `vaf/tools/workspace_exec.py`), so its only writable host folder
is the run's project folder, which is now one the caller may write. In a sandbox environment
the shell runs in that environment's container instead, whose `/workspace` is the same
project folder.

### The per-user tool permission is enforced

The admin's per-user tool selection (`LocalUser.permissions["tools"]`, an ALLOWLIST built
by the user manager's presets) was stored, displayed and read by nothing - the JWT never
carried it, and the only readers were the admin routes mirroring it back. It is now
enforced in the dispatch funnel for every lane the funnel serves - after the hard policy
block, BEFORE the embedder's authorizer, so an `allow()` cannot override an account-level
ban. The funnel gets the list through the framework's account-allowlist resolver
(`set_account_allowlist_resolver`, a facade primitive): the harness registers its auth-DB
resolver (`vaf/auth/permissions.py`, resolved per TURN with a short TTL, invalidated by
the admin update route so a revocation beats the cache) at `vaf/main.py` import, which
every product process passes through - web/tray, CLI and every subagent child (wiring
pinned by `tests/test_account_allowlist_wiring.py`). An embedded library process that
registers nothing runs unrestricted, by contract. Inside the coder the same allowlist
crosses the process boundary as data (`VAF_ALLOWED_TOOLS`, names only, never a secret):
blocked tools are removed from the schema the model sees, with a dispatch-side refusal
as backstop for hallucinated names. Coder-internal tools (`bash`, the git tools) are
offered to the picker via `GET /api/users/tool-universe`, sourced from the coder
module's own declaration so the picker cannot drift from what the child runs.

**And what the USER is offered, not just what the agent may call.** Enforcing at dispatch alone still let a restricted account SEE the tool: the `tools_list` the web server pushes fed the `/` suggestions and the sub-agent hotbar, and it carried the whole registry. The read side of the same answer is `account_allows_tool(name, scope, role)` (facade primitive, `vaf/core/tool_dispatch.py`); the one sender of `tools_list` in `vaf/harness/web_server.py` (`_send_tools_list`) filters through it and fails CLOSED: while the account's permission cannot be read, it sends an empty list and asks again after the store's pause (`_send_tools_again_later`, one pending try per process), so an account that connects before the database is up gets its list without a reload. The exemptions (scopeless caller, admin) live inside that primitive precisely so a listing surface cannot rebuild them wrongly and strip an admin's own tools. Guard: `tests/test_tool_list_respects_account.py`.

The same record can carry `permissions["confirmation_bypass"]` (default absent =
off): the admin-granted hands-off switch that lets the agent run
confirmation-gated tools for THIS user without asking. It is resolved through the
same registered-resolver lane, fails CLOSED (an unreachable DB grants nothing),
can only skip the human question - `admin_only`, the account allowlist and an
authorizer's `ask()` are decided earlier and are never widened - and every use
is announced as a `gate_bypassed` event. Switching it is a line in the security log
(`account_tools_changed`).

Pinned semantics: no ACTIVE account with the scope (deleted, deactivated) means NOTHING is
allowed - a missing row used to read as "no restriction", so a deleted account's live turn
had every tool and deactivating did not touch the tools at all. For an active account, no
`"tools"` key or an EMPTY stored list mean UNRESTRICTED - `[]` is the API model's creation
default. The reserved entry `"!none"` alone means NOTHING is allowed: it is what the user
manager stores for a selection with nothing ticked. A stored value that is no list of names
allows nothing either. The machine owner is unaffected: the local-admin scope is an admin
identity and never consults the list. Admins are never restricted. A
REGISTERED resolver that raises refuses the call (fail-closed; a broken guard must not
quietly become no guard), and the harness resolver raises (`PermissionsUnreadable`) while the
auth DB cannot be asked: what an admin took away holds during an outage too. The refusal says that the
permission could not be read and is not remembered as an answer; a store that failed is asked
again after at most 30 seconds, at once after an admin saves a user. The machine owner and
administrators are exempt before the resolver is asked, so their work goes on. Asked on a
running event loop, the lookup goes to a side thread and the caller waits for it up to 5
seconds (`_ask_store`). Guard: `tests/test_permissions_unreadable.py`. A hypothetical deployment that served an app from `vaf.harness.web_server.create_app()`
without importing `vaf.main` would run unregistered; no product path does that, and the
wiring test is the fence.

The WORKFLOW half is enforced the same way, in two pieces. Non-spawn workflow steps run
through the same dispatch funnel (one `ToolCaller` per engine run: hard policy, the tool
allowlist above, the embedder authorizer; the confirmation gate stays off for that lane,
and a spawn-mode sub-agent step stays off the funnel but asks the tool allowlist itself,
with the funnel's own question (`account_refusal`), before its child process starts). What a
sub-agent then does inside follows from the sub-agent: the coder and the librarian ask the
list for every inner tool, in the coder's child as `VAF_ALLOWED_TOOLS`; the research,
document and browser agents work with parts of their own, which the permission for the agent
covers. The same question stands at the other places that run a tool beside the funnel: the
coder's continuation after a workflow, the coder's direct answer to a history or rollback
request, a held messenger draft when a person sends it (a mail draft leaves through the
mail outbox, which runs no tool), and the learn button of a document, which starts the same job
as `learn_document`. A document uploaded for the front office in Settings is not that tool: it is
the account's own setting, ordinary lookups leave it out, and the tool list does not govern it. `tests/test_tools_beside_the_funnel.py` lists every place that calls a tool itself or starts a
sub-agent. And saved workflow TEMPLATES pass a START gate:
`WorkflowEngine.execute()` checks `permissions["workflows"]` once, at the point all seven
entry lanes converge, resume included - so a revocation between pause and resume bites.
Same pinned semantics as the tool list (absent or empty stored list = unrestricted,
`"!none"` = nothing, admins never restricted, a raising registered resolver refuses, the
harness resolver raises while the auth DB cannot be asked); the resolver is registered in `vaf/main.py` next to the tool one.
Ad-hoc runs without a template id (run_temp, automation inline steps) are governed by the
TOOL permission of the lane that builds them. The rollback switch
(`workflow_identity_injection` = legacy/off) restores the entire pre-funnel step lane -
identity name list and absence of per-step policy alike - for the runs of the machine owner
and of administrators only: any other account's run keeps its identity, and its steps meet the
funnel, in every mode. The start gate is not behind the switch. In those two modes a step's `update_working_memory` in a run without a chat writes the
start folder's store without an account, which no account's run opens. One thing it does not restore: a step's own value for an identity key a tool
declares (`identity_kwargs`: scope, name, role, chat) is cleared before the name list
assigns what it knows, so a step cannot name the chat a background run reports into or the
role its report turn binds; a tool that needs a chat has none there and refuses its
background run. Nor does a step's own `_call_confirmed`, `_call_question` or `_call_subject`
reach the tool (`CALL_CONFIRMATION_KEYS`, which the funnel assigns elsewhere): nobody
confirmed a step, so `python_exec`'s grant check and the host tools' share-path refusal hold
there too.

A workflow in the background is a process of its own and runs as the account that started it:
scope and role cross as data (`VAF_USER_SCOPE_ID`, `VAF_USER_ROLE`), as for every sub-agent.
A child that has a chat but was told no account takes the chat's owner; when the chat is
missing, unreadable or has no owner, it stops, and the chat hears why
(`background.identity_for_child`).

### Taking access away reaches work already running

Deactivating, deleting or narrowing an account used to change the store and nothing else.
Now each of the three takes effect at once (`vaf/core/revocation.py`, called by the admin
routes in `vaf/api/user_routes.py` AFTER the commit, with the permission cache cleared
there too - cleared before the commit, a lookup in between re-cached the old answer):

- **The token stops working.** The HTTP middleware, the WebSocket handshake and the A2A room
  door check that the token's account still exists, is active and still holds the token's
  role (`permissions.account_standing_async`, cached a few seconds and cleared with the
  allowlists), and that the token's own session has not ended (`vaf/auth/sessions.py`; a
  sign-in from another device also ends after `local_network_session_idle_days` without
  use, the window on this machine and tokens for programs do not; a session of the window on
  this machine stands only for this machine and is refused when another device presents it,
  also while the auth store cannot be asked: the token carries that it is the machine's. A
  token minted before that claim existed is judged by its row alone: an old desktop cookie
  presented from another device is still accepted while the database is down, until it
  expires). A
  network client then gets 401 (a socket: close code 4001, and a `ws_rejected` event); the
  real localhost client falls back to the tokenless lane as before. An unreachable auth
  store keeps the token (refusing it would sign every device out at each restart of the
  database), but not what the account may use: its tools and workflows are refused until the
  store answers. A session this
  process ended (a logout, a password change, a reset, a sign-out) stays refused even then:
  the hashes of the sessions it ended are remembered in the process.
- **Sessions end.** Every completed sign-in opens one session row for exactly its token
  (`open_session`, the one writer; each token carries a unique `jti`). A new sign-in in the
  same browser ends the session of the cookie it replaces. A logout ends the
  presented token's session; the account's own password change ends every other session
  and keeps the one that made it; an admin's reset of the password or the second factor, a
  deactivation and the terminal's `vaf users reset-password` end every session of the
  account (the terminal reset in the same commit as the new password). A reactivation
  revives none. After a password change or an admin reset the
  account's open sockets are closed too (`WebInterfaceManager.close_account_connections`),
  so a device signed in with an ended token cannot reconnect; the device that changed the
  password reconnects with its own. The 2FA steps make the same check (they are exempt from
  the middleware), and a token from before the second factor is bound to the password it was
  minted with, so neither an ended token nor one minted before a reset can enroll a new
  second factor. Before, none of these ended a token: it kept working for
  its whole life (measured: 200 after a logout and after a password change). A logout also
  closes the sockets opened with the tokens it ended (each socket remembers the token that
  opened it). The account itself sees its sessions in Settings, Account and signs one device
  out, or every other one (tokens for programs included), and the sockets of what it ended
  close; an admin signs an account out everywhere in the user editor, and a terminal on the
  machine with `vaf users sign-out NAME`. The terminal's `vaf users reset-password` and
  `vaf users sign-out` end the rows in the database and
  then asks the running service (`POST /api/users/<id>/sign-out`, admin only, over the
  loopback lane the other commands use, never through a proxy from the environment) to
  close the account's sockets, since a socket is checked only at its handshake and only the
  service holds it. Only a refused connection counts as "no VAF runs, nothing is open"; when
  the service does not confirm (a timeout, a TLS or proxy failure, any other answer), the
  command says so and tells the owner to restart VAF. NAMED BOUNDARY: the
  session rows are not sealed, so whoever can write the database can reactivate one.
- **Running work stops.** Deactivation and deletion call `revoke_account`; a demotion or a
  narrowed tool, workflow or hands-off grant calls `stop_account_work`. Both stop every chat
  the account has queued or running (generation, queued follow-ups, a waiting confirmation,
  sub-agents), end its background host commands - which the Stop button spares - stop its
  sandbox environments and the processes in them (a revocation listener in
  `vaf/core/environments.py`; stopped, not deleted), and close its sockets, which carry the
  old role. Deactivation and deletion also end the account's interactive browser lease on
  every browser, which closes its stream sockets (a revocation listener in
  `vaf/core/browser_interactive.py`); a demotion or a narrowed allowlist leaves the browser
  alone, because a lease carries neither the role nor the allowlist. Deactivation and
  deletion also remove every Veyllo App device of the account and cut their sessions off (a
  revocation listener in `vaf/core/app_link/devices.py`); a narrowing keeps them.
- **Nothing more runs.** While the mark stands, the tool funnel refuses the account's calls
  BEFORE the admin exemption (a turn queued before a demotion still carries the old role),
  a tool call already running ends through the funnel's own stop check, and the runner drops
  the account's queued turns. Queued turns and automations also ask `account_stands`, which
  reads the account directory, so a deactivated account's paired messenger and scheduled
  automations stay silent after a restart as well. A store the directory cannot reach is an
  empty directory (the account stands, the desktop default, unless the record of ended accounts
  has its scope), and the directory does not ask
  it again for 30 seconds (`_STORE_DOWN_S` in `vaf/auth/permissions.py`; the per-account tool permission row shares that pause, and is refused, not open, meanwhile): it is asked on
  every send to a Veyllo App device, and on Windows each refused connect costs about two
  seconds. NAMED BOUNDARY: once the store is back, an account deactivated during the outage
  can stand for up to those 30 seconds more; the in-memory revocation mark, asked first,
  is not affected.
- **Standing grants can be taken back.** "Always" and "for this chat" skip the question
  before any event is emitted, so a grant nobody can see only grows. Each account lists and
  revokes its own under Settings, Account (`GET /api/security/grants`,
  `POST /api/security/grants/revoke`); an admin does it for another account in the user
  editor (`/api/users/<id>/grants`); `vaf trust --list` and `--revoke-tool` on the command
  line. The overview's list shows the CALLER's grants (it showed the local admin's,
  whoever looked).

NAMED BOUNDARY: the revoked mark lives in the process that revoked. Another VAF process on
the machine (a `vaf run` session) learns of it through its own permission lookup, which
answers "nothing" for a missing or inactive account within the cache lifetime.

### Cloud credentials are addressed by scope

Mail and GitHub key their stored credentials on the caller's `user_scope_id`; the cloud
lane keyed on a NAME until 2026-08-01. A name is resolved per lane, so any lane supplying
none collapsed onto `cloud:<provider>:<account>` - the machine owner's key - and a tenant
reached the owner's connected Google Drive, OneDrive, Dropbox, Nextcloud and iCloud
accounts through it.

The scope now travels the whole chain: `CloudProvider` and its five subclasses carry it,
`get_valid_access_token` takes it and writes the refreshed token back WITH it (a refresh
that dropped the scope would quietly return a tenant's credential to the ownerless key),
and the four functions in `credential_cloud` address the key with it. The provider classes
learned it BEFORE the key format changed, because the hole is a read: changing the write
key first would have hidden the credentials from the user who had just connected an
account while a tenant carried on reading the owner's.

Three properties are worth knowing rather than rediscovering:

- **A scoped caller never falls back to the ownerless form.** That form is the hole.
  Exactly one legacy probe is permitted - the caller's own non-empty name - and a hit is
  re-keyed onto the scoped form and the old entry deleted, so the branch drains instead of
  becoming a second permanent lookup. An empty name yields no probe at all, because the
  name key with an empty name collapses onto the ownerless form.
- **The owner is unaffected.** Their scope collapses to the no-identity form in the shared
  key builder, so their existing entries answer unchanged.
- **The background sync worker has no scope of its own**, and that boundary is named
  rather than papered over: it runs without a request or a session, and no name-to-scope
  resolution exists in the repository. The route that CONNECTS an account records the
  scope it already holds in the account entry, and the worker reads it back. An account
  connected before this change carries none; that account stays a name-keyed lookup, which
  is what it was, and the legacy probe finds it.

**iCloud Drive is the machine owner's alone.** The iCloud provider (`vaf/cloud/icloud.py`)
needs no credential: it reads the iCloud folder in the home of the OS user that runs VAF.
So it is built only for the local admin, and `ICloudProvider.__init__` raises
`ICloudOwnerOnly` (a `ValueError`, which every lane already reports as a refusal) for
anyone else: a tenant, a second admin with their own scope, the owner's name with a foreign
scope. It takes BOTH halves, the local-admin lane (`is_local_admin_lane`: no scope or the
owner's) AND the owner's name, because the sync worker hands over a name read from config
with the scope recorded in the entry, and the Discord bridge runs with no scope and the
literal name "admin"; either half alone lets one of them through. Before this, on a Mac,
any account with an `icloud` entry in its own cloud list (written by a settings save, see
"Config: global vs user-scoped") read the owner's iCloud Drive, and through its absolute
file ids any file VAF can read. Every file id and path the provider is handed is now held
inside `VAF Sync` by `vaf.contained_path` on the resolved path: an absolute id outside it,
a `..`, a link inside the folder that points out, and an id in a different case are
refused; a listing leaves out links that lead out. Existing tenant entries stay in config
and are refused at use; Disconnect removes them. Named boundaries, in the module docstring:
a hard link inside `VAF Sync`, a link swapped between the check and the copy (only the
owner can write that folder), and a `VAF Sync` that is itself a link (accepted, the owner
set it up). Guarded by `tests/test_icloud_owner_and_containment.py`.

### A person's credentials for commands are theirs alone

The credentials a person stores for their agent's commands (`vaf/core/user_secrets.py`:
Settings, Connections, "Credentials for commands"; `vaf secrets`; `/api/secrets`) are
addressed by the same shared key builder, namespace `secret`: a scope wins over a name, the
machine owner is the unscoped form. The owner's prefix `secret:` starts every scoped key too,
so a listing takes only the keys with no further segment; a tenant never sees the owner's
names and the owner never sees a tenant's. A direct consumer with no identity (the coder, a
workflow step, an automation) is the machine owner, which is the jail's rule for the same
lanes. `host_bash` (foreground and background) and `python_exec` hand a command exactly the
`VAF_SECRET_<NAME>` variables its text names, never the whole store, and scrub those values
out of what it prints before the model reads it; a background command's owner-only log keeps
the raw output and is scrubbed when read back. No route, command or prompt returns a value.
A value the person hands over in a chat is stored for the person the chat belongs to
(`store_credential` declares `user_scope_id` and `username`), and its removal from the chat
touches only that chat and that person's own sinks: the saved chat of THAT session and its live
record (`vaf/harness/live_view.py`), that person's channel store and word-suggestion corpus
(`vaf/core/forget_secrets.py`). A named limit: what already reached the Veyllo App (a line the
person wrote in the Veyllo App room, a reply, a message) stays on the device, because VAF has no
message that takes a delivered line back; the stored copies on VAF are scrubbed as above.
Before it is stored, a value in a credential phrase of a person's message or of a background run's own prompt is held for THAT chat's observers
only (`forget_secrets.hold_typed`, keyed by the session): every event of the agent's port, the
chat's reply frames, the last-interaction preview shown in the person's other chats (written
when the message arrives, so it holds the message itself) and a cross-chat excerpt of that chat
shown in another one carry `[redacted]` in its place, while the chat itself keeps the text. The `rag_results` frame,
which reaches every connection of the account, no longer carries the message it searched for.
Guarded by `tests/test_user_secrets.py`, `tests/test_forget_secrets.py` and
`tests/test_typed_credentials.py`.

### A person's SSH identity and servers are theirs alone

The `ssh` tool (`vaf/core/ssh.py`) keeps, per account, an OpenSSH key, its passphrase and the
list of servers that account confirmed: `~/.vaf/ssh/<account>/` (0700, the key 0600) and
the passphrase in the account's credential store under the namespace `ssh` (never listed as a
command credential, never handed to a command). `<account>` is trust's scope key, ONE
derivation for the folder and the passphrase's address: no scope and the machine owner's
scope are the owner (`default`), any other scope is its own folder. So a server one account
confirmed is new to the next, one account's key never logs in as another, and the machine
owner's `~/.ssh`, config and ssh-agent are used by nobody (`-F none`, `IdentityAgent=none`,
`IdentitiesOnly`); `host_bash` refuses `ssh`, `scp` and `sftp` for the same reason. The login
password is a credential of the person's own store, passed by NAME. NAMED BOUNDARY: an account
that also has `host_bash` can read files on this computer, the key folder included - it is an
account permission outside the file jail. The same holds for the surfaces: `/api/ssh`
(Settings, Connections, SSH) answers for the connection's own account and refuses an account
the tool is not enabled for; `vaf ssh` acts as the machine owner. Guarded by
`tests/test_ssh.py`.

The `ftp` tool keeps its confirmed servers the same way: per account under
`~/.vaf/ftp/<account>/` (owner-only, the same account key as ssh's), so a server one account
confirmed is new to the next, and the FTP password is a credential of the person's own store,
passed by NAME; `host_bash` refuses the FTP clients and `curl`/`wget` with an `ftp://` address
for the same reason ssh's are refused. The surfaces too: `/api/ftp` (Settings, Connections, FTP)
answers for the connection's own account and refuses with 403 an account the tool is not enabled
for; `vaf ftp` acts as the machine owner. Guarded by `tests/test_ftp_core.py` and
`tests/test_ftp_tool.py`.

Cloud DOWNLOADS follow the same rule. Both download actions wrote to
`Platform.downloads_dir()` - process global, so every tenant's download landed in the
owner's home, in one of the four roots the file routes serve. A tenant now receives a
`Downloads` folder inside their own project root; the owner keeps `~/Downloads`. Neither
that folder nor the project root may be a link: a tenant can write their own project root (a
sandbox environment mounts it read-write, the coder's shell runs in it), so `Downloads`, or
the root itself, can be a link to any folder on this computer, and `open_for_write` refuses
a link only at the file's own name. A containment check is not enough here, because a link
to another account's root, to `VAF_Projects` itself or to the owner's chat folders beside
the roots stays inside every enclosing folder and still writes (and overwrites) someone
else's files. One decision for every lane that delivers into that folder,
`session.get_user_downloads_dir`: the folder must be no link and resolve to exactly
`VAF_Projects/<uid8>/Downloads` as seen from the resolved `VAF_Projects`, and a link loop or
a plain file of that name is refused too. The cloud tool's `download` and `retrieve` refuse
with nothing written otherwise, and the sandbox browser's download sweep (below) delivers
nothing. A check alone is old by the time the bytes arrive: the cloud fetch and the
browser's container copy take as long as the file's owner wants, and the account's sandbox
can swap the folder for a link meanwhile (measured: another account's `main.py` and a
synthetic `~/.ssh/authorized_keys` were overwritten, files were created in another account's
chat folder and a synthetic `~/.config/autostart`). So each lane asks again right before
every write (the cloud download after its fetch, the sweep per file) and passes the answer,
the folder's real path, to `open_for_write(..., expect_folder=)`: the open compares the
opened folder handle's kernel path with it and refuses anything else, so a link swapped in
for `Downloads` or any folder above it is refused instead of followed. NAMED BOUNDARIES: on
Windows (no folder handles) the folder is compared before the open and the path's resolved
folder after it, and a file created elsewhere is removed again before anything is written
(best effort: a failed removal leaves an empty file there, and the write is still refused).
The second look resolves the path again, not the opened file, which leaves a link that is in
place when the file is opened and removed again before the second look unseen, and that
window is real, not narrow (with the Windows path simulated, a process swapping in a
tight loop got 3370 of 20000 writes through). The same window reaches VAF's own state for
every `open_for_write` on Windows, with or without `expect_folder`: the check for VAF's state
also asks the restored path; and the account can still
rename its own real `Downloads` folder after the open into a place it may write anyway, which
moves only its own file. Guarded by `tests/test_writes_do_not_follow_links.py` and
`tests/test_browser_interactive.py`.
  All jailed tools enter the jail through the shared `user_jail(...)` context manager, so the
  reset-in-`finally` cannot be forgotten in one of them. Which tools receive the identity at
  all is no longer a hardcoded list of names in the dispatcher: each tool DECLARES it via
  `BaseTool.identity_kwargs`, so a tool registered by an embedder is treated exactly like a
  built-in one. A key a tool does not declare is removed from the model's arguments, unless
  the tool lists it as its own parameter (then it is the model's argument, never the caller's
  identity), so an undeclared tool cannot be handed an identity the model chose. The chat
  lane's own keys (`_session_id`, `_session_workspace`, `_agent`, `hold`, `hold_session`) are
  removed too: `write_file` and `document_writer` take their chat as the declared
  `session_id`, so in a lane without the chat hook a model-written chat no longer records a
  file in, writes a document into, or announces one to another account's chat. A jail entered inside
  another keeps the intersection of the two: an inner
  root inside an outer one whole, an outer root inside an inner one as the overlap, nothing
  else (`_intersect_roots` in `vaf/tools/filesystem.py`). That is what lets a room turn
  somebody else woke run every file tool inside the room's shared folder alone
  (`narrowed_jail`), the account's own jail nested within it. Both `BaseTool` and `user_jail`
  are on the public surface (`from vaf import
  BaseTool, user_jail`); see [EMBEDDING.md](../EMBEDDING.md). Guarded by `tests/test_read_jail.py`.
- **Outgoing attachments enter the same jail, on every channel.** All six senders that take a local path - `send_mail`, `send_telegram`, `send_discord`, `send_whatsapp`, `send_veyllo_app` and `send_to_user` - declare `file_access = "write"`, so a non-admin can only attach files from their own tree. The mode is `write` although attaching READS: the mode names the root set, and `read` would make skill files shared by other users sendable out. Guarded by `tests/test_messenger_attachment_jail.py` and `tests/test_mail_config_and_jail_guards.py`.
- **The web file routes ask the same jail.** `_allowed_file_path` in `vaf/harness/web_server.py` is the one decision for every route that reads or writes a file for the caller: `GET /api/file`, the converters `/api/file/as-pdf` (Office files), `/api/file/as-html` (Word, PowerPoint) and `/api/file/docx-model`, the spreadsheet viewer's and grid editor's model `/api/file/xlsx-model`, `POST /api/image/describe` and the five save routes (`/api/file/save`, `/save-docx`, `/save-docx-native`, `/save-xlsx`, `/save-pptx`). A path must lie under one of four served roots (`Platform.served_file_roots`: Documents, Downloads, the data directory, the output directory), and for an admin (`caller_is_admin`) that is the whole answer. Every other account is additionally held to its own file jail through the framework primitive `vaf.jail_allows` - read mode for the read routes, write mode for the saves - so the web UI hands an account exactly what its agent tools may reach: its own `VAF_Projects/<uid[:8]>/`, the shared folders of its rooms and, for reading, its visible skills. The owner's Documents and Downloads and the data directory, which holds every account's stores and loads `custom_tools/*.py` as code, are out of reach. The agent's file tools do not write the data directory for anyone, the owner included (see the `is_safe_path` paragraph above); the save routes here remain an admin's own, authenticated way to save there. A save goes into the folder that was judged: the decision names the file's place without a link (`place_for_write`), judges that text, and `write_if_revision` compares the folder it opens with it. Below `VAF_Projects` the folder a caller names must be an ordinary one, for an admin too; behind a link in the place of an account's, a chat's or a project's folder nothing is saved and the answer is 409. Before this, the read routes served all four roots to every signed-in account with a hand-copied `VAF_Projects` ownership check on top, and the save routes asked no identity at all. An account whose token carries no scope is refused (the shared identity helper would fill in the local admin's scope). The decision refuses BEFORE it looks at the disk, so 404 against 403 no longer tells an account which files exist. Before anything touches the disk at all, a path longer than 4096 characters is refused with 400 (`is_overlong_path`, for every caller, the owner included, whose branch never reaches `jail_allows`), and a network share or a Windows device path (`\\host\share`, `//host/share`, `\\?\`, `\\.\`, `\??\`) is refused while it is still text (`is_remote_path` in `vaf/core/path_jail.py`, 403 for every caller, the owner included): on Windows, resolving such a path already opens an SMB connection to that host with the account's NTLM login attempt, so the root check came too late, and a Markdown picture `/api/file?path=\\host\...` in a reply was enough to trigger it. `Platform.normalize_path` has no other caller on request input (the trust store resolves the process's own folder; the workspace routes go through `vaf.contained_path`, which refuses every rooted fragment); `tests/test_remote_path_refused.py` keeps it that way. NAMED BOUNDARY: a drive letter mapped to a share and a link inside a served root that points at one are set up on the machine, not spelled by a caller, and are not seen. A home folder that is itself a share (a roaming profile whose home is `\\server\...`) puts Documents and Downloads on that share, so for such an account every file chip and picture answers 403; the file tools still reach those folders by name (`Documents`), because the caller did not spell the share. The WSL file shares typed as a path (`\\wsl$\...`, `\\wsl.localhost\...`) are UNC paths too and are refused on Windows; a Linux distribution's files are reached from Linux. The editor's draft moved with it, from the data directory into the chat's workspace (`drafts/entwurf.md`). The desktop window's native save bridge copies only from the same four roots and refuses when it cannot resolve them. `GET /api/download`, which served files inline and checked no owner, is gone. The routes hand out the file they judged: `_open_allowed_file` judges the path by the same rule and opens it in one step, and the answer of `/api/file` with its ranges, the converters (`as-pdf` gives its converter a private copy of that open file, removed afterwards), the workbook model, the edits of a grid save and the revision header (`X-VAF-Revision`) all come from that open file; a path that holds no judged file any more answers 404. As for the file tools, a file in a folder that may be entered but not listed (mode 0711) is not opened. The picture of `/api/image/describe` is read for the caller's account (`load_image`), and a research report shown in the Document Viewer for the account the chat belongs to (`_open_report_in_viewer`); without that chat, a deleted one included, the report is neither read nor shown. Guarded by `tests/test_file_routes_open_the_judged_file.py`, `tests/test_file_routes_account_jail.py`, `tests/test_file_read_routes_ownership.py`, `tests/test_attachment_page.py`, `tests/test_api_file_allowed_roots.py`, `tests/test_jail_allows.py` and `tests/test_remote_path_refused.py`.
- **A background lane writes only into a web chat the account owns.** A thinking question,
  its reminder and its re-ask, and an automation's handoff question are written into a chat
  named by a stored record or by the run; that chat is used only while it is a web chat of the
  account (`is_owned_web_chat` in `vaf/core/session.py`: not a thinking or messenger chat, not
  hidden, owned by the account, a chat without an owner counting as the local admin's). Both
  writers ask it under the chat's lock (`append_background_message(only_if=...)`); otherwise
  the account's newest web chat is used (`SessionManager.newest_web_chat`, same rule), and the
  record is re-pinned to it. Guarded by `tests/test_background_anchor_owner.py`.

### Automations (`vaf/core/automation.py`)

Each `AutomationManager` instance can be created with a `user_scope_id`; tasks are stored in `automations/` (global) or `automations/<user_scope_id>/` (per-user). Tasks carry `user_scope_id` so that when an automation runs (prompt-based or workflow-based), the agent and workflow engine use that scope: RAG/memory, calendar, messaging, contacts, mail, and automation notes/todos all run with the owner's credentials and data. The agent injects `user_scope_id` into automation tools (`create_automation`, `list_automations`, etc.) so new tasks are stored in the correct user directory. The CLI/scheduler uses an aggregated manager that loads from all scope dirs and saves/deletes/restores via the task's scope path.

**What a helper of an automation finishes later** carries the automation's account (`SubAgentTask.automation`, written by `run_task`, never taken from the helper) and is delivered to that account only, after asking whether it still has access; the chat a worker holds plays no part. Guard: `tests/test_automation_helper_results.py`.

**One ownership rule: `AutomationAccess`.** The unscoped `AutomationManager()` holds every account's tasks, and a root task runs as the machine owner, so no network lane may reach a task through it without asking who the caller is. `AutomationAccess(user_scope_id, user_role)` is that question: an admin (`is_admin_identity`: the role claim or the machine owner's scope) sees root tasks, its own scope and the machine owner's scope, which is exactly its automation list; every other account sees its own non-empty scope only. A caller with no scope (`None` or `""`) is the machine owner, the same convention as the tools' store chooser and the file jail; a scope that is present but blank after stripping is corrupt, never an admin, sees nothing and constructs no manager (`AutomationManager(user_scope_id="")` would be the global one). `get(task_id)` returns the task with the manager that holds it, or `(None, None)` for a foreign id and a missing id alike; `trash()` returns the trashed tasks the caller sees with the manager whose trash holds each, read from every store the caller's tasks can live in (its own scope's, and for an admin also the machine owner's scoped trash and the root trash, because the machine owner deletes its own tasks into its scoped trash). **The directory decides the account, never the record** (`_record_in_directory`): a task file belongs to the account whose directory holds it, a root file to the machine owner. A root file that names another account, or a scope with whitespace around it, is shown to the machine owner as switched off and to nobody else, so an edited or restored file never runs under an account it merely names. A task that carries a scope with surrounding whitespace is visible to nobody: the rule would read it stripped while `_path_for_task` uses the raw string. The lanes that ask it: the WebSocket `get_automations`, `update_automation` and `delete_automation` (`create_automation` writes only into the connection's own scope and refuses a connection without one); the agent tools `list_automations`, `read_automation`, `update_automation`, `delete_automation`, `restore_automation`, `list_trash` and the duplicate check of `create_automation`; the update action of an approved thinking-workspace handoff; the thinking review; `get_next_automation_run_utc`; and the calendar's `POST /api/calendar/ensure-daily-check-automation`, which looks for the caller's OWN daily check (asked without the role, since the check reads that account's calendar). Before this rule the WebSocket update and delete retried a miss on the global store with no check: measured, an ordinary account rewrote the machine owner's automation prompt and deleted another account's task by its 8-character id, and an unknown id answered differently, so the lane was an existence oracle (about 950 guesses per second on one socket). Guarded by `tests/test_automation_access.py` (real `/ws` attacks, the tools, a seeded fuzz of the classifier, and AST guards that fail a new automation command or tool that does not ask the rule). **Named boundaries:** the CLI, the TUI and the scheduler keep the global view (the machine owner at the terminal, who can read the store directly). When an admin's task lives in the global store, the 10-minute interval check runs there, so its refusal can quote another account's task name to an admin; that is the machine-wide scheduling rule, admin-only. The root trash is the one place where a record's account counts: deletes in the terminal used to move every account's task there, so one that names an account is listed for and restored by that account and the terminal, never by another account or an admin's tools (`_trash_task`).

**Background-run live-emit isolation.** A scheduled automation runs silently and must not surface in another user's live session. The run declares itself in its own context (`BackgroundRun`, kind `automation`), and there `_emit_to_web_ui()` is `False` (no status/context/retry emits); another account's chat turn in the same process keeps all of its own. Since a background automation agent has no web session of its own, a naive tool emit would fall back to the process-wide "current session" and could surface in whichever user's web session is currently active. To prevent this, a per-agent flag `agent._background_run = True` (set in `run_task`) is checked at both tool-card publish sites in `agent.py` so a background run publishes no tool bubbles (its `tool_start`/`tool_end` still reach event listeners, stamped `background=True`; a process-wide listener routes by the stamp's session and account and never to everyone). The flag is per-instance and therefore race-free. Tool start/end updates are not gated by `_emit_to_web_ui()`, because a thinking run publishes its tool cards for its own chat.

**A thinking run's state is declared per context, never in the process environment.** The thinking pass runs on a daemon thread of the web server process, which also hosts the chat worker that serves every account. It used to write six flags into `os.environ` for its whole duration; measured with the real run on a thread, another account's chat turn meanwhile resolved DeepSeek Auto to the pro model, lost its status and context-bar emits (`_emit_to_web_ui()` was `False`), had its own `update_intent` refused, and spawned its sub-agents with the thinker's provider; with two overlapping runs, the one that ended first stripped the other of its flags, and a request was stamped with the other run's id. The pass now runs in a context of its own (`_run_thinking_for_user` -> `_thinking_pass`) and declares itself there (`BackgroundRun`, `in_thinking_run` in `vaf/core/subagent_ipc.py`); every former env reader asks the call's context instead, the thinker's provider and model go to the run's own agent as `config_overrides`, and a sub-agent the run spawns gets the run in its own child environment (`BackgroundRun.child_env`, merged in `Platform.open_new_terminal`). The run's model calls are booked to its own lane and account, including the ones on helper threads: a thread or pool worker starts with an empty context (Python before 3.14), and a model call on one was routed like a chat and booked to the machine owner's main chat. In the code a run's model calls are made from (`vaf/core/agent.py`, `api_backend.py`, `completion.py`, `thinking_mode.py`, `vaf/tools/`, `vaf/memory/`) every such call goes through `run_on_worker` in `vaf/core/bounded_run.py` (or its wrappers `call_with_deadline` and `run_coroutine_on_new_loop`), which runs it in a copy of the caller's context; the raw thread, pool and executor starts left there make no model call or carry the context themselves, each listed with its reason in the guard test. A Front Office document learn runs on a plain thread on purpose (it outlives the request) and books under the account it learns for. Guard: `tests/test_thinking_run_context_isolation.py`, which runs a chat turn beside an active run in the same process. An automation declares itself with the same primitive (`run_task`, kind `automation`; guard: `tests/test_automation_run_context.py`). **Named boundary:** `VAF_COMPACTION_IN_PROGRESS` and the in-process `VAF_IN_WORKFLOW_TERMINAL` are still process-wide flags; while one is set, a concurrent DeepSeek Auto chat turn of the process also resolves to pro. Their conversion uses the same declaration. An automation sets no `VAF_NONINTERACTIVE`: its agent (`run_kind`) and its tools (`in_automation_run`) know from the declaration that there is nobody to ask, and a chat beside it goes on asking its person.

**One key for the machine owner.** The owner works under several names: no scope, `"default"` and the configured local-admin scope. `thinking_mode.scope_storage_key` turns all three into one, and every other account's scope stays itself; `scope_data_id` is the same for a folder name. `thinking_suggestions` files by `scope_data_id`, and `thinking_workspace`, `cost`, `trust`, `user_notifications` and `last_interaction` by `scope_storage_key`. Deliberately different, because a missing scope means something else there: the WhatsApp bridge and the mail tools (no scope is no account), revocations (a stop names whom it stops), the devices of the Veyllo App (a device always has an account) and reminders (`local`, written into records a later version has to find).

**Handoff bundle isolation.** When a background automation must ask the user something it cannot decide, it stores its full working history as a *handoff bundle* under `Platform.vaf_dir() / "handoff_bundles" / <user_scope_id> /<id>.json`, keyed by the scope id (aligned with `thinking_requests`). The linked tracked request and the bundle are written under the same resolved scope (`user_scope_id or local_admin_scope_id`), and both stores resolve the machine owner's aliases themselves (no scope, `"default"` and the configured local-admin scope; `thinking_mode.scope_data_id`, the owner test of the waiting record), so the owner's main agent finds request and bundle whether its turn carries the owner's scope or none, and any other account's scope stays its own directory: only the **same** user's main agent can load the bundle and continue the task; a bundle written for user A is unreadable for user B. See [AUTOMATIONS.md](../platform/AUTOMATIONS.md#silent-background-execution--context-handoff).

**Global slot limit:** A given time slot (same HH:MM + frequency, e.g. daily 08:15) may be used by at most **3 users**. If three users already have an automation at that slot, a fourth gets an error: *"Too many other users have already booked this time slot. Please choose another slot at least 15 minutes apart."* This avoids overloading the scheduler at popular times while keeping automations user-specific.

### Automation planner – notes and todos (`vaf/core/automation_planner.py`)

Notes and to-dos for the automation calendar are stored per user under `Platform.vaf_dir() / "automation_planner" / <user_scope_id> /`: `notes.json` and `todos.json`. The machine owner has one folder whatever name a caller gives them (no scope, `"default"` and the configured local-admin scope all resolve through `thinking_mode.scope_data_id`), so a note the agent saved in a turn without a scope appears in the owner's calendar. Entries under the owner's other names (`_default`, `default`, and the scopes the owner worked under before, as long as the account directory answers and no account has or had them: `claimable_owner_scopes`) are merged into that folder the first time the owner's planner is used: nothing is dropped, an entry whose id is taken by another one gets a new id, and a file that cannot be read stays as it is. Nothing is merged while `config.json` cannot be read, because the owner is not known then. When entries were taken over and their old file cannot be removed, changing or deleting an entry is refused until it can, because the next merge would bring the old state back; adding goes on. No other account's request triggers or sees the merge. A blank scope (`""`) is not the owner: it reads and writes `_default`, and those entries move to the machine owner with the rest, like everything saved without an account. All planner API functions take `user_scope_id`; the Web UI and agent tools use the same scope so that the calendar shows only the current user's data.

### Thinking workspace (`vaf/core/thinking_workspace.py`)

Thinking workspace data is stored per user under `Platform.data_dir() / "workspaces" / <scope_key> /`, where `scope_key` uses the same normalization as Thinking Mode (`local_admin_scope_id` -> `default`, otherwise user scope id). Tasks, run artifacts, handoff proposals, and approval archives are isolated by this key. Workspace path resolution is boundary-checked to prevent cross-scope traversal: a task id is one entry (`safe_entry_name` in `_task_root`), a file path inside a task's workspace goes through `contained_path`, and the WebSocket `approve_thinking_workspace_handoff` and `reject_thinking_workspace_handoff` check both client ids (`_handoff_paths`) and answer a refused id exactly like a missing handoff. Before this, both ids were joined unchecked: measured, a tenant's handoff id walking to `automations/<id>` rewrote the machine owner's and another account's automation file and copied it into the tenant's archive, the ok/"not found" answer told which ids exist, and a task-id walk approved another tenant's handoff; and the workspace file check was a string prefix comparison that let `../workspaceX/...` through. An approved handoff's automation action asks `AutomationAccess` for an update and refuses an action without an account (it never falls back to the global store). Named boundary: the approval lane carries no role, so the update asks the rule without one and a second admin's approved proposal reaches only its own automations, not the root and machine-owner tasks its list shows; narrower than the other lanes, never wider. An id longer than 128 UTF-8 bytes (the filesystem limit is in bytes, so a character count let short multibyte ids through) is refused before any filesystem call, and a filesystem error while the handoff is looked up also answers "handoff not found", because the error text names the server's data path, while a decision that could not be saved (or whose automation write failed) answers "handoff decision not saved", with no path either; a failure after the decision is saved is logged and never turns the answer into "not found". A handoff decided before answers "handoff already decided" and its automation action is not applied again. Decisions of one account are serialized by a kernel lock in its workspace (`handoff.lock`, released by the operating system when its holder dies), and an approval is claimed on the pending record, with the id a create will use, before its action runs, so neither two connections (the tray serves the app on two listeners) nor a retry after a failed save or a crash creates its automation twice: the retry reuses the planned create, while a claimed update is applied again with the approved values, which overwrites a manual edit made in between (the named boundary in THINKING_WORKSPACE.md); measured before, two threads approving one handoff created two automations in 150 of 150 trials, and a retry after a failed save created a second one. A reject wins over a claim that has not taken effect and finishes one that has, from the task it found on disk and without creating it again, answering "handoff already approved" with the approval's notification. A planned task file that exists but cannot be read answers "handoff decision not saved" and keeps the claim, never read as missing. The decisions run on a pool of their own (two threads), each worker held only for one attempt that does not wait for the lock, the lock wait on the event loop, and at most one decision per account queued or running, so a locked or busy account holds up neither another account's decision nor the event loop nor the executor other commands share (measured before: a free decision waited 4.97 s behind two locked accounts, 9.49 s behind one account's eight). An action whose field types are wrong is refused when the handoff is made and approved as "invalid automation action" when it is decided, so no error of the action itself keeps a handoff pending (an automation store that stays unwritable does keep a claimed approval pending, answered "not saved", until it can be written again). Named boundary: without the `filelock` package only the threads of one process are serialized. The reject reason is coerced at the boundary (a lone surrogate becomes `?`), and the handoff and notification files are encoded first and written atomically: measured before, such a reason emptied the handoff file and cut off the account's notification file, which then read as empty, so the next notification replaced every earlier one. The model's workspace tools answer an operating-system error with its reason only (`vaf.describe_error`). Guarded by `tests/test_automation_access.py`.

### Sandbox (`vaf/core/environments.py`, `vaf/tools/python_sandbox.py`, `vaf/tools/sandbox_test_runner.py`)

Code runs in the caller's own sandbox environment: `python_sandbox` and `run_tests` in the
person's scratch environment (`vaf-env-<scope hash>-scratch`), the environment tools in the
temporary or project environments the person created. Each is a container of its own,
labelled with its owner, running non-root on a network of its own. Another person's
environment answers like a missing one, and an admin may list and delete it but never run
code in it. A run without a scope belongs to the machine owner; with no owner configured it
is refused. There is no shared "no scope" container.

Before the sandbox environments, every account shared one container (`vaf-sandbox`, root), and the runs were
kept apart only by directory names under `/tmp`: a concurrent run could list and read another
account's working directory and copy files out of it through `export_files`. See
[SANDBOXING.md](SANDBOXING.md#sandbox-environments).

### Browser agent session store (`vaf/tools/browser_agent.py`)

The persistent cookie/login store for the browser agent is keyed by user scope at `~/.vaf/browser_sessions/<scope_seg>/<session>.json` (not the old flat shared path), so one user's saved logins are never readable by another even on the same OS account. The files are encrypted at rest (`vaf/core/data_files`, see [ENCRYPTION_AT_REST.md](ENCRYPTION_AT_REST.md)); the agent lane stages a decrypted owner-only temp beside the store for the duration of a run, because browser_use reads and auto-saves the handed path itself, and folds it back encrypted afterwards. The agent injects the caller's `user_scope_id` for `browser_agent` calls and propagates it to the killable child process via the `VAF_USER_SCOPE_ID` environment variable, so the child writes and reads under the correct per-user store. See [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md).

The run's step lines (browser-use's "Next goal" and actions, which name what the page shows)
reach only that run's browser window. browser-use logs every run to one process-wide logger
and every run's capture hangs on it, so two runs that overlapped in one process (the per-user
pool, the server serving several accounts) each sent the other's lines to their own session.
Each capture now takes only the records logged in its own run's context (`_STEP_RUN`, set in
the run's task before the agent task starts; a record from a thread outside any run goes to
nobody). They do not reach the tray's debug log, which every account's runs share: the
`browser_use` logger passes only WARNING and above on to the root logger. Guard:
`tests/test_terminal_text.py`, two overlapping runs and the tray log.

### Interactive browser (`vaf/core/browser_interactive.py`)

**The default is a partition.** `browser_pool_max` (default `"auto"`, admin-only: as
many as free memory holds at 2 GB each, at least 2 where memory allows, at most 16)
gives each user scope the pool can serve a browser CONTAINER of their own, with its own
profile volume and its own docker network - see the pool bullet at the end of this
section. Everything in between describes the SHARED container, which is what the pool
falls back to: for everyone beyond what the pool can serve, and whenever the pool
cannot serve (free memory below `browser_pool_min_free_mb`, docker unreachable, the
shared container missing as the image template, or `browser_pool_max` set to `0`). On that container the interactive
browser and the agent drive the same Chromium, and the isolation is a lease, not a
partition:

- **One lease at a time**, bound to the `user_scope_id` of the WebSocket CONNECTION
  (never the message). A different user asking while a lease stands gets `busy`,
  deliberately without learning whose lease it is; only an admin may evict. With the
  pool serving, a second user does not reach this arbitration at all: they get their
  own browser instead of `busy`.
- **Handover wipe, verified and fail-closed:** when the browser changes hands to a
  DIFFERENT scope - an interactive lease, an agent run (`stop_for_agent_run` carries
  the run's scope), a `render_check` probe (`hold_for_probe`, the agent run's
  handover with its jar kept), or an owner nobody can vouch for - the whole
  Chromium profile is wiped before the new scope's stored logins are optionally loaded:
  cookies, every site's stored state, history, Chromium-saved passwords, autofill,
  bookmarks, downloads, the HTTP disk cache and the NSS certificate/key database
  (client certificates AND their private keys) die together. The wipe is VERIFIED (the
  supervisor's consumption of the wipe marker is confirmed), and a handover whose
  wipe cannot be confirmed is REFUSED - no lease, no run, a
  `browser_handover_failed` security event - instead of proceeding over the previous
  holder's state (a refused probe opens nothing and answers an error). This is not
  configurable.
- **Whose state the profile holds is one record for every VAF process**
  (`vaf/core/browser_jar.py`). The shared container is driven from several processes:
  the web server (leases, chat runs, the main agent's `render_check`), a coder child
  (its `render_check`, a piped child process in the web UI), a spawned browser agent
  child (workflows) and the terminal app. Each has its own manager, and a manager's
  memory of the owner used to be all a lane checked: measured with two processes, a
  coder child's render wiped the profile under a person's live lease and pointed their
  tab at another user's page, the web process skipped the wipe after a child's render
  so the child's mirrored files sat in the next person's file picker, and a spawned
  run left its logins to the next lease of another scope. Every handover now reads the
  record's owner, a scope HASH bound to the container instance and its last start, and
  wipes for anything the record cannot vouch for: no record, one without its format
  tag, one for another container or an earlier start of this one (a restarted stack
  starts unknown), or a handover cut short - the owner is cleared before the wipe and
  named only after it is confirmed. The container survives restarts of VAF, and the
  record is how a restarted process knows whose state is in it. The record also lists
  who holds the browser now, one entry per lease, run or probe with its process's pid
  and a mark of when that process started (on Linux the boot-relative tick count from
  `/proc/<pid>/stat`: psutil's start time follows the wall clock, and a clock step of
  15 ms once made every live holder of the web server look gone to the processes
  started after it): a live holder of another process makes a probe answer busy, a
  lease or a run wait out a probe there (up to 60 seconds) and refuse anything else,
  and an entry whose process is gone, or whose pid now belongs to another process, is
  dropped, so a crash never locks the browser. A run stopped while it waits releases
  its claim when the claim lands. It lives on the host and not in the container,
  because only the host can tell whether a process is alive, and because a marker
  inside the container would be written by the browser user, the account a
  compromised page runs as. Hashes, pids and timestamps only, owner-only, written
  under the same cross-process lock and through the same atomic writer secure_store
  uses. A record file that exists but cannot be used (unreadable, not JSON, without
  the format tag or with another one) is never read as "nobody holds the browser"
  and never overwritten: the shared browser answers busy and refuses a change of
  hands until the file, which the `webui` log names, is removed with VAF stopped.
- **The same scope, and serialised handovers.** A non-persistent agent run of the SAME
  scope still gets a quick scrub (its documented promise is a clean start;
  `VAF_BROWSER_SCRUB=full` deepens that to the verified profile wipe, which here does not
  refuse the run when it cannot be confirmed). Saved logins
  live in the same per-scope storage-state files as the agent's persistent sessions,
  above. Within a process, concurrent handovers are serialized by a dedicated mutex,
  so two starts can never interleave their wipe-and-restore sequences on the shared
  jar; across processes the holder record above does the same. A probe holds the
  mutex and its record entry until it has rendered and parked the page, and takes
  both without waiting (a held mutex, a lease, a run - queued at the browser's
  concurrency gate or driving, each one counted until it ends - a spawned agent run,
  or any holder in another process answers busy): a lease or a run that started
  between its wipe and its navigation would otherwise get its jar restored under the
  page the probe reads. The same count refuses an interactive start while any run of
  that browser is queued or driving - checked when the start begins and again in the
  lock step that installs its lease, so a start still in its handover when a run
  began is refused as well; it used to be one flag, and the end of the first of two
  queued runs cleared it, so the second drove while another person's start and a
  probe were let in. A run on a pooled browser registers that browser's manager
  before its first hook, so it is counted on the browser it drives, never on the
  shared one.
- **Stream access is a per-lease ticket in the URL path** (`/api/browser-vnc/t/<ticket>/`),
  validated on every asset request, at the stream websocket's connect, and on every message
  the stream relays in either direction. When the lease or the run's watch grant ends (a
  stop, a takeover, a newer window, an admin, the run's end, the account's revocation), its
  open sockets are closed with 4403 at once, and a quiet one within half a second; a revoked
  account's watch grant ends with its run, which the revocation stops within seconds, and the
  account gets no new lease, not even from a start that was already under way
  (`STREAM_RECHECK_S`); no frame or keystroke crosses after the end. Measured before the
  check: an open socket kept streaming after every one of those ends, each frame showed the
  next holder's browser, and its input reached that browser. The grant is this process's,
  and it is dropped before its holder entry in the cross-process record is released, so
  another process can only become the next holder, never take the browser under a grant
  still live here. The run's watch grant is minted only after the run's handover: before
  it, the browser still shows the previous holder, or a page check of another process the
  handover waits out, and a watch socket granted that early received that page check's
  frames. The path is auth-middleware-exempt for the same reason the A2A room seat
  lane is: the credential is in the request itself.
- **The old profile residual is closed; what remains is named.** History, Chromium-saved
  passwords, autofill, bookmarks and the HTTP disk cache used to survive a quick-mode
  handover on the shared container; the mandatory verified wipe above deletes them with
  the profile on every change of hands, on every lane that drives that browser (lease,
  agent run, `render_check` probe), so the next holder inherits nothing. The
  password manager itself is pinned ON by managed policy - deliberate: agent runs and
  interactive re-login depend on it, and cross-user isolation is carried by the
  mandatory scope-change wipe (shared container) and per-user profile volumes (pool),
  not by disabling the feature. A policy rather than a profile preference, because the
  wipe now deletes preferences at every change of hands, and because a stray toggle in
  the browser's own settings had silenced it once already. Note the at-rest weakness
  underneath: with no keyring in the container Chromium uses its `basic` password
  store, so saved passwords belong on a dedicated per-user instance, never on the
  shared fallback. Its saved passwords therefore live only until the next
  cross-user handover on the shared container, and indefinitely on a dedicated pool
  instance. What remains on the shared container is named in `hand_jar_to_run`: a
  second VAF installation under another OS account that drives the same container
  keeps a record of its own - the pool is the answer to that. For an admin deciding
  whether to allow two browser tasks at once (`VAF_BROWSER_MAX_PARALLEL` above 1): the
  shared container still serves one account at a time. Its fair queue admits a task
  of another account only once the running tasks have ended (`one_key_at_a_time` on
  `vaf.ResourceQueue`), so it waits there, up to 120 seconds, and no later task of
  the running account overtakes it. The tasks that do run at once are one account's
  and use one saved login session (a clean-start task, or a task of another session,
  waits too, because a clean start clears the jar and a session is saved back from
  it); they share that session's jar, and a Stop that escalates to the container
  restart ends both. Because the tasks of two accounts never overlap, the jar and the
  workspace mirror are never shared between two accounts at the same moment (measured
  before: the second account's handover wiped the profile under the first task, and
  the first task's downloads were swept into the second account's folder). A task's
  end sweeps the Downloads only when that task held the browser, to the account of
  its own handover and while its entry still keeps every other holder out; a task
  that never held it (handed to a spawned child, refused because another process
  holds the browser, stopped before its handover) sweeps nothing, so a run of another
  process and another account never has its downloads delivered elsewhere. Each task
  holds an entry of its own in the cross-process record, so other VAF processes see
  the browser busy until the last one has ended, and the end of one task neither
  refuses another that still waits for its change of hands nor releases its entry. A
  task whose Chromium is relaunched under it (a wipe, a crash, a restart) does not go
  on in the new browser: measured, the old DevTools address answers 404 on the
  relaunched Chromium and browser-use's reconnect attempts fail, so the task ends with
  an error. A task that is stopped during its own change of hands from another
  account is refused, fail-closed: if the stop lands before the browser's record of
  whose state the profile holds was cleared, that record still names the previous
  holder; if it lands after, it names nobody. Either way every account the record does
  not name wipes the profile first on its next use of the browser.
  Downloads are not a residual: finished ones are swept to their owner's
  `VAF_Projects/<uid8>/Downloads`
  through the threat funnel (origin `browser_download`), only while that folder is an
  ordinary one (`get_user_downloads_dir`, asked again before every file and held to by the
  open's `expect_folder`, see the cloud downloads above) and through `open_for_write`, never
  through a link at the file's name; a scope change purges the
  container folder unread instead of delivering a previous holder's files onward. The
  workspace MIRROR (`/home/browser/Workspace`, the upload lane) is treated the same
  way: it is the holder's own files by construction, it is purged unread on a scope
  change so the next person can neither read nor upload it, and the profile wipe wipes
  it with the profile. A `render_check` of a project file mirrors into it too; the
  probe takes the jar first and mirrors after its handover, so its files are the
  probe's scope's in the record every process reads, and leave with the next change
  of hands, in whichever process that happens. Before, the probe left the jar on the
  previous owner (in its own process, and in every other process always), whose next
  lease saw no change of hands and purged nothing, so the probe's files sat in that
  person's file picker.
  Nothing of one holder's moves in or out of the shared container once the next
  holder's handover has begun. Two kinds of work count as transfers:
  - the transfers a holder starts while it holds the browser: a janitor tick's
    download sweep and workspace mirror, and a run's mirror (which runs in an executor
    thread a Stop does not wait for). Each registers under the manager's lock, and only
    for the scope that holds the browser at that moment;
  - the work a holder does on its way out: a lease's stop exports its cookies, parks
    the pages and drains its downloads; a run's end drains the run's downloads. This
    tail is registered in the same lock step that ends the lease or the run, before
    anyone else can see the browser free.

  A lease's stop and a run's end give up their entry in the holder record (the entry
  that keeps every other process out) only after the registered transfers have ended.
  A change of hands in the same process, which that entry does not keep out (a lease
  claim of the same process answers with the existing entry), waits for them before it
  takes the handover mutex, for up to 30 s. A transfer still running after that is
  answered `busy` with the reason `transfer_running`: nothing was wiped or refused for
  safety, so no `browser_handover_failed` event is written, and the person can try
  again. While transfers run, a release hands its entry to the last of them in the
  same lock step that finds them, before it waits, and only that transfer gives the
  entry up, once, when it ends; a start that gave up its 30 s wait and claimed the same
  entry therefore cannot release it on its way out. The release itself waits up to
  330 s (above the mirror's 300 s extraction timeout) for that to happen and then
  returns either way, so the browser stays busy rather than changing hands under a
  transfer. Claiming an entry and recording it as the lease's own, and checking that
  an entry was not claimed again and releasing it, are each one step under a
  process-local mutex, so a release never takes the entry a new lease has just been
  handed.

  So a previous holder's files cannot land in the next holder's browser after the
  purge, the next holder's downloads cannot be delivered to the previous one, and the
  previous holder's cookie export cannot read the next holder's restored cookies.
  Before, the janitor read the lease and then copied outside every lock, and the stop
  ran its tail after it had cleared the lease: with a slow mirror, a slow sweep and a
  slow cookie read (the pinning tests in `tests/test_browser_interactive.py`), a
  person's files landed in the next person's file picker, the next person's download
  was delivered to the previous person, and the previous person's storage file kept
  the next person's session cookie.
  Named boundary: an admin who evicts another person's lease ends it inside the handover
  mutex, so that start waits there for the evicted person's transfers (at most the
  330 s above).
- **The genuine partition is the per-user pool** (`browser_pool_max`, default
  `"auto"`, at least 2 where memory allows, admin-only, overridable by
  `VAF_BROWSER_POOL_MAX`; see the pool
  section in [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md)): each user scope gets a
  browser container with its own profile volume AND its own docker network, so nothing
  is shared with anyone and users browse in PARALLEL; hand-over scrubbing then only
  guards the shared fallback container, and a dedicated
  instance is never scrubbed or profile-wiped. An instance keeps the settings of its
  `docker run` for life, so on adoption its proxy, timezone and Safe Browsing key are
  compared with the current ones and a drifted instance is recreated on its own volume
  (a per-user browser created before a proxy was set kept browsing direct). More free memory under `"auto"`, or a
  higher fixed `browser_pool_max`, raises the number of people who are partitioned rather than scrubbed, which is why the residual
  above is a property of the fallback and not of the product. With the pool active,
  every fallback onto the shared container is recorded as a `browser_pool_fallback`
  security event, and `browser_pool_strict` (admin-only) turns the fallback into a
  refusal: no dedicated instance means busy, on every lane - the setup for
  deployments where two users' sessions must never meet. The per-instance network is load-bearing
  rather than tidiness: inside the container CDP listens on 0.0.0.0 with NO
  authentication (safe only because the host publishes it on loopback), so on one
  shared bridge a page in user A's browser could dial user B's container directly.
  The KasmVNC stream on the same container now requires a credential VAF holds in
  its keyring, which closed a real gap: it accepted any Origin, so a page in the
  user's ordinary browser could read the framebuffer AND inject key and pointer
  events (measured, and measured again as refused afterwards). CDP has no such
  page vector - it rejects any Origin - so for THAT half the network isolation is
  the whole defence. Container, volume and network names carry a scope hash, never the scope.
- **Container hardening, both lanes:** the compose service and every pool instance
  start with `cap_drop ALL` + `cap_add SYS_CHROOT`, `no-new-privileges:true`, and the
  seccomp profile `docker/browser/chromium-seccomp.json` (Docker's default plus the
  user-namespace syscalls), which is what lets Chromium run WITH its own sandbox
  inside the container instead of `--no-sandbox`. A renderer exploit from a malicious
  page therefore meets Chromium's namespace sandbox first and a capability-stripped
  container second. Pinned by `tests/test_browser_entrypoint_supervise.py` and
  `tests/test_browser_pool.py`; details in
  [BROWSER_AGENT.md](../agents/BROWSER_AGENT.md).

## 6. Connection-Level Isolation

### WhatsApp

Each user runs a **separate Node.js subprocess** with its own authentication directory (`~/.vaf/users/<username>/whatsapp/`). The linked account is that user's agent number; there is no fallback to another user's credentials (two Baileys sockets on one credential set evict each other). The sender loop stores outbound messages in the same per-scope message store as the inbound lane, so the read tools and the window's own state see one conversation per scope.

**A request uses only its own account's process.** Every lane that writes to a Node process (the sender loop and `send_whatsapp`, the chat list and its sync, history, avatars, names, LID mappings, the connection check) asks one helper, `whatsapp_bridge._process_for`: the account's own process, or the process started for the same scope under another name (the same account under another spelling), however many run, and otherwise none. This sentence used to say the sessions were "completely isolated at the process level" while twelve hand copies took the only running process whoever it belonged to: measured, an account without a linked WhatsApp sent from the admin's agent number and listed the admin's chats. An account without its own process now gets "No WhatsApp process runs for this account" and an empty list. A request that knows its scope carries it to the sender loop (the reply lane, the agent's `send_whatsapp`, the dashboard's send) and is held to it on both steps: a process started for another scope is refused even when its name matches, because a name can be a caller's default rather than the account's. Measured before that: a non-admin's notification that arrived without a name was read as `username or "admin"` in `send_to_main_messenger`, resolved the admin's registered number through a whitelist lookup that matched the scope OR the name "admin", saved that number as the non-admin's own endpoint, and went out through the admin's process to the admin. Now the delivery resolves a missing name from the scope (`resolve_caller_username`, as the old reminders, the thinking nudge, the thinking question, the speaker question and a direct call of the `send_whatsapp` tool do too), the registered-number lookup with a scope matches that scope only, and a scoped caller without a name neither reads nor writes the endpoint stored under the name "admin". A send without a scope is the local admin's lane: `config.messenger_lane_identity`, read like `is_local_admin_lane`, gives a request with no scope (or the admin's) and an admin name (empty, the literal "admin" the Discord bridge enqueues, or the admin's own name) the admin's own scope and name, and `send_to_main_messenger`, the endpoint reader, the reply check, the queue item, the file-IPC request and `_process_for` all see that scope and name; a send without a scope that names any other account, or an unknown name, is refused (the confirmation path answers "a request without an account acts only for the local admin") and nothing is queued. Measured before, with the local admin registered as "dana" and an ordinary account B registered as "admin": the Discord bridge's `send_to_user` and reminders saved by older versions went out through B's process, in both Inbound states when the admin's entry was filed under "admin", and in 8 of 8 shapes where B had no whitelist entry at all; now 0. Every lane names its account's scope, and a request without one gets no process: the read and sync lanes (the chat list, history, avatars, names, LID mappings, the connection check) pass the signed-in account's scope (`request_account`), the bridge's chat-sync loop and the reconnect check each process's registered scope, and `tests/test_whatsapp_process_ownership.py` refuses a `_process_for` call in `vaf/` that names none. Measured while those lanes still asked by name alone: a deleted "bob"'s process, still registered under "bob", answered a NEW account "bob" on every read lane (its chat list, history, avatars, connection check), and with the account directory unreachable an account "Straße" (and "STRASSE") reached the local admin "strasse"'s process, because the one-process fallback compared against the scope the NAME resolved to. Endpoints the old lane stored wrongly are repaired on read: `messaging_connections.get_whatsapp_chat_jid` never returns a stored JID whose number (a LID read through the lane's own map) is ANOTHER account's registered number. Two kinds were left behind: (a) a non-admin's scope key holding the admin's number, and (b) the name key "admin" holding a non-admin's number, which the lane without a scope (old reminders) returned even while the admin had a scope key, as long as it read the literal "admin". Both keys a lookup consults are checked on every read; a foreign JID in a key the lane owns is removed before anything is sent, recorded once as `owner_endpoint_reset`, and the lookup uses the other key's chat if one survived, else the account's own registered number, else nothing (delivery then goes to the web UI). Whose a number is comes from the whitelist by scope; an entry without one is the local admin's only under the admin's name and nobody's otherwise (the bridge reads a scopeless entry under "alice" as Alice's by name), and a number the lane registered itself is never foreign. A name key another account holds (a background lane that passes the local admin's name) is not read, never cleared and never written: its value, even an unregistered self-chat, is that account's. The admin's lanes read the admin's own scope key and own name key, never the literal "admin" unless the admin is named so; while they read "admin" as an alias, an admin's entry filed under "admin" made that key the admin's while B's lane owned it too, and the two lanes reset each other's saved chat on every read (12 `owner_endpoint_reset` events in 10 alternations before, 0 now). The registered-number fallback matches by scope only, the admin's lanes included. Named boundaries: (1) a whitelist entry without a scope (written by hand, or by a settings save of an older version that stored the Connections page's copy of a number it had just added, `{phone_number, vaf_username: null}`) is the fallback of no lane, and filed under "admin" or no name on an install whose admin has another name it is not the admin's registered number to the bridge's reply check either (`_get_allowed_phones_for_user` matches the account's name or scope), while an ordinary account named "admin" matches it by name. The repair depends on the number: if it is the admin's own, edit the entry so it carries the admin's scope AND the admin's own username (with the scope alone, the name "admin" still matches that account); otherwise remove it, since under the admin's scope the fallback by scope would pick it, first in whitelist order, and send the admin's notes to that number. Registering the number again on the Connections page is not enough: it leaves the old entry in place. The lookups before this change did not find such an entry either; matched as the admin's, first in whitelist order, it took the place of the admin's own scoped entry, whatever number it held. Not a boundary any more: a number an admin registers for another account belongs to that account. `POST /api/whatsapp/whitelist/add` resolves the user name the admin typed (`config.account_for_username`, off the event loop: the exact name decides, a casefolded match counts only when one account has it, since the account store kept names unique with `lower()` only before, and such rows remain: "Straße" can exist next to "strasse"), refuses an unknown, inactive or ambiguous name (404) and a `user_scope_id` that is not the named account's (400), refuses an account that is not an admin when it names anybody else by name or by scope (403), and the one writer `channel_pairing.pair_whatsapp_number` changes only the entry filed under the target account's scope, never one it matches by name. Measured before, with the local admin "dana", Alice and an ordinary account B registered as "admin": the route filed a number registered for Alice under the admin's own scope, so every lane of the admin, the ones without a scope included, sent the admin's notes to it and Alice's lane got nothing (row A); its update loop matched by scope OR name, first in whitelist order, so the same call overwrote the admin's own entry (B) or moved Alice's (C), and B, registering its own number, overwrote the admin's entry filed under "admin" (H). Entries older versions filed that way are moved to the account they were registered for each time the WhatsApp bridge starts (`channel_pairing.refile_whatsapp_owner_numbers`, before any process reads the whitelist; a removal instead when that account already holds the number), each move logged as `channel_unpaired` for the account it was filed under plus `channel_paired` for the account it belongs to; the admin's saved chat holding such a number is then reset once by the endpoint reader. Not moved: an entry under a non-admin's scope with another account's name (a hand edit of unknown intent), one under the scope of an account that is no longer an admin, one under the ambiguous name "admin" (boundary 2), one whose name matches two accounts only by casefold, and one whose name casefold-matches the account it is filed under (with twins such as "Weiß" and "weiss" an admin's own entry cannot be told from one registered for the twin). Measured before: a lookup that took the first casefolded match in directory order filed numbers under whichever twin the directory listed first and moved a second admin's own entry to the twin; a seeded fuzz now plays every world with twins in both directory orders and requires the same answers, whitelist and events. A settings save racing the refile can undo a move: the save reads the config outside the lock and writes back the whitelist it read, so the entry returns to its old place while the log says it moved, and the next bridge start moves it again. No number is lost or filed anywhere new; `_drop_self_number_from_whitelist` writes without the lock as well. Both are the race of every writer outside the request handlers and are not closed here. An entry an admin registered for an account that was deleted and whose name was later given to a new account moves to the new account; the entry carries no date to tell them apart, the bridge's reply check already admitted that number for the new account by name, and the `channel_paired` event names it for an admin to remove. Pinned by `tests/test_whatsapp_owner_registration.py`, with a seeded fuzz whose oracle is the generator's own labels. (2) Two accounts filed under ONE name (an ordinary account literally named "admin", or two entries of different scopes given one name by an admin's hand): that account's lane reads its own name key, which older versions also wrote the admin's scopeless chats under; a value there that is the admin's registered number is dropped as foreign, while one that is no registered number (the admin's old self-chat, an unmapped LID) is returned to that account until its own first message overwrites the key (`_whatsapp_name_is_lanes`); the store cannot tell two accounts under one name apart. A JID that is no registered number is kept, as before. Pinned by `tests/test_whatsapp_owner_endpoint_repair.py`, with a seeded fuzz whose oracle is the generator's own labels and whose second pass over every caller must stay silent, and by `tests/test_whatsapp_scopeless_lane.py`. A WhatsApp route, and every Telegram route that acts for an account, refuse a sign-in that carries no scope or no name (`request_account` in `vaf/auth/caller.py`) instead of reading it as the local admin. Pinned by `tests/test_whatsapp_process_ownership.py`, which also requires that a process is picked in one place and that the one-process condition exists nowhere, and `tests/test_whatsapp_nameless_delivery.py`.

**A LID binding acts on its writer's lane.** A binding says which number a WhatsApp LID chat is, and the number decides the sender's lane (the registered main-user number is the owner, with every tool). An admin's binding goes into the shared map every account's bridge reads (`whatsapp_config.lid_to_e164`); anybody else's into `lid_to_e164_by_scope[<their scope>]`, read only by their own lane (`contacts_store.whatsapp_lid_map`, the one reader). The pairs WhatsApp tells a bridge follow the same line (`contacts_store.learn_whatsapp_lid`): an admin's bridge writes the shared map, anybody else's `lid_learned_by_scope[<their scope>]`, because WhatsApp also passes on what that account's phone has in its address book. Measured on the single shared map: a non-admin's assignment gave a stranger the admin's owner lane, and sends to the admin's number went to that stranger. "Only to your own whitelist number or contact" would not have helped: both are the caller's own word. The dashboard no longer guesses a binding on a GET, the send path matches a LID by the exact number (it matched by suffix), and a non-admin's whitelist remove takes only their own entry. The pause after a reply typed on an agent's phone is per account as well (`owner_control_by_scope`): the same person can be a contact of two accounts, and one account's reply says nothing about the other's agent. Bindings made and pairs learned before this rule stay in the shared map, because nothing recorded whose they are; the security log's `channel_paired` events (`path` = the LID) say who made each one. Pinned by `tests/test_whatsapp_lid_binding_rights.py`; which caller may drive each channel route that writes owner-relevant state is declared and probed in `tests/test_channel_route_write_rights.py`.

**Starting and stopping is per account.** `POST /api/whatsapp/start`, `/stop` and `/restart` take no `require_admin`: they branch on `caller_is_admin` (`vaf/auth/caller.py`). An admin (the tokenless desktop included) drives the whole bridge, and an admin's Start into a running bridge also starts every switched-on, linked account that has no process yet. Anybody else drives their own account's process only, named by their sign-in (`request_account`; no body or query parameter is read): `whatsapp_bridge.start_account` starts it only when the account is linked, its own switch is on and the sign-in's scope is the account directory's (400 otherwise), and `stop_account` stops it without touching the bridge or any other account. Stop and restart are held to the sign-in's scope as well as its name, and a restart stops nothing for an account that could not start again: measured before that, an ordinary account whose name equals the local admin's (created before `create_local_user` reserved "admin" and `local_admin_username`) stopped the admin's process through both. The status's `running` asks with the scope too. The routes cannot simply be admin-only, because a newly linked ordinary account's process then had no way to start but a restart of everybody's. Measured before, with a signed-in ordinary account whose login and switch were present while the admin's process ran: its Stop ended every account's process, its Restart restarted all of them, its Start answered "already running" and started nothing for it, and the status reported `running: true` without a process of its own; `running` is now the caller's own process. An expired session stops its own account's process only and turns no switch off, the local admin's included; it used to stop the whole bridge and switch it off for everybody. Each account's switch is its own and gates nobody else's process: `PUT /api/whatsapp/switch` (every account, admins included; the account is the sign-in's, no body or query field names one) writes the caller's own switch and then starts or stops the caller's own process, so neither the local admin's switch-off nor a second admin's ends another account's WhatsApp (the toggle used to call Stop, which for any admin is the whole bridge), and the global `whatsapp_config.enabled`, the local admin's own switch, no longer gates anybody else's start. The spawn gate (`whatsapp_bridge._account_may_start`, asked under the lock every spawn and every stop holds) asks the account's own switch, so a start that raced a switch-off leaves no process. The reconnect worker restarts only an account that still has its own registration, never one its owner stopped. Every spawn and every stop runs under one lock, the bridge's shutdown included, so no account gets two Node processes on one login and none outlives the bridge, with one named boundary: a process that survives the kill as well (one SIGKILL cannot end) stays registered, after an account's stop and after the bridge's shutdown alike, so no start puts a second Node next to it. Every process VAF ends (an account's stop or restart, the bridge's shutdown, a replaced registration) is retired before the terminate, a mark on the process object that a later process under the same name can neither inherit nor clear: its readers drop the next line they see, no lane sends through it, and a start of that account fails until it has ended, as does a start under a name whose live process belongs to another scope. Measured before: a `qr` line Alice's old process still held in its pipe stopped her NEW process after her own restart, because the expiry handler stopped whatever was registered under the name; it now acts only while the process that wrote the line is still the account's registration, so even a line whose dispatch began before the retirement cannot end the replacement. Named boundary: other events of such a line (a message, a chat list) can still be handled once. A whole restart waits for the shutdown to finish, the processes it is still terminating included, and answers failure when it overruns its deadline. Named boundaries: an admin keeps one account's WhatsApp off only by deactivating the account (Settings, Users); an admin's Stop of the whole bridge holds only until that account starts its own (its switch, Refresh or Start bring its process up, into a stopped bridge too), because no route writes another account's switch. A settings save that turns a switch off leaves a running process up until its next stop. Pinned by `tests/test_whatsapp_account_process.py` (with a seeded fuzz of the spawn gate) and the `PROCESS_RULES` table of `tests/test_channel_route_write_rights.py`, which declares and probes who may drive every route that starts or stops a bridge.

**A WhatsApp login belongs to one account, from its link to its end.** The login is a folder keyed by the account NAME (`users/<name>/whatsapp`), and the bridge runs every linked folder whose name resolves to an active account, so the name may stand for exactly one account for as long as anything is stored under it:
- *One name, one account.* What a new account may be called is decided in one function, `check_account_name` in `vaf/core/account_names.py`, which every door asks (the user manager, the first-run page, `vaf setup`, `vaf.check_account_name` for an application built on VAF); each refusal carries a `code`. A new account is refused (409 `username_taken`) when an existing account's name has the same `path_jail.portable_name_key` (NFC, casefolded, NFC again), and an account other than the first admin is refused (409 `username_reserved`) "admin" and the local admin's name in any case or Unicode form (`config.is_local_admin_name`, which also decides a scopeless messenger lane and a directory name). Measured before: the check compared SQLite's `lower()`, ASCII only; of Strasse/Straße, sam/ſam, weiss/Weiß, a composed and a decomposed "josé" and ΣΟΦΟΣ/σοφος it called 0 of 5 the same name (the key: 5 of 5), and each pair is one folder on Windows or macOS. It is refused, too, when it differs from another account's name, or from a deleted one's whose data is kept, only in dots, spaces or other signs (409 `username_taken`). A new name has 2 to 50 characters (400 `username_invalid`, with the numbers in `params`), so a folder set aside has room for its suffix. And it must be one folder name on every system (400 `username_characters`): `path_jail.portable_entry_name` leaves it unchanged, it has at least one letter or digit, no character nobody can see (`terminal_text.unseen`), and does not begin with `scope_`; `params.reason` says which of these it is (`account_names.REASONS`). A name typed in decomposed Unicode form is stored composed, and the sign-in, the terminal, the known addresses and the sign-in limit look a name up exactly as it was typed, then composed, then both in small letters (`models.accounts_named`), so both spellings sign in, count as one, and of two accounts from before that differ in capitals alone the typed one is meant. A name that means several accounts means none: the sign-in answers as for an unknown name, and the terminal names them and asks for the exact one (`user_admin.find_user`). The first admin set up again under the name in the settings may keep it whatever it looks like, because the data under it is theirs. Named boundary: names that look alike with visible letters of another script stay possible; each has its own folder.
- *The account's end.* Deactivating or deleting an account stops its WhatsApp process, cancels its pending start and ends its link flow (revocation listeners in `whatsapp_bridge` and `whatsapp_routes`, acting only when the account is revoked or no longer stands; a demotion or a narrowed tool list stops nothing). Deleting also removes its login, picture cache and the name's cached chat list, LID mappings, names, own number and connection state (`whatsapp_bridge.forget_account_login`, run by the step the bridge registers for the end of an account), once no Node runs on the folder and the folder is no other account's on this file system. Measured before: `revoke_account` left the process registered and alive, and a new account created under a deleted account's name ran its login, with its number as `linked_phone`.
- *A reused name starts unlinked.* Before an ordinary account's row exists, every folder an earlier account left under a name with the new name's key is set aside whole (see "The end of an account" in section 1). A login in it is renamed to `whatsapp.previous-<UTC time>` first (`whatsapp_auth.set_aside_login_in`), and a copy of one from before the update to Baileys 7 (`whatsapp.before-7`) is removed; a folder that cannot be moved refuses the creation (500 `login_leftover`). The first admin keeps its folder.
- *What deletion may remove.* Accounts from before the rule on the shape of a name can be called `alice/`, `./admin` or `..`, and the login path of such a name opens another account's folder or one outside `users/`. Deletion and `/qr/reset` remove nothing for a name that is not one folder name (`whatsapp_auth.is_one_folder_name`, i.e. `path_jail.portable_entry_name` leaves it unchanged), and deletion keeps a folder the kernel resolves to any other account's login (`os.path.samefile` against every other account, not only names that look alike). Measured before, with the real account creation and deletion: `admin/` removed the owner's login, `..` removed `APP_DIR/whatsapp`, and a path-shaped-name fuzz found 682 deletions that reached another folder. Named boundary: an account that has such a name keeps its login on disk at deletion, and its Re-link answers 500 "This account's name cannot be used as a folder name, so its WhatsApp login cannot be removed here." The folder such a name opens is usually another account's: for `admin/` it is the owner's login, for `./alice` alice's, so it is never removed for the deleted account, by VAF or by hand. Before removing any kept login by hand, resolve the folder's real path (for example `realpath ~/.vaf/users/<name>/whatsapp`), compare it with the real path of every other account's login folder (the owner's included), and remove it only if it is no other account's folder; otherwise, or when it cannot be told, leave it in place. The shared-folder check does not fail open: when the account directory answers nothing, deletion keeps the login and the cached state that records no scope (`whatsapp_bridge.DirectoryUnknown`). That is the case for an unreachable store (the framework reads it as an empty directory) and also on a desktop install whose owner has no account row of its own, where deleting the last ordinary account leaves the directory empty: its login is always kept. The admin sees nothing on screen; the server log has a WARNING ("is kept, the account directory could not be read"); the login is moved aside when the name is used again, and it may be removed by hand only after the check above shows it is no other account's folder.
- *Cached answers belong to their scope.* The chat list, LID mappings and contact names the bridge caches by process name record the scope that wrote them, and a cached answer goes only to that scope (`whatsapp_bridge._owned`); a deletion drops the deleted scope's entries first, whatever happens to the folder. Measured before: a new "bob" read a deleted "bob"'s cached chat list.
- *A start under way does not outlive the revocation.* Every spawn (the account's process, the bridge's run, the QR link) asks whether the account is not revoked and still stands (`_account_may_start`) right before it spawns; the account's process under `_spawn_lock`, the QR link with the store read before its `_qr_lock` (which `/qr` takes on the event loop) and the in-memory mark under it. Measured before: a spawn after `revoke_account` registered the deleted account's process.
- *One Node per login, the link included.* `spawn_node_bridge` refuses a second live Node on one folder, reached by another path or a link (`LoginInUse`), `/qr/start` answers 409 while one runs, an account start answers `PREVIOUS_NOT_ENDED` while a link Node runs on its login, and `/qr/reset` stops the caller's own process before it removes anything. The link state is keyed by scope. `/dashboard`'s `linked` is the caller's own login, and the host path of the shared log (`log_path`) and whether the bridge runs for anybody (`/dashboard/debug`'s `bridge_running`) are an admin's only; `/qr/log-path` is gone.

Named boundaries: accounts created before these rules keep their names and still sign in (login compares `lower()`), twins and an ordinary account named "admin" included; only a NEW name colliding with one of them is refused. The folder is not re-keyed by scope, which would move every real login on disk. A deleted account's registered number leaves the whitelist with it, also one written into the configuration by hand without a scope, unless a standing account answers to the name; an entry with a scope acts for that scope alone (`messaging_connections.entry_belongs_to`). A login left by a deleted account under a twin spelling of a still existing account (deleted before deletion removed logins) is not moved, because no new account takes that name, and the bridge does not start it: a folder is an account's only under the stored name, or when the file system opens it as that name's folder (`_get_users_to_run`). The revocation does not tell a deletion from a deactivation; what must happen only at a deletion is a step of the account's end (`vaf.add_account_end_step`). A start that races past the spawn gate's login check is refused by the spawn itself and answers `START_FAILED`. Pinned by `tests/test_account_name_uniqueness.py`, `tests/test_whatsapp_account_end.py`, `tests/test_whatsapp_one_node_per_login.py` (both name and spawn gate with a seeded fuzz) and `tests/test_whatsapp_dashboard_disclosure.py`.

### Telegram

Uses a **whitelist-based routing model**. The bot is shared, but messages are routed to the correct user based on the Telegram chat ID whitelist stored per user.

Setting the bot up is an admin's: `start-verification`, `verification-status` and `whitelist-add` answer only an admin (`require_admin`). They used to answer any signed-in account, and `whitelist-add` took the Telegram id from the request body and replaced an entry with that id whoever it belonged to: measured, an account that sent the admin's id became the owner of the admin's Telegram chat, so its agent answered the admin and its window read the conversation. The verification state is one per process, so it is an admin's too. A relay contact is proven, because the bridge reads the relay list before every account's contact book: it is added either by a one-time code the person sends to the bot (`POST /api/telegram/relay-pair`, any account, on its own code channel so the account's own pairing code stays live; the bot's answer names the account) or by an admin's add by Telegram id (`relay-whitelist-add`, `require_admin`), and both go through one writer, `channel_pairing.pair_telegram_relay`. It refuses an id that is any account's owner pairing (that Telegram account is reached as its owner), moves another account's relay contact only for an admin, accepts only a person's numeric Telegram id, and records the proof on the entry (`paired_by`). Measured before: an account that added the admin's own Telegram id as a relay contact read the admin's whole Telegram conversation in its window, and one that added the admin's allowed contact received that contact's messages. Pairing a Telegram account as an owner removes a relay entry with the same id in the same write (`channel_unpaired relay <id>`), so a pairing made since this rule never puts an id on both lists, in either order. A relay entry written before it can still carry an id that is also an owner pairing; that overlap stays until an admin removes the relay entry or the owner pairing is made again, which now drops it. Relay entries written before this rule carry no `paired_by` and stay in place; an admin sees each with its account in the Telegram window and can remove it, and the security log holds a `channel_paired relay <id>` event only for entries added since that event existed. Such an entry can name another account's Telegram id, so the Telegram dashboard filters a non-admin's activity rows by the scope each row was written under, not by the ids on their lists: measured before, a legacy relay entry for the admin's id showed the timing and direction of the admin's last 100 Telegram messages and the admin's scope. A person who accepts a relay code while another account's contact book allows them becomes the relay contact of the account that sent the code: they sent it, and the bot names that account. The Telegram window's history route asks the one session ownership rule (`session.session_access_allowed`): a non-admin reads a chat only when its session belongs to their account, and a whitelist or relay entry of theirs is no proof, because a Telegram session is keyed by the Telegram id alone and its scope is stamped by its first turn. A relay code can be withdrawn by the account that asked for it (`DELETE /api/telegram/relay-pair`, `channel_pairing.withdraw_pairing_code`), and a burst of messages the bot is still collecting never changes its destination: a message whose sender now resolves to another account or another kind of entry (a relay code redeemed in the middle) starts a new burst, and the earlier one goes where it was accepted for (`telegram_bridge._join_burst`). Every Telegram route that acts for an account reads the caller strictly (`request_account` in `vaf/auth/caller.py`): a sign-in without a scope or a name is refused (400) instead of acting as the local admin, which used to remove the admin's relay contacts and write new ones under the admin's name. Named boundary: the open Front Office on Telegram closes as soon as a second account is on the bot (`single_telegram_owner` counts relay entries, because a stranger cannot be attributed with two owners); any account can already cause that by pairing its own Telegram, and a relay entry now also needs a real person's code. Guarded by `tests/test_shared_bot_admin_rights.py`, `tests/test_telegram_relay_rights.py` (with a seeded fuzz test of the writer against a reference model) and `tests/test_channel_route_write_rights.py`.

Every account can pair its own Telegram without the wizard: `POST /api/telegram/pair` hands the signed-in account a one-time code (72 random bits, ten minutes, one per account, spent by its first use; `vaf/core/channel_pairing.py`), the account sends it to the RUNNING bot as `/start <code>` (a t.me link fills it in), and the bot links the Telegram account that sent it to the account that asked. The code is shown only to that account and only the Telegram account that sends it can be linked, so the pairing proves both ends; the bot answers only a live code, so a stranger learns nothing from trying, and a code never moves a Telegram account that another account has paired (only an admin can, through the wizard). An account signed in without a scope gets no code (400) instead of being read as the local admin. `pair_telegram_account` is the one writer of an owner entry, for the wizard and for a code.

Each account's own Telegram switch is enforced, by one rule (`messaging_connections.channel_enabled_for_scope`, which reads `channels.Channel.accounts`): nothing is on while the bot is off; the local admin and every admin account ride the bot's switch (an admin's save writes the bot's switch, never one of their own, so a rule by scope alone would have cut a second admin off; the account directory's `role` says who is an admin, `config.is_admin_account`); every other account needs its own switch on. The bridge answers a paired account, its relay contacts and its contacts only while that account's lane is on, and `get_telegram_chat_id` delivers to it only then (`telegram_chat_id_of` still finds the chat for reading). It used to be the switch shown and stored while the bot answered everybody. A pairing by code turns the account's switch on.

Where VAF reaches an account on Telegram (`messaging_endpoints.json`, `by_scope` and `by_username`) is only ever one of that account's own paired Telegram ids (`messaging_connections.telegram_paired_ids`: its whitelist entries, by scope alone, a missing scope on the entry or the lane read as the local admin's, as the bot's lane switch reads it (`is_local_admin_lane`); a name never decides, so neither a lane that falls back to another name nor the Discord bridge's "admin" lane without a scope is handed an account's pairing by its name; never a relay entry, never a contact, and for the local admin never another account's pairing). Both halves of the store hold it. `save_telegram_chat_id` writes nothing else, and it writes only under the name the account is paired under, never the name a caller passed, so a background lane of one account that falls back to the local admin's name cannot file its chat under the admin's key. `telegram_chat_id_of` returns nothing else, and only reads or clears name keys that are the account's own: a name that another account's entry is filed under is not (an entry without a scope is the local admin's), and for every account but the local admin neither is the local admin's name or "admin", which stay the admin's keys even after the admin's own pairing was removed, unless the account's own pairing is filed under that name (an ordinary account named "admin" keeps its own key, and the local admin's lane leaves it alone). Before this, the bridge stored the chat of every sender it admitted under the OWNER's scope and name, because an allowed contact, a relay contact and a stranger the open Front Office answers all resolve to an entry carrying them: measured through the real bridge, after one Telegram message from an allowed contact the owner's stored endpoint was the contact's chat id, and every owner delivery lane (reminders, automations, background questions, `send_to_user`, the Front Office back-channel `send_telegram`) went to the contact and was mirrored into the contact's own chat session. A stored chat that is not a paired id of the account is removed from the account's keys on the first read after the update, before anything is sent, and recorded once as the security event `owner_endpoint_reset` (`detail` names the contact when the account's book has one). The inbox and the Telegram window decide "owner" from the whitelist itself (`owner_endpoints`), not from this store, which is why nothing on screen showed it. Guarded by `tests/test_telegram_owner_endpoint.py`. WhatsApp holds the same rule: its writer stores only the owner's registered number, and its reader (`get_whatsapp_chat_jid`) returns a stored chat only while it is one of the account's own registered numbers, or a LID the lane's map binds to one. Anything else is removed from the account's keys and recorded as the same event; the account's registered number is used then, and without one the message goes to the web UI. Guarded by `tests/test_whatsapp_owner_endpoint_repair.py`, with a seeded fuzz.

### Veyllo App

- **The account comes only from the device row.** A link session's account is the one the
  device row names that its client certificate's public key and serial match
  (`vaf/core/app_link/session.py`); no message field, relay connection id or client address
  ever decides it, and a turn is queued with that row's scope and username.
- **One chat per account**, `veyllo_app_<key>` with a random key minted once, so no scope id
  reaches the Veyllo App; every device of the account shares it.
- **The Veyllo App room is the account's own** (`vaf/core/app_link/room.py`). Its row is listed
  only for an account with a paired device of its own; `open_app_room` and
  `POST /api/app-link/room` take no account and no device: the account is the connection's or
  the sign-in's, the device the room picks among that account's own. The room's pushes
  (`app_room_changed`) go to that account's connections only. An admin reads another
  account's two sessions only by the existing transcript rule; there is no room view of
  another account and no way to write to its devices. Its row id (`app:veyllo_app`) names no
  session, and the session gate refuses it for everyone.
- **Pairing is the account's own**: the window opens with the account's own 2FA code, no
  route takes another account's id, and the device exists only after the account confirmed
  its fingerprint in the web UI.
- **Removal per device**, by its account or an admin (`DELETE /api/app-link/devices/{id}`,
  `vaf devices remove`): its session closes at once and its queued turns are dropped while
  the account's other devices keep theirs; a turn already running answers no removed device.
  Deactivation and deletion remove all of the account's devices, so does signing out every
  other device and 90 days without use. A new password, a reset second factor or a new authenticator app removes
  them when the person who does it says so (`disconnect_apps`, for a new authenticator app the default; "Paired Veyllo Apps" in
  [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md#authentication-details)).
- **`user_phone` addresses only the scope it runs for**: the connected devices of that
  account, and only the device a task went to may answer it.
- **A request of the app's own agent (`agent_ask`) is an agent's text, not the user's.** It
  runs as the device row's account in that account's chat (a `chat` naming another is refused,
  fields of the message decide nothing), and its answer goes to the asking device only, by the
  device's id: the account's other devices get no `delta`, `done`, outbox entry or push of it,
  and only the asking device can cancel it. The turn is bound with `asked_by_agent`
  (`vaf/core/turn_binding.py`), which makes it no person's turn: it does not answer the
  ask-first latch or a waiting background question, does not set the intent, and does not
  become the last interaction shown in the user's other chats. Its text is stored with
  `kind="app_agent"` and read by every model inside a fence (`session.model_text`,
  `vaf/core/agent_origin.py`). Every tool whose
  `BaseTool.agent_request` refuses (work that keeps running after the request, changes to how
  VAF works from now on, what needs the person; a tool among them that declares a card kind,
  and every tool kept off chats by the `"channel"` sentinel, is parked for the user's
  confirmation in the Veyllo App instead, below) is hidden and refused whatever
  `channel_tools_unrestricted` says, a call that needs a confirmation is refused at once, and a
  mail or WhatsApp message to a third party is parked for the user's approval (`outbound_hold`,
  in the web UI or on the app's card; a park that fails refuses). Every tool that writes files is refused, for every role and
  wherever it would write: by its `file_access = "write"` declaration (only a send the park
  lane holds stays open) or by its own `agent_request` (per call: `agent_request_for`,
  `cloud_storage`'s save and downloads). A memory stored in such a turn carries `metadata.origin` and
  is read back fenced (`rag._readable_memory_text`); a stored request is replayed fenced
  (`session.model_text`), and the chat's compaction leaves requests and their answers out. The reply id is the device's, so replies are kept
  per account (`(scope, id)`) and a request's reply goes only to a device row of that account. NAMED BOUNDARY: the fence reduces confusion, it does not
  contain; what the app chat may do without a confirmation stays reachable for the request,
  and answers the person gave ahead (an "always", a trusted folder, a grant for this chat, the
  admin bypass) still hold.
- **A request's confirmation card counts only from the device that asked**
  (`vaf/core/app_link/confirmations.py`). A tool that declares a card kind
  (`BaseTool.agent_request_confirm_kind`) and a mail or WhatsApp message to a third party are
  parked instead of refused, and the card goes to the asking device only, by its id. An
  answer counts only from that device and the account of its row (the certificate's row, never
  a message field): another device of the account, another account's device and an unknown id
  all get `confirm_invalid`, and the card stays open for the right one. A card is single use
  (a second answer gets `used`), lasts ten minutes (`expired`), and is bound to the exact call:
  the tool and the digest of its stored arguments (`agent_origin.call_digest`), or for a
  message the draft's digest (`outbound_hold.draft_digest`), so an edit in the web UI settles
  the card instead of letting the Veyllo App send another text. The confirmed call runs in a turn
  that keeps every limit of the request (`asked_by_agent`, no channel lift, the policy and its
  hard blocks); only gate (e) lets that one call pass, once (`confirmed_call_scope`), and a
  policy confirmation of it is answered once, never as a standing grant. What that call
  starts then runs within its own lane's limits. NAMED BOUNDARY: the cards live in the
  service process's memory, like the request they answer; a restart drops them, and nothing
  runs after it. The trust boundary for "a tap, not the app's agent" is the app (protocol
  section 12, its commitments): VAF cannot tell a tap from the app's own code.
- **A tool kept off chats runs through the Veyllo App only behind a card on the account's own
  device** (`holder_device` in `vaf/core/channels.py`, section 1h of the policy,
  `confirmations.ask_on_device`). The card goes to one device of the turn's account: the device
  that sent the message, or for a line of the Veyllo App room the account's most recently used
  device that announced the card. Its answer counts by the same rule as above: only from that
  device and its account, once, never from the web UI or the terminal, and a Yes runs that one
  call with nothing standing written. The turn's device and reply id are bound per turn in the
  runner's worker (a context variable, never process-global state), so a card of one account's
  turn cannot go to another account's device. The account allowlist, `admin_only` and an
  application's authorizer refuse before any card is made; the tool's own checks (the command
  check of the host shell, a server's first contact) still decide after the tap. A turn nobody
  started through the app (a timer, a background command) keeps the rules of every channel,
  and Telegram, WhatsApp, Discord, mail and the Front Office lanes are unchanged.

### Discord

Currently **single-admin only** - one Discord bot per VAF instance. Not multi-tenant. The lane is the local admin's (`messaging_connections.is_local_admin_lane`: the local admin's scope, or none together with one of the owner's names or no name, which is what the Discord bridge's own turns and the owner's terminal carry; `messenger_lane_identity` decides the name, as for WhatsApp and Telegram), and every Discord lane asks `get_discord_user_id`, which answers nobody else: `send_to_user` with Discord as main messenger, `send_discord`, the availability list, and `read_discord_chat`, which also refuses an explicit `chat_id` from another account. It used to return the admin's Discord id for any identity: measured, another account's agent messaged the admin's Discord and read the admin's Discord conversation. The Connections page shows the Discord card to admins only.

### Email

Uses **per-user credential keys** in a two-tier store: the OS keyring when available (entries protected by the OS keyring itself, not by VAF encryption), with an AES-256-GCM envelope-encrypted fallback file (`email_credentials.enc`, shared DEK per file; see `vaf/core/secure_store.py`) when no keyring is usable. Each user's IMAP/SMTP sessions use their own stored credentials. Credential keys include the `user_scope_id` when set (format: `email:{provider}:{scope_id}:{account_id}`), falling back to username-based keys for legacy data; non-admin scopes never fall back to admin/legacy keys.

### Calendar (Google / Microsoft)

Calendar uses the **same OAuth credentials and the same `user_scope_id`** as Email. There are no separate calendar credential keys. The calendar client (`vaf/core/calendar_client.py`) and calendar tools call `get_valid_access_token(..., user_scope_id=user_scope_id)` and use the same account list from `email_config` / `email_config_by_scope`. All calendar API calls are therefore scoped per user.

Email config lookup follows a three-tier chain:
1. `email_config_by_scope[user_scope_id]` - preferred, UUID-based
2. `email_config_by_user[username]` - legacy per-user
3. `email_config` - legacy global/admin fallback

When the primary lookup returns no accounts (e.g. chat session uses local admin but accounts were added under a JWT scope), the tools fall back to legacy `email_config` and, in single-scope setups, to the single scope in `email_config_by_scope`, so the mail client and agent see the same accounts. The sync store (messages) uses the same idea: the tool tries the primary store, then legacy and single-scope stores, so it reads from the same DB as the mail client.

Synced messages are stored per-scope in `scopes/<user_scope_id>/email_sync.db` (or legacy path for local admin).

### MCP servers with a sign-in per account

A remote MCP server with `"auth": "oauth"` (`vaf/core/mcp_oauth.py`) is set up once by an admin,
and every account signs in to it on its own (Connections, "MCP services"; the routes under
`/api/mcp/sign-in` act on the caller's own account only). Each account's tokens are a record of
their own in the key ring (`mcp_server.<name>.oauth.<scope>`), and each account has its own
session at the server, keyed by the account in the session pool. A record carries the address it
was signed in at and is used only for a server entry of that origin, so a tool loaded before an
admin moved the server never sends an account's new sign-in to the old host. The server's tools declare
`identity_kwargs = ("user_scope_id",)`, so the dispatcher assigns the caller's scope, a
model-supplied value is overwritten, and a call runs in that account's session or not at all: an
account that has not signed in is refused before any request, never served by another account's
session. The callback that finishes a sign-in must be reached by the account that started it
(`enforce_callback_actor_binding`, as for the mail sign-in), and a sign-in's `state` is used once.
The editor's test of such a server runs as the tester's own account. The tool LIST is read with one
signed-in account (the local admin's when it has one): it is the server's, the same for everybody.
A missing scope is the local admin's here too (`is_local_admin_lane`).

The raw `mcp_call` carries no caller identity, so it refuses such a server and names its own
tools; it could otherwise only run as the local admin's session. It also starts only a server an
administrator registered: the command that starts a local server is the admin's decision, never
an account's or a model's, so an unregistered command is refused for every account (it used to
run on the host for any account that had the tool). The account's tool allowlist is asked for
the `mcp_<server>_<tool>` a call reaches, not only for `mcp_call`, so a list that leaves a
server's tool out cannot reach it through the raw tool (`tool_dispatch.caller_allows_tool`; in
the coder's child the list that crossed as `VAF_ALLOWED_TOOLS`). See
[MCP_INTEGRATION.md](../agents/MCP_INTEGRATION.md).

### Config: global vs user-scoped

- **Global (admin-only to change):** There is one `config.json` for the installation, and its settings apply to all users. Only admins can change them: a settings save by an ordinary account writes no shared key at all, a key nobody has declared yet included (`Config.split_connection_toggles`, the step both save lanes run). Among them: Network tab (local network, ports, TLS, hosting), Advanced tab (server, tray, etc.), API keys and provider/model settings, OAuth client IDs, TTS/STT engines, URLs and enable toggles (`stt_enabled` included), every secret (`is_secret_config_key`: the encryption keys, the KEK, the memory database DSNs; a secret was redacted from a non-admin's read but not refused on their write, so a settings save could point every account's memory at another database on the next start), every address a request or a connection goes to (`veyllo_base_url` and `local_api_url`, the base-URL keys of the provider specs, and every `*_url` key: each Veyllo request carries the instance's key as a Bearer token to `veyllo_base_url`, and a non-admin save used to set it), the config's format version (`config_format_version`: a lower value re-runs the migrations over the admin's settings), the run-time bounds of everyone's work (`api_timeout_*`, `tool_timeout_seconds`, `browser_timeout_seconds`, `automation_run_timeout_seconds`, the workflow timeouts and `chat_step_wall_clock_seconds`; no screen shows them, a raw save used to set them), how workflows take identity and policy (`workflow_identity_injection`: `legacy` or `off` takes the per-step policy away from the runs of the machine owner and of administrators), the agent loop's guardrails (`plan_gate_*`, `proactive_reply_mutation_gate_enabled`, `ask_first_drain_gate_enabled`, `task_overwrite_guard_enabled` and its window; the Security dashboard reports the first three), the skill threat rescan (`skills_rescan_interval_hours`), the garbage collector (`gc_*`: how long every account's session context and the dated logs are kept), the controls that defend every account (`server_mode`, `upload_threat_scan_enabled`, `upload_scan_advisory_enabled`, `security_log_retention_days`, `memory_db_echo`, `auto_install_gpu`, `update_include_prereleases`, `front_office_contact_reply_require_approval`), the cloud sync settings (`cloud_sync_*`: one background loop for every account, and the size limit and conflict policy the manual sync reads too, through `sync_engine.sync_settings`; it used to read two keys of its own that no rule protected), the voice provider selection (`speech_tts_provider`, `speech_stt_provider` and their model/voice keys, plus `api_key_elevenlabs`), the image and browser-agent lanes (`vision_*` and `browser_agent_*`: their provider and model run on the instance's API key, the `vision_` budgets decide what each image and each description costs, and since every account reads the one config file, a choice moves every account's lane; values stored before these keys became admin-only are kept and read as before, and an admin sees them in Settings, AI & Model), the memory switch and how many memories the agent uses (`memory_enabled`, `memory_rag_k`, `memory_rag_threshold`, `cross_chat_hint_k`), the length of answers, the queue's weights, and what opens by itself on the machine VAF runs on (`ux_auto_open_*`, `sub_agents_in_separate_terminals`). The Settings page offers an ordinary account none of these controls. Guarded by `tests/test_member_config_keys.py`. To reduce accidental data loss, config merge also preserves existing sensitive values when an incoming update contains empty API key strings or `null` connection configs.
- **What is one for everybody besides the config** is changed by an admin only: the languages and
  the config of the local voice container (`/api/tts/install`, `uninstall`, `config`), the training
  of a tool, the co-author line of VAF's commits (`set_git_coauthor`) and the machine's own player
  (`stop_speech`). The source of a custom tool is an admin's to read on both lanes.
  `tests/test_writing_routes_ask_whose.py` lists every writing route and WebSocket command by program
  and refuses one that neither needs an admin, nor reads its caller's account, nor has a reviewed
  entry with a reason.
- **User-specific:** Connections (Mail, WhatsApp, Telegram, Discord, Cloud, Calendar, GitHub), language, time format and look, and automations are per user; language, time zone and date format are stored with the person (the look in their browser), not in `config.json`. Whether replies are read aloud is each account's own too: `tts_auto_speak` in a config read is the effective value of the account that asks, and a save of it, the local admin's included, is stored under that account's scope (`tts_auto_speak_by_scope`, `Config.own_auto_speak` and `set_own_auto_speak`); the installation's stored value is only the default of an account that has not chosen, and the map leaves every read and every save body. The rule for shared keys used to be a list of forbidden names, and every key it did not name passed: measured, a non-admin save of `vaf_home` moved the TLS directory into that account's own folder, where the tray wrote the server key and the CA key and the account's file tools read both. `tests/test_sensitive_config_keys_admin_only.py` holds every key the code reads to the rule. Connection data is keyed by `user_scope_id` or username where applicable, but keying alone protected nothing while the lists were written whole: there is one `config.json`, and a settings save merged whatever map it carried. Lists like these are route-owned (`Config.ROUTE_OWNED_KEYS`, one table that both save lanes strip for every caller, together with the profile, the engine and the own certificate pair): the mail account lists (`email_config`, `email_config_by_scope`, `email_config_by_user`) change only through the mail routes and the account helpers (`email_accounts.save_email_config`). Before, the Settings page sent its scoped view back on every save, so a non-admin changing only the language set the local admin's `email_config` to None and replaced every other account's entry, and a hand-written body could point another account's IMAP or SMTP host at a server that then received that account's stored password or token. The per-account channel switches (`connection_enabled_by_scope`) leave every save body too (`Config.split_connection_toggles`, which records only the saving account's own `enabled`; one writer, `Config.set_own_channel_switch`, stores every account's own switch, called by that save step, the pairings and the WhatsApp switch route, and `tests/test_channel_switch_one_writer.py` refuses a store anywhere else), and a non-admin reads only their own entry: a non-admin's map used to turn another account's WhatsApp lane on, and every account read every account's switches. Guarded by `tests/test_mail_account_keys_route_owned.py`. The GitHub lists (`github_config`, the local admin's, and `github_config_by_user`, every other account's by username) change only through the GitHub routes, and a non-admin reads only their own entry (`config_for_user(..., username=...)`): a non-admin save used to set `allow_write` on the admin's GitHub account, the only gate in front of the tools that create issues and change files, and every account read every GitHub login. Guarded by `tests/test_github_account_keys_route_owned.py`. The cloud account lists (`cloud_config`, `cloud_config_by_user`) change only through the cloud routes and the sync worker (route-owned), and `config_for_user` gives a non-admin only the entries recorded with their own scope and no `cloud_config`. Before, neither key was admin-only, so any account's settings save replaced the owner's list or another account's, and every account read every list. Guarded by `tests/test_cloud_account_keys_route_owned.py`. The three messenger blocks (`telegram_config`, `whatsapp_config`, `discord_config`) are one per installation, so a non-admin's save never carries one: `Config.extract_connection_toggles_for_scope` removes them from every non-admin body, whether or not they carry a toggle, and keeps only the person's own on/off in `connection_enabled_by_scope`. It used to remove them only when an `enabled` toggle came along, so a block without one passed through and replaced the global config - measured, a non-admin could make themselves the Telegram bot's owner through the whitelist and replace its bot token. The pairings and runtime lists inside these blocks, and the Veyllo App's relay switch, are route-owned for admins too (`Config.ROUTE_OWNED_SUBKEYS`): a save puts each back to its stored value and never creates one the store does not hold. Before, a settings page loaded before a pairing was removed wrote it back on its next save: measured, every one of ten route-written sub-keys came back on both save lanes, for the local admin and a second admin, and a disconnected Telegram block came back with both whitelists. Guarded by `tests/test_messenger_subkeys_route_owned.py`. A non-admin's config read carries each messenger block only from an allowlist (`Config.config_for_user`): WhatsApp `enabled` (the account's own switch) and the account's own `whitelist` entries; Telegram `enabled`, `verified`, `bot_username` and an empty `whitelist`; Discord `enabled`, `verified`, `configured` and an empty `chat_activity`; the Veyllo App `enabled`, `relay_enabled`. Every other channel of the registry (`vaf/core/channels.py`, Slack today) shows only the account's own switch, so a channel added later fails closed, and `local_admin_scope_id` and `vaf_home` (a host path that may carry the machine owner's home folder name) are left out. Measured before: the WhatsApp block reached every non-admin whole apart from its number list, with the map from WhatsApp IDs to phone numbers, the owner-control map keyed by number and the latest chat events of every account with their scopes; the Slack block went out as stored, and a number list stored as something other than a list failed every non-admin's config read with a 500. The dashboards read those lists server-side and keep filtering them per account. Guarded by `tests/test_config_member_view.py`, which also fails when a structured key, a key that defaults to `None`, or a key the code reads or writes by name without a `DEFAULTS` row reaches a non-admin as stored without a reviewed reason. Named boundary: installation settings that hold no account's data stay readable, the scalar settings and the keys the guard lists by exact name with their reason (for example `channel_ingress_policy`, `failover_triggers`, `trusted_sources_custom`, `email_agent_trusted_sender_domains`), and so does `local_admin_username`, which the Connections page compares with the signed-in name. These rules hold for a save of any shape, because what a caller sends is refused before any of them runs when it is not a JSON object, nests deeper than `Config.MAX_SAVE_DEPTH` (64 levels; the deepest value VAF itself stores, a mail account list, nests 5), is larger than `Config.MAX_SAVE_BYTES` (4 MB, and 512 KB for an ordinary account, `Config.MAX_MEMBER_SAVE_BYTES`; every config read parses the whole file, so one huge value slowed every account down) or holds text UTF-8 cannot encode (`Config.require_save_body`, called once per save by both lanes, in a thread because it walks the whole body; `checked=True` tells the later steps, which check for any other caller; the steps after the strip check only that the body is an object, because the stored values put back into it are not the caller's; the WebSocket `save_config` answers with an error, PATCH with 422). The WebSocket lane used to take a list of `[key, value]` pairs, which passed the strips and became a dict in the next step: measured, a non-admin replaced another account's IMAP host and an admin's stale page brought back every messenger pairing. A non-admin's `theme` nested 400 levels deep was saved, after which every account's `GET /api/config` answered 500, because the response serializer stops at 254 levels; a lone UTF-16 surrogate in a value (a JSON `\ud800` escape) did the same, because the response is sent as UTF-8. Named boundary: a value stored that deep, or that large, before the bound existed stays until it is replaced. Nested more than 254 levels, it fails the config read of every account it reaches: every account's for a setting all of them read, such as `theme`, and only the admins' for a value a non-admin's view leaves out (another account's mail list, the Telegram whitelist, a WhatsApp sub-key other than the account's own number entries); nested more than 64, or larger than 4 MB, it makes every Settings save that sends it back a refused one. A key the Settings page writes is cleared by an admin's save that carries that key alone, for example `PATCH /api/config` with `{"theme": "dark"}` (`test_an_admin_clears_a_deep_value_stored_before_the_bound`). A route-owned key or a messenger sub-key cannot be cleared by a save, since the strip drops the key or puts the stored value back; for those the remedy is editing `config.json` while VAF is stopped. The bot token has a second lock: `api_keys.absorb_config_keys(..., is_admin=...)` stores a channel credential only for an admin. Starting and stopping the bot is the same decision, because each is one bot for the whole installation: `POST /api/telegram/start`, `/api/telegram/stop`, `/api/discord/start` and `/api/discord/stop` answer only an admin (`require_admin`). They used to answer any signed-in user, and the Connections switch called them, so a non-admin turning their own Telegram off stopped the bot for everyone. A non-admin's switch, and the Disconnect button for them, now changes only their own entry in `connection_enabled_by_scope`. Who counts as an admin is ONE rule, `config.is_admin_identity` (the admin role, or the local admin's scope), which every route asks through `caller_is_admin` (`vaf/auth/caller.py`) and `require_admin`, and a lane that has only a scope asks through `config.is_admin_account`: the messenger routes used to carry three checks of their own and disagreed about a second admin account (an admin for Discord and the config save, an ordinary user for Telegram and WhatsApp, and `require_admin` knew only the role). `tests/test_policy_admin_matches_the_shared_rule.py` fails on any function named like an admin check that does not ask the shared rule. The inline copies are gone too (26 in the WebSocket handlers, one in the brain routes); `tests/test_policy_admin_matches_the_shared_rule.py` fails on any comparison of a role to `"admin"` that is not the shared rule or a listed exception with its reason (queries over account rows, the target account's role in user management, and the localhost 2FA exemption, which decides on the stored role alone). Whose switch `<channel>_config.enabled` is follows the same registry field: on WhatsApp, where every account has its own connection, it is the local admin's own, so both save paths route a second admin's WhatsApp switch into their own `connection_enabled_by_scope` entry (`Config.split_connection_toggles`, the one step both paths run) and `config_for_user` shows it back to them; it used to replace the global one, which turned the local admin's number off.

The Settings UI shows the **General**, **AI & Model**, **Advanced**, and **Local Network** tabs only to admins (controlled by the `adminOnly` flag in the `CATEGORIES` array and per-tab content rendering guards). Non-admin users are automatically redirected away from admin-only tabs. All users see Persona, Voice, Interface, Connections, Automations, and About, and receive the global config they need for display/behavior, but it is **credential-redacted**: for non-admins the backend strips secret values (`api_key_*`, `*_client_secret`, `*_secret`, `*_credentials_key`, `*_encryption_key`, `*_kek`, `*_password`, plus `secure_store_kek`, `memory_db_url`, `memory_db_owner_url`, `redis_url`) from every config read (`GET /api/config` and the WebSocket config push) via `Config.config_for_user()` / `Config.is_secret_config_key()`. This read-redaction is intentionally narrower than the admin-only *write* set (`is_secret_config_key` vs every shared key): non-secret admin-only keys the UI needs (model/provider names, non-secret network settings) stay readable. Besides the credentials, the read leaves out two non-secret keys: `local_admin_scope_id` (another account's id) and `vaf_home` (a host path that may carry the machine owner's home folder name); both stay admin-only to write, like every shared key, and the per-account connection data is projected as described above. The reverse never holds: every secret is admin-only to write as well. The owner DSN `memory_db_owner_url` used to reach every non-admin's read with the superuser's password; it is secret now, and `tests/test_sensitive_config_keys_admin_only.py` holds both DSN keys of `db_credentials` to the secret set. Admins receive the full config except the secret values: those are write-only through the config API for every role, so an admin's response carries each secret as an empty string (a non-admin's leaves it out), and the stored state of the UI-managed ones comes from `GET /api/config/api-keys` as booleans and lossy hints.

### Fair queues in front of shared resources

The speech lanes wait in fair queues (`vaf/core/fair_queue.py`; see
[SPEECH_FEATURES.md](../web-ui/SPEECH_FEATURES.md#waiting-in-line-the-speech-queues)), and
the fairness keys on the canonical scope (`trust._scope_key`): the local admin's scope and
no scope at all are one person, so nobody skips ahead by alternating aliases. One person
may have at most 3 of a queue's 12 waiting places (`max_waiting_per_key`): an account with
many tabs or a script on its token is refused as its own "busy" once its share is used, and
everybody else is still admitted. Without the share, measured, one account's 12 waiting
requests made every other account's request `full` for as long as it kept the queue
filled. The web
dictation, read-aloud and voice call key on the connection's scope, Telegram on the
sender's whitelist scope, WhatsApp and `send_whatsapp` on the account's scope. A waiting
person learns only their own place and expected wait (`stt_wait`, `voice_call_wait`, sent
to their own socket); the place is a count of the requests ahead, which is the feature's
purpose, and never says whose they are. The queue numbers (length, wait and service
times, refusals) are counts without any key, and only an admin reads them
(`GET /api/system/health`, `vaf health`); `GET /api/health` still answers the status word
alone. A hang-up cancels only the caller's own waiting request: the cancel event lives on
the call record of that connection.

Chat turns take turns on the same key: inside every priority band of the TaskQueue the
next turn goes to the person served least recently (`vaf/core/task_queue.py` on
`FairOrder`), keyed on the canonical scope of the turn (`enqueue_user_scope_id`, else
`user_scope_id`), and a session command is keyed as housekeeping, never as its sender. A
queued web turn's place (`chat_wait`, and `chatWait` in a `history_update`) goes only to
the connections subscribed to that chat (`broadcast_to_session`), never through
`_push_session_update`, which reroutes to a room owner while worker 1's agent runs a room
turn; it is a count of the turns ahead and never says whose. One chat reports one place,
and places are counted only up to 20 ("at least 20 ahead" beyond), so one account's backlog
cannot make every other person's enqueue and pop work out thousands of places and send
thousands of updates (measured on 2000 queued turns: 2001 picks and 2000 callbacks per
change before, 20 and at most 21 after). The forget refresh after a credential was
replaced in a chat (`_refresh_after_forget`) sends the transcript the same way, to the
chat's subscribers only: through `_push_session_update` it could reach the room owner of
another worker's room turn. The former
every-two-seconds `queue_stats` broadcast, which sent the whole queue's counts per class
to every connection of every account, is gone; an admin reads the chat queue's numbers
as the `chat` line of the `queues` row.

The browser agent's runs and the document preview wait in fair queues on the same
canonical key. A browser run keys on `resolve_browser_scope` (the run's scope, the child's
`VAF_USER_SCOPE_ID`, else the local admin's), at most 2 of a browser's 8 waiting places per
person. A web upload's preview (`set_sidebar_documents`, the chat inject) keys on the
connection's scope, and a report opened in the viewer on the session's recorded owner, read
before the conversion, at most 3 of the `gotenberg` queue's 12 places per person. The
preview's place (`document_preview_wait`) and its refusal (`document_preview_busy`) go to
the uploading socket, or for a report to that session's subscribers through
`broadcast_to_session`, never through `_push_session_update`. A per-user browser
instance's queue is named after its container, a scope hash, so it is registered unlisted
(`listed=False`) and never reaches the health payload, the rule the pool's own health row
keeps ("counts only, never a scope or a container name"); the shared browser's queue is
listed, since that is where people meet. The browser's busy text, which reaches the model,
names its place and wait and never another person or a container.

### Text from others on a terminal

A terminal obeys what it is sent, and much of what VAF's terminals show was written by
somebody other than the person reading it: a room peer (possibly on another machine), the
Veyllo App, a mail or messenger contact, a sub-agent's result, and the model, whose reply a
web page or a mail it read can steer. An escape sequence in such text can set the window
title, clear the screen, plant an OSC 8 link with a misleading label, or write the
clipboard through OSC 52 where the emulator allows it; a right-to-left override reorders
how a line reads. Rich and Textual remove only BEL, BS, VT, FF and CR. Measured before the
fix, every other case (title, clear, OSC 8, OSC 52, the C1 forms of CSI and OSC, NUL, DEL,
U+202E) reached the output of every widget of the full-screen app and of every Rich console.

Where it is stopped, each time at a renderer's sink and on one definition,
`vaf.terminal_text` (`vaf/core/terminal_text.py`). It removes every complete escape sequence
as a whole (CSI, OSC and the other string sequences up to BEL or ST, ESC c and the other
two-character ones), then every remaining C0 character except newline and tab, DEL, every
C1 character, the twelve bidirectional controls and any lone surrogate (under a
surrogateescape stream, which Python's UTF-8 mode uses, U+DC80-U+DC9F are written as the
raw C1 bytes):

- the full-screen app: one line filter on every rendered line (see "Control characters
  never reach the terminal" in [TUI.md](../platform/TUI.md));
- every Rich console in VAF (the classic and modern lanes, the CLI commands, the coder's
  live view, the session, automation and snapshot commands): `TerminalConsole`;
- in both, a style's link target: Rich and Textual write it raw into their own OSC 8
  sequence, so `[link=...]` markup in a model chunk or a link style on a Rich object could
  carry an ESC c (terminal reset) or an OSC 52 clipboard write. A target holding an unsafe
  character loses the link;
- the bare output lines: `vaf a2a`'s human lines, `vaf run -p` with `--output-format text`,
  `vaf audit run` and `vaf audit show` (the report is model text about code that is often
  somebody else's), `vaf env list`, `ps` and `preview` (names and commands the agent chose,
  a page's title, console and text), the sub-agent terminal, the research progress lines,
  the modern lane's toolbar and the engine's own print when nobody streams;
- the JSON lines (`vaf a2a`, `vaf inbox --json`, `vaf outbox --json`, `vaf run -p` json and
  stream-json, `vaf audit --format json`): the characters json.dumps leaves raw (DEL, C1,
  bidi, lone surrogates) are written as `\uXXXX`, so a line parses to the same value and a
  terminal showing it obeys nothing;
- the log lines: the CLI entry point (`vaf.main.main`) puts a stderr handler with
  `TerminalLogFormatter` on the root logger and the same formatter on Python's last-resort
  handler. A library that configures logging only when the root logger has none no longer
  installs a raw handler: browser_use did on import, and from then on wrote every record,
  its model-steered "Next goal" lines included, to stderr unformatted. Its step lines still
  reach the browser window through VAF's own capture. Records written before the entry
  point runs, and in a process that does not start through it, are not covered. Nor are
  records that do not reach the root logger while VAF's handler is its only handler: a
  handler a library attaches to its own logger (with `propagate=False`, or beside VAF's),
  a root handler a library adds later (which silences VAF's by design), and
  `logging.basicConfig(force=True)` write raw.

Why not at ingress: refusing a message drops a person's whole text over a stray form feed
or NEL from pasted text, stripping it there silently changes what is stored, and no ingress
covers the model's own output, the largest lane. The browser renders text as DOM text,
where these characters do nothing. The Veyllo App protocol still refuses them in labels
(device, platform, app version, chat), which are names and not messages.

Named boundaries: `vaf env exec` and `vaf env logs` print a container program's standard
output byte for byte, the way `docker exec` and `docker logs` do (see
[SANDBOXING.md](SANDBOXING.md)).

Rich markup is the second class, with clean characters only: Rich reads `[...]` in a
printed string as markup, so `[link=https://...]label[/link]` from another party became a
link whose address the reader never saw, `[conceal]` hid text, `arr[i]` lost its `[i]`, and
a lone closing tag such as `[/]` or `[/link]` raised a markup error out of the print (in
the reply stream the answer was then not saved; in the sub-agent drain the same result
failed at every pass). Other parties' text is now escaped where it enters a markup string
(`escape_markup` in `vaf/core/terminal_text.py`): the narration lines (escaped once, in the
terminal printer `_print_narration` in `vaf/cli/tui.py`, which prints what `UI.event`, its
helpers and `TUI.event` publish; the notifications, a user's message box), sub-agent results, errors,
agent types and workflow names in the drain panels, the `vaf session load` and `vaf
automation` lines, `vaf git log`'s subjects and authors, `vaf workflow list`, the coder's
file names, and the `vaf security` lists; a table cell (`vaf inbox list`, `vaf session
list` and `search`, `vaf automation list`, the coder's files) takes it as a Rich `Text`,
which is never markup. Whole replies are printed as text, with markup off: the classic and
modern reply stream, `vaf debug`'s answers, `vaf git commit --auto`'s suggested message,
the automation output and `vaf session export`. `TerminalConsole` itself shows a markup
string that does not parse as text, prints emoji codes such as `:CD:` as text (VAF writes
none of its own), and keeps a markup link only in VAF's own shape (`file_link`): a local
`file:` URI whose label is the absolute path it opens. A link that names a host
(`file://host/...`, a file on that machine) or a network share (`file:////host/share`, a
UNC path on Windows), carries a query, has a relative label, or has a label with a
character the console removes or the reader cannot see (a bidi or other format character, a
zero-width space, a variation selector or another default-ignorable code point, a line
separator, a tab or a line break, which show as spaces or as two lines), or has part of its
label hidden (`[conceal]`, a background colour or `reverse` on any part of the label of a
link printed raw; a background or reverse span that only borders the label does not count)
keeps its label and loses the link. Any background counts, not only one equal to the text's
colour: `#000000 on #010101` looks equal and is not, and a colour and a background can come
from two spans. VAF puts none of the three on markup of its own. A `print` whose own
`style` hides text (a background, `reverse`, `conceal`) lies over every label it prints, so
no markup link printed with it is kept; VAF passes none. A backslash separates path parts
only in a drive-letter label; in a POSIX path it is part of the name. The label stays raw
in `file_link`'s text, since the model and the workflow engine read it as a path (a Next.js
`app/[id]/page.tsx`); `escape_markup` escapes it where it is printed. The full-screen app's
toasts show their message as text.

Named boundaries of the markup class: Rich's `Panel` titles and `Text.from_markup` parse
without the console, so neither console rule reaches them and a foreign value there needs
the entry escape (the coder's file name has one). About 900 other interpolations into
markup strings print mostly VAF's own values (paths, counts, configuration) and rely on the
console rules alone: a foreign value there can restyle itself, hide itself (`[conceal]`, a
colour) or lose a `[word]`, but it cannot raise, and the only link it can produce is a
local file link whose label is exactly the absolute path it opens. A foreground colour
alone that matches the terminal's own background is not seen as hidden, since VAF does not
know the terminal's colours; the link it keeps still opens only the local path its full
label names. The same holds for VAF's own shape anywhere: foreign text that writes
`[link=file:///tmp/x]/tmp/x[/link]` gets a live link, local only, and it opens what it
says. A background from any other style laid over the output (a style set on the console
itself, `TerminalConsole(style=...)`, a `Panel` or table style, a table's `row_styles`,
`Console.log(style=...)`) is applied after the console's rules and is not seen; VAF sets
none of them. A value escaped into a markup line that ends in a backslash shows it twice where
plain text follows it (Rich's escape doubles it for the tag that usually follows); table
cells take `Text` for that reason. VAF's own link to a network share (a UNC project path on
Windows) carries a host and shows as a plain label.

## 7. Watchdog and Admin Security APIs

### Sub-agent watchdog (`vaf/api/supervisor_routes.py`)

`GET /api/supervisor/status` and `POST /api/supervisor/cancel` are caller-scoped. Unit payloads carry user-authored task text, and a task id is all `/cancel` needs, so before this gate any authenticated user could list every user's running sub-agents, read their task text, and kill them. Now a non-admin sees, and can cancel, only their own units: a task records the account it is for (`SubAgentTask.user_scope_id`, read by `is_task_of`), so this also holds after its chat was deleted; a record from before tasks named one is judged by its chat's owner; a foreign or unowned `?session` yields an empty list (never a 403, because the web tool bubble polls generically), and `/cancel` on a foreign unit returns "not permitted". Sessions without a recorded scope count as admin-only, matching the WebSocket ownership policy, and the ownership lookup is fail-closed: if it fails, a non-admin sees nothing. Admins and the tokenless localhost desktop (which resolves to the local admin) keep the full watchdog view with per-unit username attribution. Details in [TOOL_SUPERVISION.md](../agents/TOOL_SUPERVISION.md); guarded by `tests/test_supervisor_scoping.py`.

### Security dashboard (`vaf/api/security_routes.py`)

The `/api/security/*` surface (overview, events, skill actions) is admin-only (`Depends(require_admin)`) by design: it deliberately aggregates cross-user data for the admin's Logs Overview dashboard, including per-user workspace sizes and per-scope memory/chunk counts, with usernames attached server-side. Full scope UUIDs never leave the backend (the overview shortens them to the first 8 characters for display). This aggregate lane, including the owner-connection read path described in Section 4, must never be reachable from a per-user route.

### Network routes (`vaf/api/network_routes.py`)

The connection map (`/api/network/connections`) lists every connected device's address and user name, so it is cross-user data like the security overview and answers an admin only (`Depends(require_admin)`), as do `/status`, `/access-url` and `/remote-access`. They were open to any signed-in account while the settings tab that reads them was admin-only. `/ws-config` stays open because the login page needs it before anybody is signed in. Pinned by `tests/test_remote_access_routes.py`.

## Isolation Summary Table

| Component | Isolation mechanism | Level |
|-----------|---------------------|-------|
| Memory CRUD | `user_scope_id` filter on every query | Application |
| Memory graph | Scope filter on auto-connect and manual operations | Application |
| Gateway | Server-side scope extraction, client scope stripped | Transport |
| Config read (`GET /api/config`) | Secret keys (API keys, OAuth client secrets, JWT/encryption keys, DB URLs) redacted for non-admins; admins get full config | Application |
| Redis cache | Scope-prefixed cache keys | Caching |
| Tool confirmation grants | Per-scope trust store `<config_dir>/trust/<scope>.json` (`~/.config/vaf` on Linux, local admin -> `default.json`); one tenant's "always" never answers for another. A "for this chat" answer is kept in memory keyed on the person AND the chat (`vaf/core/trust.py`), so it never reaches another chat or another account; "once" remembers nothing (it used to arm the tool for every chat and account of the process). `tool_confirmation_bypass_admins` (admin-only, default off) lets an admin skip the dialog and emits `gate_bypassed` each time - it cannot widen `admin_only` or the account allowlist | Application |
| PostgreSQL | Fail-closed RLS policy (ENABLED + FORCED); active enforcement pending the app-role cutover to `vaf_app` (owner role bypasses RLS today) | Database |
| Filesystem | Scope-based paths (`<data_dir>/scopes/<user_scope_id>/`) preferred; legacy `<data_dir>/users/<username>/` as fallback | OS |
| Generated projects (VAF_Projects) | `~/Documents/VAF_Projects/<uid[:8]>/<session_id>/` when session context is present; legacy flat root otherwise | OS |
| Session workspace | `Session.project_path` anchored to first `VAF_Projects` creation; `[SESSION WORKSPACE]` injected per turn | Application |
| Central Data Explorer (`/api/workspaces`) | Per-user root derived from authenticated scope; lists/searches/renames/deletes only the caller's own workspaces (incl. orphans); opaque handles, not paths; search takes only a query string, never a path | Application |
| File tools (read AND write) | Per-user jail (contextvar over `is_safe_path`, entered via `user_jail`): non-admin confined to own `VAF_Projects/<uid[:8]>/` - plus, for READS only, the folders of skills visible to them; admin (`is_admin_identity`) full; another user's tree always denied, fail-closed. Writes into VAF's own state (`vaf.is_vaf_state`: `~/.vaf`, the data and the config directory) refused for everyone, and reads too except skills, workflows and custom tools; writes into the home directory's configuration (`vaf.is_host_config`) refused for everyone | OS |
| Web file routes (`/api/file`, converters including `as-pdf`, `/api/image/describe`, the five save routes) | One decision (`_allowed_file_path`): the four served roots for an admin; every other account only where its own file tools reach (`vaf.jail_allows`, read or write mode); refused before the disk is looked at, so a refusal says nothing about existence; a network share or device path is refused as text, before anything resolves it; a token without a scope is refused; what is sent is the file that was judged (`_open_allowed_file`) | Application |
| Outgoing attachments (mail + messengers) | All five senders declare `file_access = "write"`: a non-admin attaches only from their own tree; symlink targets are re-checked by `is_safe_path` itself | OS |
| Sandbox | Every environment its own container, volume and network, labelled with its owner; a person has up to `sandbox_env_max_per_user` plus one scratch environment, never a container shared with someone else | Container |
| Sub-agent watchdog (`/api/supervisor/status`, `/cancel`) | Non-admins see and can cancel only units of their own account (named in the task, else by the chat's owner); unscoped ones admin-only; fail-closed ownership lookup; admins get all units with username attribution | Application |
| Security dashboard (`/api/security/*`) | Admin-only by design (`require_admin`); aggregates cross-scope metrics server-side; full scope UUIDs never leave the backend | Application |
| Browser sessions (cookies/logins) | Per-user `~/.vaf/browser_sessions/<scope>/` store keyed by user_scope_id, encrypted at rest | OS |
| Live browser (interactive + agent) | Per-scope container, profile volume and docker network for every scope the pool can serve (`browser_pool_max`, default `"auto"`: at least 2 where memory allows, at most 16, admin-only); beyond that a shared container with one lease at a time and a verified, fail-closed profile wipe on every handover to another scope | Container / Application |
| WhatsApp | Separate subprocess per user; a request uses only its own account's process (`_process_for`); a non-admin's LID binding acts on their own lane only | Process / Application |
| Telegram | Whitelist-based routing | Application |
| Speech queues | Fair order keyed on the canonical scope, at most 3 waiting places per person so nobody fills the queue; a waiter sees only its own place and ETA; the metrics are keyless counts for an admin | Application |
| Chat-turn queue | Round robin by canonical scope inside every priority band (no cap: a chat message is never refused); a queued turn's place goes only to that chat's subscribers; the metrics are keyless counts for an admin | Application |
| Email | Per-user encrypted credentials + scope-based config lookup chain | Application |
| Calendar (Google/Microsoft) | Same OAuth and `user_scope_id` as Email; no separate credentials | Application |
| Automations | Per-user task storage and scoped RAG access; max 3 users per time slot (global cap) | Application |
| Local model server | One server per installation; its prompt/prefix cache is shared across accounts (timing only, no content; named boundary, section 3) | Application |
| Automation planner (notes/todos) | Per-user `automation_planner/<scope>/notes.json`, `todos.json` | Application |
| Thinking workspace | Per-user `workspaces/<scope_key>/` with boundary-checked file access and handoff approvals | Application |
| Word suggestions in the chat input | One corpus per account (`vaf/cli/autosuggest.py`, `autosuggest_for`): the machine owner keeps `~/.vaf/autosuggest.json`, the file the terminal lanes use, every other account `~/.vaf/autosuggest/<scope>.json`; a web connection learns into and is suggested from its own account's corpus only, and a connection with no account gets neither. The service and each terminal hold a copy of the owner's list; every write adds to what the file holds then, and a copy whose file has changed suggests nothing until it has read it, so a word forgotten in one process does not return from another. Before, one process-wide corpus learned every account's messages and answered every connection, so one person's typed words (a name, a password) could be offered to another. Encrypted at rest, owner-only | Application |
| Config (global vs user) | One file for the installation: admin-only write; a person's own settings are stored per account | Application |
| Turn binding | Every runner lane binds identity, conversation, source and markers through `bind_turn` (`vaf/core/turn_binding.py`) before its turn and clears the markers with `end_turn` after it; per-chat state is swapped by the loader; the ask-first latch is kept per account; the room reply streak is not yet (named boundary in `docs/CORE_AGENT.md`) | Application |
| Agent rooms (A2A) | One account per room by default (`_check_tenant`); a room appears in the sidebar only for accounts that are members (`joined_rooms`); each room turn runs bound to the account whose room it is, in a conversation of its own (its working memory kept per room and account), never on the chat the worker served last, and with a prompt that leaves out the account's profile digest and details, its last message elsewhere and the machine's paths, because every member of the room reads what the turn writes (`Agent._answers_somebody_else`); for a message from anybody but its user, the turn reads only the room, the web and the room's shared folder and changes only its posts in that room and files in that folder, in every mode, and its room tools reach only that room (`Agent._room_mode_gate_decision`, `Agent._room_file_scope`; an automation a room message starts is bound the same way); an account that no longer stands gets no room turn; its live events route to that account rather than to the room's owner | Application |
| Rooms across accounts (`multi_scope`) | Opt-in per room (`--shared` at creation, or `Room.open_to_accounts` by the host later), and it takes only the accounts it ADMITTED - directly (`Room.admit`, host or leader only, logged as `room_account_admitted`) or by INVITATION the account accepts itself (`Room.invite_account`, same rule, logged as `room_account_invited`; the invitee sees the room's name, kind, member labels and who asked, and not one line of it until it accepts, when `room_account_admitted` is logged). An account invitation is refused on the wire door without being consumed, so its id is not a credential. Knowing the id admits nobody. Inside such a room isolation is deliberately relaxed and the relaxation is the point: every member reads every frame, and members reach the room's shared folder through one clause inside the file jail's cross-account invariant. A newcomer starts reading at its own join, so it never receives the history of people it has never met | Application |

## Developer Guidelines: Building New Features

When adding new functionality to VAF, follow these rules to maintain user isolation.

### Rule 1: Always accept and propagate `user_scope_id`

Every function that touches user data must accept `user_scope_id` as a parameter:

```python
# Correct
async def my_new_feature(data: dict, user_scope_id: Optional[UUID] = None):
    results = await db.execute(
        select(MyModel).where(MyModel.user_scope_id == user_scope_id)
    )

# Wrong - no scope filtering
async def my_new_feature(data: dict):
    results = await db.execute(select(MyModel))
```

### Rule 2: Ask the one reader on routes

A route outside the memory takes the account with `account: dict = Depends(request_account)` (`vaf/auth/caller.py`) and hands its scope and name on. A route over the memory database takes the scope as a UUID:

```python
@router.get("/my-endpoint")
async def my_endpoint(
    user_scope_id: Optional[UUID] = Depends(get_current_user_scope),
    db: AsyncSession = Depends(get_db),
):
    ...
```

### Rule 3: Never trust client-sent scope

The `user_scope_id` must always come from the server-side session (JWT / `request.state.user`). Never read it from request body, query parameters, or WebSocket message payloads.

### Rule 4: Scope your cache keys

If you add any caching (Redis or in-memory), include `user_scope_id` in the cache key:

```python
# Correct
cache_key = f"my_feature:{user_scope_id}:{item_id}"

# Wrong - shared across users
cache_key = f"my_feature:{item_id}"
```

### Rule 5: Scope database queries in new tables

When creating new tables that hold user data:

1. Add a `user_scope_id` column (UUID, nullable for system/shared data).
2. Add a fail-closed RLS policy mirroring the current `memories` table pattern, and `FORCE` RLS so the owner does not bypass it.
3. Grant the non-superuser application role (`vaf_app`) `SELECT, INSERT, UPDATE, DELETE` on the new table - the application data connection runs as `vaf_app`, not the table owner.
4. In `get_db(user_scope_id=...)`, the per-transaction GUC `app.current_user_scope_id` is already set globally, so the new table's policy is enforced automatically.

```sql
-- Example for a new table (fail-closed, mirrors the memories pattern)
ALTER TABLE my_new_table ENABLE ROW LEVEL SECURITY;
ALTER TABLE my_new_table FORCE  ROW LEVEL SECURITY;

CREATE POLICY user_isolation_my_new_table ON my_new_table
    USING      (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid)
    WITH CHECK (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid);

-- Grant DML on the new table to the app role so vaf_app can use it:
--   GRANT SELECT, INSERT, UPDATE, DELETE ON my_new_table TO vaf_app;
```

### Rule 6: Scope filesystem access

If your feature writes files, place them under the user's directory:

```python
# Correct
path = Path.home() / ".vaf" / "users" / username / "my_feature" / filename

# Wrong - shared location
path = Path.home() / ".vaf" / "my_feature" / filename
```

### Rule 7: Validate cross-references

When a feature links two resources (like memory graph connections), validate that both resources belong to the same user:

```python
source = await get_memory(source_id, user_scope_id=scope)
target = await get_memory(target_id, user_scope_id=scope)
if source is None or target is None:
    raise HTTPException(404, "Memory not found")  # Appears as "not found", not "access denied"
```

### Rule 8: Return "not found" instead of "access denied"

When a user tries to access a resource that belongs to another user, return a 404 (not found) response, not a 403 (forbidden). This prevents attackers from discovering that a resource exists.

### Rule 9: Be careful with background tasks

Scheduled tasks, cron jobs, and background workers must carry `user_scope_id` through the entire execution chain. Don't assume scope from the task registration context - store it explicitly in the task definition.

### Rule 10: Test with multiple users

When testing new features, create at least two test users and verify:

- [ ] User A cannot see User B's data
- [ ] User A cannot modify User B's data
- [ ] User A cannot delete User B's data
- [ ] Cache from User A doesn't leak to User B
- [ ] Background tasks for User A don't affect User B

## Known Limitations & Future Work

| Area | Current state | Recommendation |
|------|---------------|----------------|
| Discord | Single-admin only | Implement per-user Discord bot or multi-guild routing |
| Sandbox | One container per environment, never shared between people; no disk quota per environment (overlay2 without xfs project quotas) | The number of environments per person is limited (`sandbox_env_max_per_user`) |
| Rate limiting | No per-user rate limits | Add per-user rate limiting to prevent abuse |
| Audit logging | Perimeter/auth trail exists: the always-on security event log (`vaf/core/security_events.py`) records blocked IPs, invalid tokens, failed logins/2FA, rejected WebSocket handshakes, messenger pairing changes, and skill blocks/quarantines; admin-readable via `GET /api/security/events`, the `security_<date>.log` file, and the Logs Overview dashboard. The activity timeline (`timeline_<date>.jsonl`) is attributed per user: `vaf/core/identity_binding.py` binds the scope for the turn and `log_timeline_event` stamps it, so an admin can read one user's tool calls via `GET /api/logs/timeline/events?user=<username>` (the name is resolved to a scope server-side; scope ids are never handed to a client). Records written before that stamp existed, and work that belongs to no user, carry no scope and are reported as unattributed rather than folded into somebody's list | Log application-level cross-scope DATA access denials (e.g. a scoped memory query returning "not found" for a foreign id, or a WS session-ownership denial), which are still unrecorded |
| Memory encryption keys | Shared key across users | Consider per-user encryption keys for stronger data separation |
| WebSocket connections | Shared event loop | Monitor for resource exhaustion by single user |

## Related Documentation

- [USER_IDENTITY.md](../memory/USER_IDENTITY.md) - User profile and preferences system
- [MEMORY_SYSTEM.md](../memory/MEMORY_SYSTEM.md) - Memory storage and RAG pipeline
- [CONNECTIONS.md](../integrations/CONNECTIONS.md) - External service connections (WhatsApp, Telegram, etc.)
- [SANDBOXING.md](SANDBOXING.md) - Docker sandbox for code execution
