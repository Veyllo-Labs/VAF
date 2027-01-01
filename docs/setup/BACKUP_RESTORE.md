# Backup and restore

What VAF keeps, where it keeps it, and what a backup has to carry so that a restore
on a new machine opens everything again.

## What VAF keeps where

VAF writes into five places on disk. Which entry of which place holds what is
decided in ONE list, `STORES` in `vaf/core/data_stores.py`; everything that has to
know (the backup, its report of what it skipped) reads that list instead of a copy.

| Root | On Linux | What lives there |
|------|----------|------------------|
| `app` | `~/.vaf` (`$VAF_CONFIG_DIR` in Docker mode) | `config.json`, the machine key (`secure_store.kek`), the per-user identity folders, the TLS authority |
| `vaf` | `~/.vaf` | chats (`sessions/`), automations, reminders, skills, workflows, rooms (`a2a/`), each account's SSH and FTP folders, sandbox environment records |
| `data` | `~/.local/share/vaf` | the keyring (`data_keys.enc`) and the other encrypted stores (`*.enc` + `*.key.json`), the recovery wrap, the message, mail, calendar and contact databases, the spend ledger, the security event log |
| `config` | `~/.config/vaf` | the tool grants per account (`trust/`) |
| `projects` | `~/Documents/VAF_Projects` | the people's own working folders |

On macOS `data` and `config` are both `~/Library/Application Support/vaf`; on
Windows they are `%LOCALAPPDATA%\vaf` and `%APPDATA%\vaf`.

Docker mode (`VAF_DOCKER_MODE=true`, with a mounted `VAF_CONFIG_DIR`, `/vaf-config` by
default) moves only `app`: `vaf`, `data` and `config` stay under the home of the user VAF
runs as inside its container, so a container that does not keep that home on a volume
loses the chats and the keyring with it. No shipped install uses this mode; it is
`Config.APP_DIR` in `vaf/core/config.py`.

Each top-level entry is one of:

| Kind | Meaning | Backed up |
|------|---------|-----------|
| `key` | key material; without it the ciphertext beside it is noise | yes |
| `data` | what people made or decided | yes |
| `recreatable` | comes back by signing in or pairing again, at a cost (the WhatsApp link, the TLS authority) | yes |
| `audit` | the security event log | yes |
| `derived` | caches and indexes VAF rebuilds | no |
| `runtime` | locks, pids, queues, markers of a running process; restoring them would replay work | no |
| `log` | diagnostics | no |
| `install` | part of the installation an installer put there (the portable Node.js in `~/.vaf/node`); a restore leaves it in place | no |
| `never` | must not leave the machine: the recovery note (a plaintext key) and plaintext legacy copies of keys | no |

An entry on disk that the list does not know is reported, not taken and not
silently dropped. `tests/test_data_stores.py` fails when the code joins a new
literal name onto one of the roots without a row in the list, so a new store
cannot ship without somebody deciding whether it is backed up.

Not files, and therefore not rows: Postgres (accounts, sessions, memories in the
Docker volume `vaf_memory_pgdata`), the Docker volumes of the project sandbox
environments and of the personal browsers, and credentials kept in the operating
system's keyring (`EXTERNAL` in the same module).

**The Veyllo App** is in the backup in three parts: the paired devices with their outboxes
(`~/.vaf/app_link`, data), the device authority and the app link's server certificate (in
the TLS authority's folder, recreatable), and the relay secret (in the keyring). A backup
restored onto a SECOND machine while the first still runs holds the same relay secret: the
two take the relay connection from each other (the relay closes the older one; each waits
five minutes before it tries again, and `vaf relay status` says `replaced`). Rotate the
secret on one of them (`vaf relay rotate`) or dissolve the relay connection on one
([VEYLLO_APP.md](../integrations/VEYLLO_APP.md)). A restore without the keyring leaves the
relay instance without its secret: `vaf doctor` reports it. The files kept for a device
that was away (`~/.vaf/app_link_spool`, runtime data) are not in the backup: after a restore
those messages reach the app as their text with the `[File: <name>]` line.

**A WhatsApp message that waits for your decision** is in the backup with its file and can be sent
after a restore. One that was written or decided while the backup ran may be in it without the
file: it is then not sent and has to be asked for again.

**The accounts** come back with the database, as they were when the backup was made: password, 2FA and
its backup codes too. A backup code used since then works again. After a restore, make new ones in Settings, Account.

**Named boundary:** the working memory (`~/.vaf/main`: the agent's goal, plan, tasks and
notes per chat) is scratch state, runtime data like the queue, and is not backed up.

## The recovery key

