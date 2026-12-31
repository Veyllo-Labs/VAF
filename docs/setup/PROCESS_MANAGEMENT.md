# Process Management in VAF

## Problem: Orphaned llama-server Processes

When the VAF terminal is closed (especially on Windows), the llama-server process could continue running in the background, consuming system resources even though the main application had exited.

## Solution: Multi-Layer Process Management

VAF now implements a comprehensive process management system with multiple layers of protection:

### 1. **Windows Job Objects** (Windows-specific)

On Windows, VAF creates a **Job Object** when the `ServerManager` is initialized. A Job Object is a Windows kernel object that allows you to manage a group of processes as a single unit.

Key features:
- When the Job Object handle is closed, **all processes in the job are automatically terminated**
- This happens even if the parent process crashes or is forcefully terminated
- The Job Object is configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` flag

Implementation:
```python
# In ServerManager.__init__()
if self.system == "Windows":
    self._create_job_object()

# When starting llama-server process
if self.system == "Windows" and self._job_handle:
    ctypes.windll.kernel32.AssignProcessToJobObject(
        self._job_handle,
        process_handle
    )
```

### 2. **Signal Handlers** (All Platforms)

VAF registers multiple signal handlers to catch different termination scenarios:

- **SIGINT** (Ctrl+C) - User interruption
- **SIGTERM** - Graceful termination request
- **SIGHUP** (Unix) - Terminal hangup/disconnection
- **Console Control Handler** (Windows) - Catches window close events

Windows Console Handler catches:
- `CTRL_CLOSE_EVENT` (2) - User closes console window
- `CTRL_LOGOFF_EVENT` (5) - User logs off
- `CTRL_SHUTDOWN_EVENT` (6) - System shutdown

Implementation:
```python
# In Agent.__init__()
signal.signal(signal.SIGINT, self.shutdown)
signal.signal(signal.SIGTERM, self.shutdown)

# Windows-specific
if platform.system() == "Windows":
    kernel32.SetConsoleCtrlHandler(self._win_handler_ref, True)
```

### 3. **atexit Handler** (Final Backup)

As a final safety net, VAF registers an `atexit` handler that:
- Executes when Python interpreter shuts down normally
- Checks if other VAF instances are still running
- Stops the server if no other instances are active

There is one handler per process, however many agents it builds: the check reads the process
table twice with a short wait, and its answer is the same for all of them.

Only a process with an agent that uses the local model server (`use_server`), or whose
`ServerManager` started one that still runs (`started_a_server`), checks and stops. The second half
covers a start that was interrupted while the model was loading: `use_server` is set when the start
succeeded, the process is there from its first second. Such a server is stopped by the manager that
started it and by nothing else. A manager that finds its own server running and reuses it (a chat
that reconnects, a load repeated after an interrupt) stays its owner. The managed vLLM is owned by
its pid, so a vLLM that somebody else started after an engine switch is not taken for its own.

A process with neither, such as one whose agents all use an API provider, ends at once and leaves
`server.pid` and the process it names alone. Where the server was used, making a new
`ServerManager` is part of the stop, and that already kills a recorded server that does not answer
its health endpoint yet, such as one that is loading its model. A server a crashed VAF left behind is cleared by the next VAF that makes a `ServerManager`: at the
start of the tray, or when it loads a local model.

The end prints nothing. The stop is a `new_log` event of the source `Server`, which VAF's terminal
shows and an application can listen to.

Implementation:
```python
# In Agent.__init__()
_stop_server_at_exit(self)      # registers _exit_cleanup with the first agent
```

The handler keeps a list of agents, so that one that was dropped can still be asked for its server.
`Agent.shutdown()` takes an agent off that list when it neither uses the local model server nor
started one that still runs: a VAF that works for weeks with an API provider frees the agents of its
finished automations and thinking runs. An agent of the local model stays until the process ends, and
so does one that registered a Windows console handler, because Windows keeps calling into it. VAF's
scheduled automations and thinking runs build their agent on a thread of their own, where Python
registers no signal handler, so no such handler keeps them.

### 4. **PID File Tracking**

VAF maintains a PID file (`~/.vaf/server.pid`) that:
- Stores the **model server** (llama-server) process ID
- Allows recovery of orphaned processes on next startup
- Enables server reuse across multiple VAF instances

Two separate PID files, two separate meanings:

| File | Written by | Holds | Read by |
|---|---|---|---|
| `~/.vaf/server.pid` | `vaf/core/backend.py` | the local model server | the orphan cleanup on the next start; every stop (`stop_server(force_external=True)`: Tray Quit, a model swap, the handover to vLLM, `vaf profile api`); the backend install before it replaces the running build |
| `~/.vaf/service.pid` | `vaf/cli/cmd/service.py` | the VAF background service (tray) | `vaf start` / `stop` / `status`, the updater |

They must never share a name. The orphan cleanup kills the process recorded in
`server.pid` when nothing answers the model server's health endpoint, so a
service PID written into that file made a freshly started VAF kill itself one
second in (live incident). Since then the cleanup also verifies the recorded
process really is a model server before killing anything, and skips the record
otherwise: not killing a stale entry costs a port conflict, killing the wrong
process costs somebody's work. Every reader that kills does the same: the
orphan cleanup, every stop and the install's handover kill only a process
verified to be a llama server (`_looks_like_llama_server`), and a record naming
any other process is left alone. The rule: the process name or its argv[0] must be
`llama-server` or `llama-server.exe` as a whole name, so a process that only
mentions it in its arguments (an editor, `tail -f` of the server log) is refused.

A number in `service.pid` counts only while that process runs VAF (`is_live_vaf_pid` in
`vaf/core/instance.py`). The file outlives a crash and a reboot, and the system then gives the
number to another program: `vaf stop` must not end it, and `vaf start` must not take it for VAF.

The marks a child process carries in its environment, such as the task of a sub-agent or the
background run it belongs to (`VAF_BACKGROUND_RUN`), are dropped only by the two entries of the main
app, the tray and the headless service (`scrub_inherited_subagent_env`), so a `vaf run --local` in a
shell a sub-agent left open still carries them.

### 5. **Session Management**

VAF tracks active sessions to determine when to stop the server:
- Each VAF instance registers a session
- On exit, checks if other sessions are still active
- Only stops server when the last session exits

## Singleton Task Locking

To prevent race conditions, redundant API costs, and data corruption, VAF implements a **Singleton Execution Pattern** for background tasks (Automations and Thinking Mode).

### 1. **Lock Mechanism (LockManager)**

VAF uses file-based locks stored in `.vaf/locks/`. Each task is identified by a unique `lock_id`.

- **Automations**: `automation_<ID>.lock`
- **Thinking Mode**: `thinking_<USER_SCOPE>.lock`

### 2. **PID-Check (Alive Verification)**

Unlike simple time-based locks, VAF verifies if the process that acquired the lock is still actually running.

**Lock File Format (`.json`):**
```json
{
  "pid": 12345,
  "acquired_at": "2026-02-24 11:40:00",
  "lock_id": "automation_abc123"
}
```

**Validation Logic:**
1. If lock file exists:
   - Read PID from file.
   - Check if process with PID is alive (Platform-specific: `tasklist` on Windows, `os.kill(0)` on Unix).
   - **If process is dead**: Override lock immediately (Orphaned lock protection).
   - **If process is alive**: Check if lock is older than timeout (e.g., 2 hours). Override if stale.
2. If no active/valid lock: Acquire new lock and write current PID.

### 3. **Logging & Diagnostics**

The system logs lock events to `backend.log`:

- **Blocked**: `[LOCK] Automation 'Daily News' (abc123) is already running. Skipping.`
- **Override (Crash Recovery)**: `[LOCK] Overriding orphaned lock (Process 12345 dead): automation_abc123`
- **Override (Stale)**: `[LOCK] Overriding stale lock: automation_abc123 (age: 2.5h)`

### 4. **Loop Protection (API Safety)**

In addition to process-level locking, VAF implements logic-level loop protection to prevent runaway API costs from infinite model-tool cycles. 

**For details, see [Loop protection in Thinking-Mode.md](../agents/Thinking-Mode.md#loop-protection-api-cost-safety).**

## Process Lifecycle

```
1. VAF Starts
   ↓
