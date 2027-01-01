# UUID-Based User Identity in VAF

This document defines how user identity works across all layers of the VAF stack. It serves as the authoritative reference for any developer (human or AI) building or refactoring multi-user features.

> **Current state (Phases 1–4 complete):** All user-scoped stores (email, contacts, WhatsApp, credentials) accept `user_scope_id` and use scope-based paths (`scopes/<uuid>/`). The config lookup chain is `email_config_by_scope[uuid]` → `email_config_by_user[username]` → `email_config` (legacy). Username-based paths are kept as backward-compatible fallbacks. Phases 5–6 (remove legacy username scoping, enforce role-based auth) remain future work.

---

## Core Principle

**`user_scope_id` (UUID) is the single source of truth for user identity and data isolation.** Every piece of user-owned data must be associated with a `user_scope_id`. The `username` string is a human-readable label for display and filesystem paths only - never for authorization or data scoping decisions.

---

## Identity Fields

| Field | Type | Purpose | Mutable? | Example |
|-------|------|---------|----------|---------|
| `user_scope_id` | UUID v4 | **Tenant isolation key**. Used in DB queries, cache keys, RAG filtering, and all data ownership checks. | No (immutable after creation) | `f01a10fe-e959-4c71-b93f-6bc4073d2072` |
| `user_id` | UUID v4 | Database primary key (`local_users.id`). Internal only. | No | `a8b3c1d2-...` |
| `username` | String | Human-readable login name. Used for filesystem paths and display. | Yes (rename possible) | `Alice`, `bob` |
| `role` | String | Authorization level: `admin`, `user`, `guest`. | Yes (promotable) | `admin` |

### Local Admin Defaults

When running in single-user / localhost mode (no network auth), or when using the CLI (no JWT), the system uses `local_admin_scope_id` and `local_admin_username` from config:

| Config Key | Default | Purpose |
|------------|---------|---------|
| `local_admin_scope_id` | `00000000-0000-0000-0000-000000000001` | UUID for the local admin user (fallback for fresh installs) |
| `local_admin_username` | `admin` | Display name for the local admin |

**After the first admin exists:** When the first admin is created - via `POST /api/auth/bootstrap` in the browser or `vaf setup` in the terminal - `vaf/auth/user_admin.py` writes that user's `user_scope_id` and `username` into config as `local_admin_scope_id` and `local_admin_username`. CLI and localhost without JWT then use the same identity as the logged-in admin (one identity, no split). The first account takes over the scope VAF worked under before it, so nothing kept by scope is moved or lost. It gets a new random scope instead when an account has or had that one, when the config names another scope (a set-up after a lost database: tokens issued for the old scope would otherwise be valid again), and in every doubt (unreadable config or accounts, an earlier admin in the keyring). What the owner was called before is written into `local_admin_former` in the same config write; `former_owner_scopes()` answers which other scopes were this owner's. What is kept by username (`users/<name>/`, the messenger history, the whitelists) moves to the new name through `vaf/auth/owner_claim.py`, at the set-up and, when a step failed, at the next start. Use `get_local_admin_scope_id()` / `get_local_admin_username()` from `vaf.core.config` instead of reading config directly.

**Important:** The local admin is identified by `local_admin_scope_id`, NOT by the string `"admin"`. New accounts are refused the name `admin` and the owner's name; an older installation can still have a network user called `"admin"`, who is a different user with a different `user_scope_id`.

### Robust UUID Matching & Fallbacks