The recovery key (`VAF-BackThisUp.md`) is the offline half of a restore: it opens
the keyring AND the machine key under which the credential stores are sealed. See
[ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md#the-recovery-key).

## Writing a backup

```
vaf backup create                 # into the backup folder
vaf backup create --to /mnt/usb   # somewhere else
vaf backup verify <file>          # open it and check every file
vaf backup verify <file> --recovery-key
vaf backup list
```

`vaf/core/backup.py` writes ONE file, `vaf-backup-<UTC time>.tar.age`, with a
`.sha256` beside it, into `backup_dir` (default `<data dir>/backups`, owner-only).
A folder named with `--to` that already exists keeps its permissions (it may be
the person's Documents folder or a mounted drive); one the backup creates is
owner-only, and the backup file and its `.sha256` are owner-only either way.
The `vaf backup` group sits behind the terminal door: a backup holds every key of
the machine, encrypted to a key this machine has, so the agent's own commands do
not write or read one; a script without a terminal passes as everywhere.
`restore` is the one command that does not go through the door, because it proves
the person itself (see [Restoring](#restoring)).

It is a tar archive (POSIX/pax) encrypted with [age](https://age-encryption.org),
the format the recovery key already uses. In an emergency it opens without VAF:

```
age -d -i key.txt vaf-backup-<time>.tar.age | tar x
```

Inside, in this order:

| Member | What |
|--------|------|
| `manifest.json` | format tag `vafbackup-1-5e2c90`, VAF version, the roots as they were, what was included and skipped, the warnings |
| `files/<root>/<path>` | every entry the list above marks as backed up. SQLite databases are copied with SQLite's own online backup, so a database in use (WAL mode) is captured consistent, and their `-wal`/`-shm` files are not taken. Archived owner-only, except the working folders (`files/projects/`), which keep their permission bits so a script stays executable |
| `postgres/database.dump` | `pg_dump -Fc` of the memory database, run inside the `vaf-memory-db` container as the owner role (row-level security shows the app role no rows). A stopped container is started for it and stopped again |
| `postgres/globals.sql` | the roles with their password hashes, so the connection strings in the restored `config.json` fit the restored database |
| `volumes/vaf-env-vol-<id>.tar` | the `/workspace` of each sandbox environment that keeps its files in a volume |
| `volumes/vaf-browser-profile-<hash>.tar` | each personal browser's profile, without its caches, the components Chromium downloads again, and the Workspace and Downloads folders (they mirror the person's own files) |
| `checksums.json` | the SHA-256 of every member above |

The parts that are plaintext before they are encrypted (the database dump, the
SQLite copies, the volume tars, the machine key) are staged in an owner-only
folder of the local data directory, never in the destination: that can be a USB
stick or a network mount, where a deleted copy is still recoverable. A staging
folder left by a run that crashed is removed by the next one after a day. Neither
the destination nor the configured backup folder is ever taken into a backup,
also when one of them sits inside a root.

Volumes are read by NAME through a carrier container that mounts them read-only
and is never started: a personal browser's container is recreated while its
profile volume stays, so going by container lost one of three profiles on a live
machine.

**A backup without the database is not written.** If there is no `vaf-memory-db`
container, or `pg_dump` fails, the backup fails and leaves nothing behind: a
backup that silently lacks the accounts and memories would be trusted and restore
nothing.

Each file is opened before its entry is written, and the size in the archive is
the size of the open file: a file replaced in between cannot give the entry one
size and the read another. A file deleted while the backup runs (a chat removed
in that moment) is left out and named in the warnings; the rest of the backup
stands. A file or folder that is there but cannot be read fails the backup and is
named: left out, it would be missing without a word.

Every backup is verified right after it is written: decrypted with this machine's
key and every member compared with its checksum. `vaf backup verify` does the
same later; the `.sha256` beside the file catches a change in storage before
anything is decrypted.

Measured on a desktop install: 430 MB, 9424 files, about 18 seconds.

### Who can open it

The file is encrypted to public keys, so nothing that decrypts it is needed to
write it - what lets a scheduled backup run unattended:

- **this machine** (`backup_identity` in the data keyring, created on first
  use): every backup is verified with it, and a restore on the same machine
  needs nothing typed. Whoever holds this machine holds its live data anyway.
- **the recovery key** (its public half, `recovery_kit.recipient()`): the key you
  keep off the machine opens the backup on a new one. A version 1 recovery key
  has no public half; the backup then says that only this machine can open it,
  and `vaf secure renew-recovery-key` fixes that. A backup opens with the
  recovery key it was written to: after a renewal, the earlier ones still need
  the old key (or this machine), so write a new one.

### Not in the backup (named boundaries)

- Credentials kept in the operating system's keyring (mail, cloud and GitHub
  sign-ins on a desktop that has one). The backup says so when there are any. On a
  machine without an OS keyring (a server with no desktop session) they are kept
  in the encrypted files, which are backed up.
- A sandbox environment that mounts a host folder keeps its files in that folder:
  inside `VAF_Projects` they are backed up with it, anywhere else they are the
  person's own folder.
- Entries in VAF's folders that are not in the list (old copies, debris, other
  tools' files) are listed as skipped, never taken.

### A deleted account in a backup

Deleting an account, also with its data for good, changes no backup. The backups written before
still hold the account and what it stored until they are removed: with the default retention
(7 daily, 4 weekly, 6 monthly) up to about six months, and longer without a schedule or for copies
kept elsewhere. Restoring one brings the account back, with its data and its sign-in. Remove the
older backups by hand when the data has to be gone, and write a new one.

## Backups on a schedule

```
vaf backup schedule                  # the schedule, the last run, what is kept
vaf backup schedule daily --at 03:00 # daily (or weekly, on Sunday; or off)
vaf backup prune --dry-run           # what the retention would delete
vaf backup prune
```

`vaf/core/backup_schedule.py` runs the same `create_backup` by itself while VAF runs, into
the same folder, verified the same way. It is not an automation: an automation is a prompt
the agent runs, and a backup must neither depend on a model answering nor cost a token.

- **When.** `backup_schedule` is `daily` or `weekly` (on Sunday), at `backup_time` in the
  admin's own timezone. The attempt is recorded before the backup starts, so a run that
  takes the process down with it is retried after the hour, not at every restart. A run that
  meets another backup into the same folder (`vaf backup create`, Back up now) is skipped,
  not failed: that one is a backup too. While a repair or a profile switch moves the
  containers, the run waits for the next minute: the backup dumps the database from its
  container, starting it when stopped and stopping it again, so beside a repair it could stop
  the database the repair just started. One claim decides this for the repair, the profile
  switch, Back up now, the schedule and an update (`vaf/core/container_jobs.py`); it covers the
  server process, not a `vaf repair` typed in a terminal at the same moment. A run is due when no backup is newer than the most recent slot: a
  machine that was off at that time backs up a few minutes after it starts again, and a
  backup written by hand after the slot counts. A run that failed is tried again an hour
  later, not every minute. Off by default on a desktop (the disk is the person's); `vaf
  server provision` schedules a server daily, unless somebody already chose (an `off`
  stays off).
- **How many stay.** After every successful run the folder is pruned
  grandfather-father-son: the newest backup of each of the last `backup_keep_daily` (7)
  days that have one, `backup_keep_weekly` (4) ISO weeks and `backup_keep_monthly` (6)
  months, in UTC like the file names; the newest backup always stays. The prune takes the
  folder's backup lock, so it never runs during a backup into that folder, and it never
  touches the safety backups of a restore (`pre-restore/`) or a file whose name carries no
  time. A prune that fails leaves the backup standing and the files in place, which the
  health check's disk row sees.
- **Who hears.** A failed run reaches the admin once per failure, not once per retry: in the
  web UI's notifications and on their main messenger. The health check (`vaf health`,
  `/api/health`, [DOCKER_SERVICES.md](DOCKER_SERVICES.md#health)) says degraded when the last
  scheduled run failed or the newest backup is older than one interval and a day; a missing
  backup stops nothing, so it is never down. The runs are logged in the `backup` log.

In the web UI the same lives under **Settings > Advanced > Backups**: the state, the
schedule and the retention, **Back up now** (a job; it waits while a repair or a profile
switch moves the containers) and the newest backups.

A backup on the machine's own disk is lost with the machine: copy the folder elsewhere as
well (a mounted drive as `backup_dir`, or a copy job of your own).

## Restoring

```
vaf backup restore <file>                  # on the machine the backup came from
vaf backup restore <file> --recovery-key   # on a new machine
```

It replaces everything VAF keeps on this machine with the backup's, so it asks
for a person at the terminal (never the agent's own commands, never a script)
and for proof: the admin password of this machine, or the recovery key, which is
also what opens the backup on a machine that never saw it. On a machine that
already has an admin account, the recovery key counts only when it opens THIS
machine's recovery file; otherwise the admin password is asked. A key that merely
opens the backup proves nothing about the machine, since anyone can write a backup
to a key of their own. It does not go through
the terminal door the rest of the group uses: the door asks for the admin
password, which may be exactly what is gone, and on a new machine without an
account it offers to create one that the restore then replaces. It refuses the
agent's own commands and a script itself. VAF must be stopped;
the database container must exist (on a new machine, start VAF's services once).
It shows what the backup is (host, time, VAF version, what it holds) and asks
before it starts.

Every restore that changed something is a security event (the Overview of the Logs
window, `vaf/core/security_events.py`): `backup_restored`, or `backup_restore_failed` when it
did not complete (it stopped half way, or sandbox environments could not be recreated), with
the backup file, whose backup it was, the proof the person gave (the
admin password, this machine's recovery key, or the recovery key on a machine without an
account) and the safety backup of the state before. It is written after the files are in
place, so it lands in the restored log instead of in one the restore then replaces. When
project sandbox environments did not come back, `vaf backup restore` says the restore is
not complete, names them and exits with 1: run it again before you start VAF, or the
reaper deletes them at its next start.

`restore_backup` in `vaf/core/backup.py` then works in this order, each step only
after the one before succeeded:

1. **Open and check.** Every member is decrypted, its name checked against the
   shape a VAF backup has (no absolute path, no `..`, only the known prefixes and
   volume names, only regular files; anything else refuses the whole archive),
   and its checksum compared. Nothing lands from a backup that does not verify.
2. **Version.** A backup written by a newer VAF is refused; update first. When the
   backup holds project sandbox environments, the image they run on must be here
   (it is built when it is missing). Without it the restore refuses before
   anything changes: the records would land with nothing to recreate their
   containers, and the reaper would delete them, volumes included, at the next
   start.
3. **Safety backup.** The current state is backed up into
   `<backup folder>/pre-restore/` (`--no-safety-backup` skips it), so a wrong
   restore can be undone. It is encrypted to this machine's backup identity, which
   lives in the keyring the restore replaces: the former identity is therefore kept
   as a previous one (`backup_identities_previous`), and this machine opens the
   safety backup afterwards as well as the backups made with the restored keyring.
4. **Files.** Every entry of the roots that is backed up, derived or runtime is
   removed and the backup's files are placed. Logs, entries that are not VAF's,
   the backup folder, THIS machine's key and the lock files in the app folder
   (`secure_store.kek.lock`, `config.json.lock`, `inference_profile.lock`,
   `update.lock`, which another process may hold) stay. A backup never puts a copy over the key or
   these lock files, whichever root of the archive carries one. VAF's own files
   are placed owner-only; the working folders keep the modes they had, without
   write bits for anyone but the owner.
5. **Keys.** This machine's key is never replaced: every store the backup's
   machine key sealed is re-wrapped under it (`rewrap_from_kek`), which is why a
   backup carries that key (`keys/machine_key`). The keyring on disk is now the
   backup's, so what the running restore read before it is dropped from memory
   (the file-store key above all) before anything reads the keyring again. The
   restored recovery wrap still carries the backup's machine key, so it is
   rebuilt with this machine's key for the same recovery key, as
   `vaf secure recover` does (see [ENCRYPTION_AT_REST.md](../security/ENCRYPTION_AT_REST.md));
   if that fails, the warnings say to renew the recovery key. The recovery file
   is the backup's now: when it is not the one this machine had (a backup from
   another machine, or from before a renewal), the warnings name the key that
   opens this machine now and the one that no longer does.
6. **Database.** The roles from `globals.sql` (their password hashes, so the
   restored `config.json` connects), then a fresh database from the dump. A role
   that already exists makes its `CREATE ROLE` fail and is updated by the
   `ALTER ROLE` after it; a `psql` that cannot apply the file at all stops the
   restore.
7. **Sandbox environments.** On every restore, with volumes or without (an
   environment that mounts a host folder has none), `EnvironmentManager.readopt()`
   gives each project environment its container back (see [SANDBOXING.md](../security/SANDBOXING.md)).
   A restored record is data from a file: the host folder it names passes the same
   checks as a new environment's (no home directory, no system folder) and is
   stored resolved; a refused one counts as failed. Its names, network profile and
   memory are held to what a new environment gets, too. Failed and missing ones are
   named in the warnings with what follows from them: VAF deletes them at its next
   start unless the restore is run again first.
8. **Volumes.** Each is emptied and filled from the backup with its owners
   (`docker cp -a`); an environment volume is then handed to this machine's
   environment user. A browser profile keeps its Workspace, Downloads and cache
   folders, which the backup deliberately did not carry.

From step 4 on, the machine holds part of the backup. A failure there, an
unexpected error or an interruption included, is reported as such, with the
safety backup it can go back to and the command that does it.

Measured on a desktop install, restored into an empty home with a fresh database
container: 9417 files placed, five encrypted stores re-wrapped under the new
machine's key, the keyring (13 keys), the API keys and stored credentials open,
a chat with 66 messages decrypts, the database holds both accounts and 836
memories, a memory decrypts, and both account records pass their seal, so the
accounts can sign in.