2. ServerManager creates Job Object (Windows)
   ↓
3. llama-server process starts
   ↓
4. Process is assigned to Job Object (Windows)
   ↓
5. PID is saved to file
   ↓
6. Signal handlers and atexit registered
   ↓
7. User closes terminal/presses Ctrl+C
   ↓
8. Signal handler catches event
   ↓
9. Checks for other active VAF sessions
   ↓
10. If last session:
    - Calls stop_server()
    - Process.terminate() → Process.kill()
    - Job Object ensures process is killed (Windows)
    - PID file removed
```

## Configuration Options

### Persist Server Mode

Users can configure the server to persist across sessions:

```json
{
  "server_persistence_enabled": true
}
```

When enabled, the server continues running even after all VAF instances exit. This is useful for:
- Faster subsequent launches
- Running server as a daemon
- Development/testing scenarios

To manually stop a persisted server:
```bash
# Linux/macOS
killall llama-server

# Windows
taskkill /F /IM llama-server.exe
```

## Testing

To verify process management works correctly:

1. Start VAF
2. Check that llama-server.exe is running:
   ```powershell
   Get-Process llama-server
   ```
3. Close the terminal window (don't use Ctrl+C)
4. Check again - process should be gone:
   ```powershell
   Get-Process llama-server
   # Should return error: "Cannot find a process"
   ```

## Platform-Specific Behavior

### Windows
- Uses Job Objects for guaranteed cleanup
- Console Control Handler catches window close
- `CREATE_NEW_PROCESS_GROUP` allows clean signal propagation

### Linux/macOS
- Relies on SIGHUP signal when terminal closes
- Process groups ensure child cleanup
- Standard Unix process management

## Troubleshooting

### Server still running after exit?

1. Check if persist mode is enabled:
   ```bash
   cat ~/.vaf/config.json | grep server_persistence_enabled
   ```

2. Check for other VAF instances:
   ```bash
   # Linux/macOS
   ps aux | grep vaf
   
   # Windows
   tasklist | findstr python
   ```

3. Manually kill orphaned processes:
   ```bash
   # Linux/macOS
   killall llama-server
   
   # Windows
   taskkill /F /IM llama-server.exe
   ```

### Process terminates too early?

Check logs:
- `logs/server.log` - Server output
- `logs/server_cmd.log` - Server startup command

## Related Files

- `vaf/core/backend.py` - ServerManager with Job Object implementation
- `vaf/core/agent.py` - Signal handlers and cleanup logic
- `vaf/core/session.py` - Session tracking

## References

- [Windows Job Objects Documentation](https://docs.microsoft.com/en-us/windows/win32/procthread/job-objects)
- [Python subprocess Documentation](https://docs.python.org/3/library/subprocess.html)
- [Signal handling in Python](https://docs.python.org/3/library/signal.html)