In local mode, browser session data or fresh installs can sometimes lead to UUID mismatches (where the Agent's active `user_scope_id` differs from the one used when connections were set up). To prevent tools from "losing" their connections, VAF implements a **Robust Fallback Chain**:

1.  **Primary Scope:** The system first looks for data (credentials, synced mail, contacts) using the current `user_scope_id`.
2.  **Legacy Scope (None):** If nothing is found, it checks the legacy/unscoped location (used by older versions or CLI).
3.  **Single-Scope Fallback:** In single-user setups, if only exactly one other scope has connected accounts, the system automatically bridges to that scope.

This ensures that your Email, Calendar, and WhatsApp connections remain active even if your session ID changes, while still maintaining strict isolation in real multi-user environments.

---

## How Identity Flows Through the Stack

```
                     ┌──────────────────────────────────┐
                     │         Auth Database            │
                     │  local_users table               │
                     │  ┌─────────────────────────────┐ │
                     │  │ id (PK)     : UUID          │ │
                     │  │ username    : String UNIQUE │ │
                     │  │ user_scope_id: UUID UNIQUE  │ │
                     │  │ role        : String        │ │
                     │  │ password_hash: String       │ │
                     │  └─────────────────────────────┘ │
                     └──────────────┬───────────────────┘
                                    │ Login
                                    ▼
                     ┌─────────────────────────────────┐
                     │            JWT Token            │
                     │  {                              │
                     │    "sub": user_id,              │
                     │    "username": username,        │
                     │    "role": role,                │
                     │    "user_scope_id": scope_uuid, │
                     │  }                              │
                     └──────────────┬──────────────────┘
                                    │
                 ┌──────────────────┼──────────────────┐
                 │                  │                  │
                 ▼                  ▼                  ▼
          ┌─────────────┐   ┌─────────────┐    ┌──────────────┐
          │  HTTP API   │   │  WebSocket  │    │  Messaging   │
          │  Middleware │   │  Connect    │    │  Bridges     │
          │  sets       │   │  extracts   │    │  (Telegram,  │
          │  request.   │   │  user from  │    │   WhatsApp,  │
          │  state.user │   │  JWT/state  │    │   Discord)   │
          └──────┬──────┘   └──────┬──────┘    └──────┬───────┘
                 │                 │                  │
                 │    ┌────────────┘                  │
                 │    │                               │
                 ▼    ▼                               ▼
          ┌─────────────────────────────────────────────────┐
          │              Agent Instance                     │
          │  _current_user_scope_id : as given ← data scope │
          │  _current_username      : str   ← display/paths │
          └──────────────────┬──────────────────────────────┘
                             │ Tool execution
                             ▼
          ┌──────────────────────────────────────────────────┐
          │                  Tool Layer                      │
          │  tool_args["user_scope_id"] → data operations    │
          │  tool_args["username"]      → filesystem/config  │
          └──────────────────┬───────────────────────────────┘
                             │
          ┌──────────┬───────┼──────────┬──────────┐
          ▼          ▼       ▼          ▼          ▼
     ┌─────────┐ ┌──────┐ ┌──────┐ ┌──────┐ ┌──────────┐
     │ Memory  │ │Redis │ │Email │ │Files │ │Credential│
     │  (PG)   │ │Cache │ │Store │ │System│ │  Store   │
     │  scope  │ │scope │ │scope │ │user  │ │  scope   │
     │  =UUID  │ │=UUID │ │=UUID │ │dirs  │ │  =UUID   │
     └─────────┘ └──────┘ └──────┘ └──────┘ └──────────┘
```

---

## Layer-by-Layer Rules

### Layer 1: JWT & Authentication

**File:** `vaf/auth/crypto.py`

The JWT payload MUST contain all four identity fields:

```python
payload = {
    "sub": str(user.id),                 # DB primary key
    "username": user.username,            # Human-readable
    "role": user.role,                    # Authorization
    "user_scope_id": str(user.user_scope_id),  # Tenant key (CRITICAL)
}
```

**Rules:**
- `user_scope_id` MUST be present in every access token.
- Token validation failure = reject request. Never fall back to admin scope for authenticated requests.

### Layer 2: Middleware & Request State

**File:** `vaf/auth/middleware.py`

After JWT validation, `AuthMiddleware` sets `request.state.user` as a dict:

```python
request.state.user = {
    "user_id": payload.get("sub"),
    "username": payload.get("username"),
    "role": payload.get("role"),
    "user_scope_id": payload.get("user_scope_id"),
}
```

**Flow order:** the token is extracted **before** the IP check, so an authenticated client is identified regardless of whether its peer IP looks like loopback. 2FA enforcement lives **inside** the valid access-token branch, with no switch: when the token was minted before the second factor (`is_2fa_verified` is not true, see `vaf.auth.crypto.second_factor_done`), a network client is rejected with `403 "2FA verification required"` before any identity is attached, and a localhost client falls through to the tokenless path. A token that is present but invalid/expired rejects a network client with `401`, but a localhost client falls through to the tokenless localhost path instead of being hard-locked (a stale desktop cookie does not lock the local user out).

**Rules:**
- Routes ask `vaf/auth/caller.py` (`request_account`, `caller_is_admin`) whose request it is. None reads `request.state.user` or parses the JWT itself; the token has one reader too, `vaf/auth/access_token.py`.
- A token that does not name its account by `user_scope_id` and `username` is refused with `400` while Local Network is on, from this machine too. With it off the routes read no token.
- A presented valid access JWT is honored regardless of the peer IP. The integrated HTTPS proxy forwards LAN clients to the loopback-bound backend, so a "localhost" peer may actually be a remote user - a valid token therefore always sets `request.state.user` to the real identity, including for a LAN user proxied over loopback. Only a **tokenless** localhost request leaves `request.state.user` unset (internal loopback IPC and the single-user desktop, which carry no user-data identity).
- When `request.state.user` is unset, the request came from this machine and `request_account` answers its owner (`local_admin_scope_id` and `local_admin_username`). The memory routes keep one exception: in server mode they fail closed (`None`, no admin fallback) rather than leaking another user's data.
- Never trust `username` from the request body or query params for scoping. Always use `request_account`.

### Layer 3: WebSocket & Task Queue

**Files:** `vaf/harness/web_server.py`, `vaf/core/headless_runner.py`

WebSocket connections extract identity from the JWT or use local admin defaults:

```python
# web_server.py - WebSocket connect
metadata = {
    "user_scope_id": user_context.get("user_scope_id"),
    "username": user_context.get("username"),
}
task_queue.add(session_id=sid, input_text=text, metadata=metadata)
```

```python
# headless_runner.py - Before agent.chat_step()
identity = identity_from_metadata(meta)
bind_identity(agent, identity)
```

**Rules:**
- Both `user_scope_id` and `username` MUST be propagated through task metadata.
- The agent's `_current_user_scope_id` drives all data operations (memory, RAG, cache).
- The agent's `_current_username` drives filesystem paths and display.
- `user_scope_id` in client-sent WebSocket payloads is ALWAYS stripped (security).
- The three identity attributes are written through `vaf/core/identity_binding.py`, never
  by hand. `bind_identity` writes all three unconditionally, so a field the new turn does
  not carry CLEARS the previous one; `reassert_identity` writes only fields that carry a
  value, and is what a lane calls after `load_session_context` overwrote the identity with
  the session's own. A CI guard (`tests/test_identity_binding.py`) fails on a new direct
  assignment outside the three named exemptions.

**The scope is stored AS SUPPLIED, not coerced to `uuid.UUID`.** It is simultaneously a
directory name, a filename component, a JSON value (`SessionManager.save` is `json.dumps`
with no `default=`, so a UUID object raises), a raw membership test against a list of
strings (`skills_registry`, where a UUID object never matches) and one half of a
plain-text comparison in `is_admin_identity` (where canonicalising one side only demotes
an owner whose configured value is stored in another spelling). Consumers that need the
object form normalise it themselves and fail closed on an unparseable value, which is what
`run_memory_search_sync` does.

### Layer 4: Agent Tool Execution

**File:** `vaf/core/agent.py` (tool dispatch, ~line 6100)

The agent injects identity into tool arguments before calling `tool.run()`:

```python
# Memory tools → user_scope_id (UUID)
if name in ("memory_save", "memory_search"):
    tool_args["user_scope_id"] = getattr(self, "_current_user_scope_id", None)

# Browser tool → user_scope_id (UUID) - keys the per-user browser session store
if name == "browser_agent":
    tool_args["user_scope_id"] = self._current_user_scope_id

# Email/messaging tools → username (string)
if name in ("inbox", "send_mail", ...):
    tool_args["username"] = getattr(self, "_current_username", None) or "admin"
```

**Rules:**
- Scope-injected tools receive `user_scope_id` (a UUID). This is **declarative, not a list**: a tool states its need via `BaseTool.identity_kwargs` and the dispatcher assigns accordingly, so the set is whatever declares it (89 tools as of 2026-07-30) rather than a hardcoded roster. The examples that used to be enumerated here - `memory_save` / `memory_search`, `browser_agent`, `librarian_agent`, `use_skill` - are still members, but the enumeration read as exhaustive and stopped being so when the assignment became declarative. Values are **assigned, never defaulted**: a model-supplied `user_scope_id` is overwritten before the tool runs.
- Communication tools (email, WhatsApp, contacts) receive `username` (string) for config/credential lookup.
- **Target state:** Communication tools should ALSO receive `user_scope_id` and use it as the primary key, with `username` only for filesystem paths.

### Layer 5: Data Storage

#### PostgreSQL (Memories)

```sql
-- Every memory belongs to exactly one user
SELECT * FROM memories WHERE user_scope_id = :scope;

-- Row-Level Security enforces this at the DB level (fail-closed, ENABLED + FORCED).
-- A row is visible/writable ONLY when its user_scope_id equals the per-transaction GUC;
-- an unset/empty GUC matches nothing (deny) and a NULL-scope row is not blanket-visible.
ALTER TABLE memories ENABLE ROW LEVEL SECURITY;
ALTER TABLE memories FORCE  ROW LEVEL SECURITY;
CREATE POLICY user_isolation_memories ON memories
    USING      (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid)
    WITH CHECK (user_scope_id = NULLIF(current_setting('app.current_user_scope_id', true), '')::uuid);
-- The app connects as the non-superuser role vaf_app (NOSUPERUSER, NOBYPASSRLS), so this is enforced.
```

**Rules:**
- Every user-owned table MUST have a `user_scope_id UUID` column.
- Every query MUST filter by `user_scope_id` at the application level.
- RLS is enforced at the database as a fail-closed second layer: the policy is forced on `memories` and the app connects as a non-superuser role (`vaf_app`, `NOBYPASSRLS`), so an unscoped or cross-user transaction is denied at the DB even if an application-level filter has a bug. The application-level `user_scope_id` filter remains the first line of defense.

#### Redis (Cache)

```python
# Cache key format includes scope
key = f"rag_query:{hash}:scope={user_scope_id}"
key = f"memory_graph:{user_scope_id}:{limit}"
```

**Rules:**
- Every cache key that holds user data MUST include `user_scope_id`.
- A missing scope means "global" data (no user association).

#### SQLite (Email Sync, WhatsApp, Contacts)

```python
# Current hybrid: scope path preferred, username path kept as fallback
~/.vaf/scopes/<user_scope_id>/email_sync.db
~/.vaf/scopes/<user_scope_id>/channel_messages.db
~/.vaf/scopes/<user_scope_id>/contacts.json
```

**Legacy fallback (still supported for older data):**
```python
# Username-based legacy paths
~/.vaf/users/<username>/email_sync.db
~/.vaf/users/<username>/channel_messages.db
~/.vaf/users/<username>/contacts.json
```

Older `contacts.json` files (and Front Office profiles, `users/<username>/front_office.json`) lie under the name without dots, spaces and other signs. An account reads one only while no other name has that form (`vaf/core/account_names.py`); new ones are written under the name itself, and no file is moved.

This makes user data independent of username changes.

#### Config (JSON)

```json
// Current primary: keyed by user_scope_id
{
  "email_config_by_scope": {
    "f01a10fe-e959-4c71-b93f-6bc4073d2072": { "accounts": [...] }
  }
}
```

```json
// Legacy fallback: keyed by username
{
  "email_config_by_user": {
    "Alice": { "accounts": [...] },
    "alice": { "accounts": [...] }
  }
}
```

**Target end-state (migration complete):**
```json
// Better: keyed by user_scope_id
{
  "email_config_by_scope": {
    "f01a10fe-e959-4c71-b93f-6bc4073d2072": { "accounts": [...] },
    "b2c3d4e5-...": { "accounts": [...] }
  }
}
```

#### Credential Store (Keyring / Encrypted File)

```python
# Current: keyed by username
key = f"email:{provider}:{username}:{account_id}"

# Target: keyed by user_scope_id
key = f"email:{provider}:{user_scope_id}:{account_id}"
```

---

## Current Problems (Why This Migration Matters)

### Problem 1: Username ≠ Admin Role

The current code checks `if username.lower() == local_admin_username` to determine admin access. This breaks when:
- A network user has admin role but a different username (e.g., "Alice" with role=admin)
- The local admin username is changed in config
- Two users named "Admin" and "admin" exist (case sensitivity)

**Fix:** Check `role == "admin"` for authorization. Check `user_scope_id == local_admin_scope_id` for data fallback.

### Problem 2: Username Rename Breaks Data

If a user's username is changed, all of the following break:
- Filesystem paths (`~/.vaf/users/<old_name>/` orphaned)
- Config keys (`email_config_by_user["old_name"]` orphaned)
- Credential keys (`email:email:old_name:...` orphaned)
- Session metadata (cached `username` in old sessions)

**Fix:** Use `user_scope_id` (immutable) for all data paths and keys. Keep `username` only for display.

### Problem 3: Local Mode Identity Mismatch

When the system is in local mode (no auth), the WebSocket assigns `username="admin"`. But when network mode is enabled with the same user, the JWT provides the real username (e.g., "Alice"). Now the same person has data split across two identities.

**Fix:** Bootstrap writes the first admin's `user_scope_id` and `username` into config (`local_admin_scope_id`, `local_admin_username`). CLI and localhost without JWT then use that same scope, so there is a single identity for the admin. For existing installations that had data under the legacy UUID, set both keys in config to the admin's account, `local_admin_scope_id` to its UUID and `local_admin_username` to its user name (and optionally run a one-time DB update to move memories to that scope); or run bootstrap once so config is set automatically.

**When the admin's automations run at the wrong hour.** This happens on such an installation when the admin's account is named `admin` or carries the name in `local_admin_username`: the admin's own automations run, and show their next run, in the server's time zone instead of the admin's, and a thinking run for the admin starts with an empty profile: none of the admin's name, preferences or time zone. The cause: work that starts with a scope and no name (a scheduled automation, a thinking run) asks the account directory for the name behind the scope. The directory lists the admin's real scope with the admin's name, and `config.account_name_for_scope` gives the machine owner's name to no scope but the one in `local_admin_scope_id`, so the work gets a synthetic `scope_<8 hex>` name. The fix: set both keys in `config.json` (`~/.vaf/config.json`, on Windows `%USERPROFILE%\.vaf\config.json`; in the Docker image the folder `VAF_CONFIG_DIR` names, `/vaf-config` by default) to the admin's account, `local_admin_scope_id` to its `user_scope_id` and `local_admin_username` to its user name as stored. While the admin is signed in in the browser, `GET /api/auth/me` answers both (`user_scope_id` and `username`). Setting only the scope is not enough: the owner's scope is answered with the configured name, so the work would run as `admin` instead of the admin's own name. No restart is needed: both keys are read from `config.json` at every lookup. An automation that is already scheduled moves to the right hour at its next run or the next scheduler refresh (a restart refreshes at once).

### Problem 4: Email Config Fallback Chain

Email config lookup follows the chain in Phase 2 below. So that the mail client and agent tools stay in sync when the chat session identity differs from the HTTP/session identity (e.g. WebSocket as local admin, dashboard as JWT user), the **tools implement fallbacks**:

- **Account lookup** (`mail_utils.list_accounts_with_labels_for_user`): If the primary lookup (by `user_scope_id` or `cred_username`) returns no accounts, the code tries legacy `email_config` and, when exactly one scope in `email_config_by_scope` has accounts, that scope’s accounts. So `list_email_accounts`, the mail lane of `inbox`, and `send_mail` see the same accounts as the dashboard.
- **Sync store** (the mail lane of `inbox`): When listing messages, the tool tries the primary store, then the legacy store, then the single-scope store (when only one scope has accounts), so it reads from the same SQLite DB as the mail client.

Best practice: Prefer storing under `email_config_by_scope[user_scope_id]`; the fallbacks cover single-user and identity-mismatch cases.

---

## Migration Plan

### Phase 1: Add `user_scope_id` Alongside `username` (Non-Breaking) - Done

All functions that previously accepted only `username` now also accept `user_scope_id: Optional[str] = None`. Legacy `username` parameter is preserved for backward compatibility.

**Migrated files:**
- `vaf/tools/mail_utils.py` - `store_scope_from_kwargs()`, `cred_scope_from_kwargs()`
- `vaf/core/email_sync_store.py` - All CRUD functions accept `user_scope_id`
- `vaf/core/channel_message_store.py` - `_db_path()`, `append_message()`, etc.
- `vaf/core/contacts_store.py` - All CRUD + lookup functions accept `user_scope_id`
- `vaf/core/credential_store.py` - `_credential_key()`, get/set/delete functions
- `vaf/core/email_accounts.py` - account-config SSOT: `get_email_config()`, `get_account()`, `list_mail_accounts()` (re-exported by `email_transport.py`, which is now only a compatibility shim)
- `vaf/mail/store.py` - one SQLite store per scope (`scopes/<uuid>/mail.db`); `vaf/mail/service.py` raises without a scope
- `vaf/api/email_routes.py` - All endpoints take `user_scope_id` from `request_account`
- `vaf/api/contact_routes.py` - All CRUD endpoints pass `user_scope_id`
- `vaf/core/oauth_pkce.py` - `get_valid_access_token()` passes scope to credential operations

### Phase 2: Add `email_config_by_scope` Config Key - Done

```json
{
  "email_config_by_scope": {
    "<uuid>": { "accounts": [...] }
  },
  "email_config_by_user": { ... },
  "email_config": { ... }
}
```

Lookup priority (implemented in `email_accounts.get_email_config()` and `mail_utils.list_accounts_with_labels_for_user()`):

1. `email_config_by_scope[user_scope_id]` - preferred, UUID-based
2. `email_config_by_user[username]` - legacy per-user
3. `email_config` - legacy global/admin fallback

### Phase 3: Migrate Filesystem Paths - Done

```
~/.vaf/scopes/<user_scope_id>/       # New scope-based paths (preferred)
~/.vaf/users/<username>/             # Legacy paths (fallback)
```

Stores use scope-based paths when `user_scope_id` is provided:
- `email_sync_store.py` → `scopes/<uuid>/email_sync.db`
- `channel_message_store.py` → `scopes/<uuid>/channel_messages.db`
- `contacts_store.py` → `scopes/<uuid>/contacts.json`

Migration script: `scripts/migrate_users_to_scopes.py`
- Reads `local_users` table to map `username → user_scope_id`
- Copies directories (does not delete originals)
- Migrates `email_config_by_user` → `email_config_by_scope`
- Supports `--dry-run` and `--config-only` flags

### Phase 4: Migrate Credential Store Keys - Done

```python
# Legacy key format (still supported as fallback)
"email:email:alice:alice@example.com"

# Scope-based key format (preferred when user_scope_id is set)
"email:email:b2c3d4e5-...:alice@example.com"

# Local admin key format (no scope prefix, matches legacy)
"email:email:alice@example.com"
```

Implemented in `credential_store._credential_key()`. Both formats are supported; scope-based keys take priority when `user_scope_id` is provided.

### Phase 5: Remove Username-Based Scoping - TODO

Once all data is keyed by `user_scope_id`:
- Remove `_local_admin()` string comparison functions
- Remove `email_config_by_user` config key (deprecated)
- Remove `store_username_from_kwargs` / `cred_username_from_kwargs` (replaced by scope-based equivalents)
- Simplify all `_get_email_config()` functions to single-path lookup

### Phase 6: Enforce Role-Based Authorization - TODO

Replace all `if username == local_admin_username` checks with:
```python
if role == "admin":
    # Admin-level permissions
```

And for data fallback:
```python
if user_scope_id == Config.get("local_admin_scope_id"):
    # Local admin data path
```

---

## Developer Checklist: New Feature

When building a new feature that handles user data:

- [ ] **Accept `user_scope_id: UUID`** as parameter for all data operations
- [ ] **Filter queries** by `user_scope_id` (never by `username`)
- [ ] **Include `user_scope_id` in cache keys** if caching user data
- [ ] **Use `username` only** for filesystem paths and display text
- [ ] **Never compare `username` to `"admin"`** for authorization - use `role`
- [ ] **Never compare `username` to `local_admin_username`** for data scoping - use `user_scope_id == local_admin_scope_id`
- [ ] **Handle `user_scope_id = None`** gracefully (means local/unauthenticated mode)
- [ ] **Add `user_scope_id` column** to any new database table holding user data
- [ ] **Add RLS policy** mirroring the fail-closed `memories` pattern (`user_scope_id = NULLIF(GUC,'')::uuid` in USING + WITH CHECK, plus ENABLE and FORCE ROW LEVEL SECURITY), and GRANT DML on the new table to `vaf_app`; for child tables without their own scope column, isolate by JOINing `memories`
- [ ] **Test with 2+ users** to verify isolation
- [ ] **Return 404 (not 403)** when a user tries to access another user's resource

---

## File Reference: Current Identity Patterns

### Files That Correctly Use UUID (`user_scope_id`)

| Component | File | Pattern |
|-----------|------|---------|
| Memory CRUD | `vaf/memory/rag.py` | `WHERE Memory.user_scope_id == scope` |
| Memory Model | `vaf/memory/models.py` | `user_scope_id` column on `memories` table |
| Graph Operations | `vaf/memory/graph.py` | Scope filter on auto-connect |
| Cache Keys | `vaf/memory/cache.py` | `scope={user_scope_id}` in key |
| Database RLS | `vaf/memory/database.py` | `get_db(user_scope_id=...)` sets `app.current_user_scope_id` per transaction on the app engine (role `vaf_app`, `memory_db_url`); a separate owner engine (`memory_db_owner_url`) handles DDL and global maintenance |
| Memory Routes | `vaf/memory/routes.py` | `Depends(get_current_user_scope)` |
| Agent RAG | `vaf/core/agent.py` | `_current_user_scope_id` for memory_save/search |
| Sandbox | `vaf/tools/python_sandbox.py` | the caller's own scratch environment, one container per person (`vaf-env-<scope hash>-scratch`, `vaf/core/environments.py`); each run in its own `/tmp/vaf_run_<id>` there |
| Automation | `vaf/core/automation.py` | Tasks carry `user_scope_id` |
| Email Config | `vaf/tools/mail_utils.py` | `email_config_by_scope[scope]` → `email_config_by_user` → `email_config` |
| Email accounts (SSOT) | `vaf/core/email_accounts.py` | `get_email_config(username, user_scope_id)` with scope-first lookup |
| Email Sync Store | `vaf/core/email_sync_store.py` | `scopes/{scope_id}/email_sync.db` |
| Email Routes | `vaf/api/email_routes.py` | `Depends(request_account)`, all endpoints pass its `user_scope_id` |
| WhatsApp Store | `vaf/core/channel_message_store.py` | `scopes/{scope_id}/channel_messages.db` |
| Contact Store | `vaf/core/contacts_store.py` | `scopes/{scope_id}/contacts.json`, all CRUD + lookup functions |
| Credential Store | `vaf/core/credential_store.py` | `email:{provider}:{scope_id}:{account_id}` |
| Browser Sessions | `vaf/tools/browser_agent.py` | `browser_sessions/<scope>/<session>.json` (resolved arg → `VAF_USER_SCOPE_ID` → local-admin) |
| Config Routes | `vaf/api/config_routes.py` | `request_account`, `user_scope_id` in user dict |
| Contact Routes | `vaf/api/contact_routes.py` | All CRUD endpoints pass `user_scope_id` |
| OAuth PKCE | `vaf/core/oauth_pkce.py` | `get_valid_access_token(user_scope_id=...)` for token refresh |
| All Mail Tools | `vaf/tools/inbox.py` (mail lane), `send_mail.py`, etc. | `cred_scope_from_kwargs()` / `store_scope_from_kwargs()` |

### Files That Still Need Migration (Phase 5+)

| Component | File | Current Pattern | Target Pattern |
|-----------|------|-----------------|----------------|
| User Workspace | `vaf/auth/user_workspace.py` | `users/{username}/` | `scopes/{scope_id}/` |
| WhatsApp Auth | `vaf/core/whatsapp_auth.py` | `username` for session dir | `scope_id` for session dir |

### Hardcoded Admin String Comparisons (Phase 5 Cleanup)

> **Note:** The current implementation uses a **hybrid approach** for backward compatibility: each function checks `user_scope_id` first, then falls back to `username` string comparison. This is intentional during the transition period. Pure scope-only checks (eliminating username comparisons entirely) are Phase 5 work.

| File | Current Hybrid Pattern | Phase 5 Target |
|------|----------------------|----------------|
| `vaf/tools/mail_utils.py` | Scope check → `local_admin_username` fallback | Scope-only |
| `vaf/core/email_sync_store.py` | `_is_per_user_db(username, user_scope_id)` | Scope-only |
| `vaf/core/channel_message_store.py` | `_db_path(username, user_scope_id)` | Scope-only |
| `vaf/core/contacts_store.py` | `_contacts_path(username, user_scope_id)` | Scope-only |
| `vaf/core/credential_store.py` | `_credential_key(…, user_scope_id)` | Scope-only |
| `vaf/core/email_accounts.py` | `get_email_config(username, user_scope_id)` | Scope-only |
| `vaf/api/email_routes.py` | `_store_and_cred_from_user()` returns both | Scope-only |
| `vaf/api/config_routes.py` | `request_account` | Already scope-aware |

---

## Testing Multi-User Isolation

After any identity-related change, verify with at least two users:

```
User A (scope: aaa-..., username: alice)
User B (scope: bbb-..., username: bob)

1. Alice saves a memory         → scoped to aaa-...
2. Bob searches memories        → must NOT find Alice's memory
3. Alice connects Gmail         → stored under scope aaa-...
4. Bob calls inbox (mail)       → must NOT see Alice's emails
5. Alice saves a contact        → stored under scope aaa-...
6. Bob lists contacts           → must NOT see Alice's contacts
7. Alice's username is renamed  → all data remains accessible
8. Cache is populated for Alice → Bob must get his own cache entry
```

---

## Related Documentation

- [USER_ISOLATION.md](../security/USER_ISOLATION.md) - Multi-tenant security architecture (current state)
- [NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md) - Auth middleware and JWT details
- [USER_IDENTITY.md](../memory/USER_IDENTITY.md) - User profile and preferences system
