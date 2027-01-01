# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The full-screen app as a client of the running VAF service (`vaf run` while one runs).

`AgentBridge` (agent_bridge.py) owns an agent in this process. With VAF already running as a
service, that is a second agent and a second model beside the service's, writing the same
stores as if it were alone. This bridge owns no agent: the service runs the turn, and the
bridge speaks the service's versioned `/ws` (`vaf/harness/ws_client.py`) and turns its frames
into the same `TuiEvents` calls the app already answers. The app's bridge contract stays as it
is; what needs no agent (voice input, `repair`, `undo`, `export`, the sub-agent tasks line) is
`LocalCommands`' (local_commands.py), the same code as in process, and what this terminal cannot
do yet names the other way, or the reason, and changes nothing.

WHAT RUNS WHERE. The service runs the agent, the task queue, the sub-agent drain (Rule 4.3:
it delivers the results, never this process), the wake turns, the Docker stack, the at-rest
migration and the heartbeat's reason to exist. The boot here does none of them: no agent, no
model, no `cleanup_other_sessions`, no `set_current_session_id`, no `declare_wake_runner`,
no heartbeat thread, no listening socket. The open socket is what counts as a client for the
tray.

THE CREDENTIAL. The service's `/ws` requires a token from this machine too. The boot mints
one after the terminal's door (`require_admin_password`, which refuses a command VAF started
for the agent before anything else), and only while the service's own process listens on the
port it is sent to (`_check_serving`): `vaf.auth.sessions.mint_terminal_token`, 12 hours, bound
to this machine, listed as "Terminal app" with the account's sessions. It lives in this
process's memory only, goes to the service as the `vaf_token` cookie, and ends (`end_session`)
on every way out of the lane: quit, a refused connection, an exception after the mint, the
window closed or a SIGTERM. From the mint on a signal handler never raises (THE RULE THAT
CLOSES THE CLASS, at `exit_on_signals`); two paths end a token, its owner and the worker that
minted it for nobody; the lane waits for that work before it gives the handlers back. A
terminal killed outright leaves the row until it expires.

THE STREAM. A round's `agent_message_update` carries the round's whole text so far. What this
bridge feeds the app is the part beyond what it fed for that round, split on the model's
reasoning marks (`<think>`, `</think>`, possibly cut across frames) into the think and the
reply channel. A frame whose text does not extend what was fed feeds nothing: text already
shown is never taken back (Rule 4.2). A stream without `round` (the sub-agent summary, the
terminal lane's own turns) is fed the same way under a key of its own. `clear_last_assistant`
(the engine's retraction before a retry) takes nothing off the screen: the round's next text
starts a bubble of its own below.

THE FOLDER. The service runs in a folder of its own, so every message carries the one this
terminal was started in (`workFolder`), and the agent works there for that turn: relative
paths, commands, the coder, the project's VAF.md and the folder "always" trusts. A file named
as `@path` is read here and sent beside the message (`atFiles`), so the chat stores what was
typed (vaf/core/at_files.py). The service says in its greeting which of the two it takes
(`chatFields`). One started before that takes neither: the files then go into the message
itself, no folder is sent, and the terminal says once what helps (`OLDER_SERVICE_NOTE`).
An empty `workFolder` tells the agent that this terminal's folder cannot be used.

NAMED BOUNDARIES (part 1 of the attach lane):
- A turn VAF starts itself (the summary of a sub-agent, a timer) and an answer regenerated in the
  browser do not work in this terminal's folder, only with the chat's own project; the report of
  a background command's end does. A regenerated answer has no `@path` files either.
- `halt` has nothing to stop and says so (`command_refusal`, before any confirmation).
- `clear` opens a new chat; in process it empties the agent's context and keeps the chat.
- `undo` acts in the folder this terminal was started in, not in the service's, and waits for
  the end of a reply of any chat this terminal sent one in, which may be writing there. It does
  not see a reply started elsewhere in a chat that is not on screen, a sub-agent that works
  on after its reply ended, nor a reply that starts while the files are being rolled back.
- `export` writes what the service has stored; it stores an exchange when its turn ends, so a
  reply being written is not in the file, and the note says so.
- `repair` does not see a backup or a repair started in the browser: that lock
  (vaf/core/container_jobs.py) is per process, as for `vaf repair`.
- A turn a browser starts in the same chat streams here without the person's message above
  it, until the chat is opened again.
- The mark of a turn that worked (the avatar's ring) also shows after a reply that a stop from
  elsewhere cut short, unless the stop hit a running tool: no frame tells this terminal of it.
- The end of a machine-level job (`maintenance_progress`) that fell into a lost connection is
  said without its outcome, which the service tells nobody afterwards.

A REPLY THAT ALREADY RUNS when its chat is opened, or that ran on while the terminal was away, comes
as one `live_replay` behind the chat's `history_update`: the frames of the running turn so far. They
go through the handlers of live frames (`_on_replay`), so the live rest goes on in the same bubble.
Nothing is drawn twice: a tool step has a key of its own (`_new_step`), a round is fed only by what
it adds, and a turn whose stored answer is in the transcript, or whose end is on the screen
(`_drawn`), is left out, but for what it did after that end (`_after_the_end`). VAF's own words (the
summary of a sub-agent) name no turn and are known by the text of their end (`_end_of`, `_unheard`).
The service sends the end of a turn live even when the replay or the transcript had it, also behind
the text of the next one, which it then leaves alone (`_end_shown`); any
other frame that comes behind a replay was recorded after it, so it is news. The record keeps a
round's newest text and no retraction: a round this terminal has with another text was taken back
while it was away, and its replacement starts below. With less text there, or none, that shows only
when the next frame differs (`_begun_anew`).
- The questions no answer is stored for are the last messages of the `history_update`. They wait for
  the replay (`_held`), so each part of it stands below its own; the ones still waiting for their
  turn come last, with a line that says so.
- A turn that has written nothing yet is known by `isActive` with its question, or by `live`
  (`_mark_running`). Both name work whose end the service tells (`turn_left_queue`, or the
  `message_complete` of VAF's own words). Named boundary: with neither, `isActive` can also be
  the runner taking in a sub-agent's result (vaf/core/headless_runner.py holds the chat for it,
  `try_claim_session`). A summary that begins ends with a `message_complete`, a failed one too, but
  none begins when every result is a sub-agent the person stopped, or when the chat's account has
  no access any more (`TurnRefused`): then the chat is let go without a frame. So such a turn, a
  timer's or a messenger's too, shows with its first word or step.
- Named boundaries after a lost connection. A reply that failed meanwhile is closed with a note; what
  else it wrote is added only when the replay has it. VAF's own words, which name no turn:
  - Said twice in the same words, the second time meanwhile, they show once; when no chat stores them
    (a summary that failed), the second time is never shown.
  - When they end between the `history_update` and its replay, or no chat stores them, what was
    shown of them stays, and they stand below it once more, whole.
  - Stored before the last frame came, they are missing until the chat is opened again.
  - Behind a turn that left without an end or an answer, they can go on in its bubble.
  - While they run behind a question whose reply was empty, that question looks like one that still
    runs: the bar says so until the next message runs or the chat is opened again.
- Only the newest steps are drawn (REPLAY_CAP), and a line says how many are not.
- The record cuts a text at 64 KB. The live frames go on from there; when none does, a line says that
  a part is missing (`_cut`).

ITS OWN MESSAGES. Each message goes out with an id of this terminal's (`client_id`, a UUID),
and the service answers it with `chat_queued`: that id and the id of the turn the message
became. "Busy" means that a message of this terminal in the chat on screen has not ended. It
ends with the first frame that ends ITS turn: `message_complete`, or `turn_left_queue`, which
the service's queue sends for every turn that leaves it, on every way out, a dropped one
(`dropped`) included. The end of another turn (a browser's, the summary after a sub-agent,
which names none) ends none of them. A message that a stop from elsewhere dropped is said once
per burst (`DROPPED_ELSEWHERE_NOTE`), below the closed bubble. So is a browser's message that the
screen calls waiting (`_asked_later`); one that is gone after a reconnect is said then
(`WAITING_GONE_NOTE`). The service sends a chat's
`turn_left_queue` only to a connection that shows the chat, so a chat opened again is matched
with its `history_update`: with no turn of it active nothing is waited for, else a message
whose turn is not among its messages has left. Named boundary: the service keeps the last 20
unstored messages of a chat, so with more waiting, an older one counts as ended until its turn
shows something.
Named boundary: a service started before `chat_queued` answers no message. Until the first
`chat_queued` of the connection, a `message_complete` of a turn this terminal does not know
ends its oldest unanswered message, as a count would. On a service that does answer, that can
hit the connection's first message while its answer is still on the way: the bar says "ready"
for that moment, and the answer counts the message again.

STOPPING A TURN (`stop_turn`: esc or `interrupt`). The bridge sends `stop_generation` for the
chat on screen, and only while a turn of it runs: one this terminal sent, or one it saw
running there (a browser's). The service's stop (`vaf.stop_session`) stops the chat's running
turn and drops everything queued for the chat, a browser's messages included. With nothing
running it sets no stop flag, so it never reaches a later message (`TaskQueue.stop_chat`,
vaf/core/task_queue.py); a stop sent then would only take away what this terminal does not
see (a browser's queued message, an attachment being indexed), so none is sent. No `scope` is
sent, so a running sub-agent keeps running, as with the web Stop. While the stop waits the
top bar says "stopping" (presence `stopping`); no transcript note is drawn inside the live
round, since a note seals the bubble on screen and the round's rest would open a second one.

The service answers `generation_stopped`, an acknowledgement and not the turn's end: the
runner sees the flag later, and the stopped turn's own frames (the round's text with the stop
notice, then `message_complete`) still arrive and end its bubble. A stop is over once it is
acknowledged, every message that had not ended when it was pressed has ended, and no turn of
the chat is seen running. "Stopped." is said then, below the closed bubble, with one clause when
messages waiting behind the stopped turn were dropped with it. Until then the chat counts as
stopping, so a second press sends nothing: a second stop would drop a message sent after the
first. A message sent after the press reaches the service after the stop was handled, so the
service keeps it and it stays counted.

What a turn is doing is read from the frames' types and ids and from what this terminal sent,
never from the text, which the model writes: a reply that quotes a stop notice changes
nothing. A turn seen running ends with its `message_complete`, or with its `turn_left_queue`
when it left without one.

THE CHAT ON SCREEN is the chat the service sends this terminal and the one a message goes to.
The service sends a connection one chat's frames: a chat opened, a new chat and a message each
move it, in the order they were sent, and every `history_update` says where it is. An answer
that comes after its wait ran out is shown while nothing overtook it. A message sent after the
request takes the service to the chat it was written in, so that answer is not shown any more
(`passed`); a new chat opened that late is removed again (`_unopened`). Once the service sent
another chat than the one on screen (`_away`) and no switch is open that decides it, the
terminal asks for the chat on screen again, without a word (`_keep_shown`). It does so after a
message too, which has taken the service back already: a waiting message that a stop from
elsewhere dropped in the meantime is told only to the chat's viewers, and the answer shows that
it is gone.
A load the service cannot do is answered at once with an `error` that names `load_session`, and
ends the wait. A service started before that answers nothing, so a wait ends by itself after
OPEN_TIMEOUT_S.
Named boundaries: when the chat on screen can no longer be loaded (deleted elsewhere,
unreadable), that request opens nothing and the service may stay on the other chat until the
next switch or message, which goes to the chat on screen and takes the service there. Refusals
name no chat, so the late refusal of a load already given up is said of the load that waits,
which still opens when its answer comes; and a refusal goes to the terminal's own request when
that one got no answer, so the load a person waits for ends with the note of its wait. An
unused empty chat can stay in the list. A service started before `live` in `history_update`
does not tell a repaint from an answer, and one started before `chat_queued` does not say which
requests a message overtook, so one it never answers stays on the list. While the service is on
another chat, frames of a running reply are missed; the answer to the terminal's own request
brings them (`live_replay`).

WHAT THE SERVICE'S AGENTS TAKE OVER. Settings writes the configuration file the service shares,
and the service reads most keys from it at every use. Its agents hold the rest, and they read
again after a `save_config` (the service queues `RELOAD_CONFIG` for it):
- The provider, the API model and a key: this terminal writes them itself with the one switch of
  every terminal (`vaf/core/provider_switch.py`: key check, then the write) and then sends the
  values, never the key, as `save_config`. Written here first, the reload waits its turn behind a
  running reply; written by the service, its observer would also move the agents at once. No
  switch while a reply runs that this terminal knows of (`_reply_refusal`).
- The settings the agents hold as a copy (`SERVICE_HELD_KEYS` in screens.py) only the service
  writes, since its observer of `n_ctx`, which restarts the local engine, hears only a write of
  its own process.
`config_saved` names no request, and one connection's frames are answered in order, so an answer
belongs to the oldest request (`_saves`); one whose wait ran out stays listed until then. The
service answers success to an account whose keys it dropped, so the file is read after it.
Named boundary: a request the service never answered while the connection stays would leave every
later answer one request behind, each said as not confirmed until the terminal is started again;
the service has no such path (it answers every `save_config` that holds a key, or the socket
ends).
A switch to `local` loads nothing here: the service does. When that downloads the model, the
terminal asks first, and the frames of that download, which name no chat, give one line at its
start and one at its end (`_on_download`).

WHAT THE AGENT HAS OF THE CHAT. `context` shows the figures the service sent last for the chat on
screen (`context_status`), never another chat's. They come when a worker opens the chat and with
every reply; before that the terminal says when. `restore` has the service's agent read the stored
chat again (`restore_context`); a reply being written there, whoever asked for it, refuses it. The
service answers before the agent has read: a message sent meanwhile is answered from the whole chat
too. Named boundary: with more than one worker (`parallel_main_workers`) the one that reads the chat
first has it; another that holds the same chat keeps its shortened one until it changes chats.

THE LOCAL ENGINE, its vLLM model and GPU memory go over the route the web interface uses
(`/api/system/local-engine`, admin only; `_ask_engine`): the answer to a GET is what the menus
show, a POST starts the switch as a job of the service, and the terminal follows that job and names
its steps like the in-process lane. The job is the service's, so it goes on when this terminal
closes. The request carries the same token as the socket and goes out under the same look at who
listens there. A local model file is the `model` setting, saved by the service (`save_config`), so
everything that follows a saved model does.
A switch cuts off every reply the local model is writing. One this terminal knows of refuses it, as
for a provider switch; for the others (`running_replies` of the route, a number) the screens ask
first (`screens.switch_engine`), in the one question that also names a download, and only a yes gets
here. A service without that field is switched as a browser does it.
Named boundaries: a terminal with an agent of its own is in no count; a reply that starts between the
question and the switch is cut off; and a browser does not ask yet.

WHEN THE CONNECTION ENDS (a restart, an update, a lost connection: they look alike), the reader
thread connects again by itself (`_connect_again`): at once, then every second, after a minute
every five seconds, for as long as it takes. A connection that ends within a minute after its chat
opened goes on with that wait, so a service that keeps ending is not asked at full speed. Each try
finds the service anew and sends the token only where that service's own process listens, which is
looked at before the connection and once more before anything goes out on it (`_try_again`). While
it is not connected nothing is sent, and a typed message goes back into the input box. The top bar
says all of it; a line comes once the wait has lasted SAY_LOST_S.
- It is the old token, always. The service judges it anew at every handshake, so a sign-in that
  was ended stays ended; a new token would need nobody's permission and walk around that. Named
  boundary: a sign-in ended while VAF was stopped is accepted when the account store does not
  answer at that handshake (the service keeps a token it cannot check), until the connection ends.
  After its 12 hours the terminal does not send the token any more: with the local network on, the
  service takes an expired one from this machine for the machine's own window.
- Final (`_end_for_good`), each with a sentence that names `restart`: signed out, too old, another
  protocol version, a first frame that is none, and an answer for another account than the first
  connection's (`accountId` in the greeting), before anything is asked on it.
- The chat is then opened again, and its `history_update` says what became of the turns that were
  open (`_take_up`). The service stores a message with its answer, so a turn the stored chat has
  is shown from there, a turn that still runs in the same process goes on where the screen
  stopped, and one that is neither was cut off: that is said, and it is never sent again by
  itself, since the agent may have acted on it already.
Named boundaries: a message still in the old connection when it is judged as cut off may yet run.
What a turn wrote while the connection was away comes with the chat (`live_replay`), and one that left nothing in the chat counts as running until another turn's frame
shows that it is over (`_carried`); a turn of a browser's that this terminal never saw running and
that ended within a second of the last frame shows when the chat is opened again. The text of a
message not answered before the connection ended is compared with the chat's, so one that is
longer than the service's live record keeps, or that repeats the chat's last question word for
word, can count as cut off. A chat whose file is there and cannot be loaded may be readable
again later: the terminal goes on trying. An update that keeps the version number is not noticed.

REFUSALS. Every `access_denied` the service sends names the client type it answers
(`command`), and goes to the oldest outstanding request of that kind (`_on_denied`), and so does
every other `error` that answers a load (`not_found`, `failed`). A
service started before that field sends none, at the same protocol version: then the
refusal goes to the oldest load, rename, delete or stop still unanswered, and to a message
only when none of those waits (named boundary of that fallback only: a message refused while
one of those also waits is taken for that request's refusal).
"""
from __future__ import annotations

import contextlib
import logging
import threading
import time
import uuid
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from vaf.core import at_files
from vaf.cli.tui_app.local_commands import (
    ENGINE_BROKE_NOTE, GGUF_UNDER_VLLM_NOTE, REPLAY_CAP, SESSION_MISSING_NOTE, SUCCESS_RING_S,
    RESTORED_NOTE, LocalCommands, NothingToExport, check_microphone, emit_optional as _optional,
    start_folder)

logger = logging.getLogger(__name__)

# What `context` and `restore` say when there is nothing to show or to read, and `halt`.
NO_FIGURES_NOTE = "No figures for this chat yet. They come once the agent has read it."
RESTORE_REFUSED_NOTE = "The VAF service could not do this now. The stored chat is unchanged."
RESTORE_CHAT_CHANGED_NOTE = "Another chat opened before the restore went out; nothing was changed."
RESTORE_UNANSWERED_NOTE = "The VAF service did not answer. Try `restore` again."
TOO_OLD_NOTE = "The running VAF service is too old for this. Restart VAF."
HALT_NOTE = "Nothing speaks in this terminal while it is attached to the VAF service."
# Why an `undo`, a switch or a new context limit waits (`_reply_refusal`).
REPLY_NOTE = "A reply is being written; {what} once it has ended (esc stops it)."
# The same without the hint: as a toast over Settings, where esc goes back one menu, and when the
# service knows of a reply that this terminal does not, so esc stops nothing here.
REPLY_PLAIN_NOTE = "A reply is being written; {what} once it has ended."
REPLY_ELSEWHERE_NOTE = ("A reply is being written in {chat}; {what} once it has ended (esc there "
                        "stops it).")
# A switch of the provider, the model or a key (module docstring, WHAT THE SERVICE'S AGENTS TAKE
# OVER). `SAVED_BUT_NOTE` and a setting's toast end in what `_save_config` returns.
SWITCH_RUNNING_NOTE = "A provider switch is still running."
LOCAL_SWITCH_NOTE = "A switch of the local engine or model is still running."
SWITCHED_NOTE = " The VAF service uses it from the next message on."
LOCAL_LOADS_NOTE = " The local model may have to load first; that can take a few minutes."
SAVED_BUT_NOTE = "The choice is saved, but the running VAF service {why}. `vaf restart` applies it."
NOT_TAKEN = "did not take it over"
NOT_CONFIRMED = "did not confirm it"
NOT_ANSWERED = "did not answer; try again."
DOWNLOAD_QUESTION = ("{model} is not on this machine. The VAF service downloads it now, {size}. "
                     "Switch to the local model?")
DOWNLOAD_STARTED_NOTE = ("The VAF service downloads {repo}. The browser shows the progress and can "
                         "cancel it.")
DOWNLOADED_NOTE = "The local model is downloaded."
NOT_DOWNLOADED_NOTE = ("The download of {repo} did not finish{why}. A message tries it again; `model` "
                       "switches back to an API.")
ENGINE_ONLY_NOTE = "The local engine is switched; the provider stays as it was."
PROVIDER_LEFT_NOTE = ("The local engine is switched, but the provider did not move to it on an "
                      "internal error; `model` tries it again.")
SERVICE_LOG = "vllm_install.log in the VAF service's log folder"
MODEL_SET_NOTE = ("The local model is {name}. The VAF service loads it now or with the next "
                  "message; that can take a few minutes.")
MODEL_KEPT_NOTE = "The local model is {name}. It is used once the provider is local."
JOB_LOST_NOTE = ("the connection to the VAF service was lost during the switch, so this terminal "
                 "cannot say how it ended. Settings › Engine shows the engine in use.")
NO_SERVICE_NOTE = "The VAF service is not running."
FAREWELL_RUNNING = " The reply being written goes on there."
CLEARED_NOTE = "Started a new chat with an empty context."
CLEARED_KEPT_NOTE = " The one before stays in the sessions panel (ctrl+s)."
CLEARED_RUNNING_NOTE = " Its reply goes on there."
CLEAR_QUESTION = "Open a new chat with an empty context?"
CLEAR_KEPT_QUESTION = " This chat stays in the sessions panel (ctrl+s)."
UNDO_FOLDER_GONE_NOTE = ("The folder this terminal was started in no longer exists; there is "
                         "nothing to undo.")
UNDO_CUT_OFF_NOTE = (" The connection ended while a reply was being written; it may still be "
                     "writing there.")
UNDO_DELETED_NOTE = (" A chat was deleted while its reply was being written; it may still be "
                     "writing there.")
LOCAL_WAIT_NOTE = "This runs once the `undo` or `export` before it has finished."
NOTHING_STORED_NOTE = "Nothing to export yet: no message of this chat is stored."
NOTHING_STORED_RUNNING_NOTE = (" The service stores a message together with its reply; export "
                               "once the reply has ended.")
EXPORT_RUNNING_CLAUSE = " · The reply being written is not in it yet."
TOOLS_FAILED_NOTE = "The VAF service could not list its tools."
TOOLS_UNANSWERED_NOTE = "The VAF service did not answer with its tools. Try again."
# While this terminal is not connected (module docstring, WHEN THE CONNECTION ENDS).
CLOSED_NOTE = "Not connected to the VAF service; this terminal is connecting again."
LOST_NOTE = ("The connection to the VAF service ended. This terminal connects again by itself. You "
             "can type; send once it is back.")
STILL_AWAY_NOTE = ("VAF is not back yet. An update can take minutes. If VAF was stopped, `vaf "
                   "start` starts it. To go on without it, quit and run `vaf run --local{chat}`.")
UNREADABLE_NOTE = ("VAF is back, but it could not open {chat}. {said} This terminal goes on trying. "
                   "For another chat, quit and run `vaf run`.")
CONNECTED_NOTE = "Connected again."
SIGNED_OUT_NOTE = ("This terminal was signed out. `restart` signs it in again and opens this "
                   "chat.")
EXPIRED_NOTE = ("This terminal's sign-in lasts 12 hours and is over. `restart` signs it in again "
                "and opens this chat.")
OTHER_VERSION_NOTE = ("VAF was updated and no longer works with this older terminal. `restart` "
                      "starts the new one and opens this chat.")
NO_GREETING_NOTE = ("VAF answered in a way this terminal does not understand. `restart` starts it "
                    "anew and opens this chat.")
OTHER_ACCOUNT_NOTE = ("VAF answered for another account, so this terminal stopped before it sent "
                      "anything. `restart` signs it in again.")
UPDATED_NOTE = ("VAF was updated. `restart` runs the new version in this terminal too; this chat "
                "stays.")
CUT_OFF_NOTE = ("The connection ended before your message was answered, and the chat does not "
                "keep it. The up arrow brings it back.")
CUT_OFF_MANY_NOTE = ("The connection ended before your last {n} messages were answered, and the "
                     "chat does not keep them. The up arrow brings them back.")
REPLY_CUT_OFF_NOTE = ("The connection ended while this reply was being written, and the chat does "
                      "not keep it.")
# Behind one of the above when a tool of that turn ran: the agent may have acted.
PART_DONE_NOTE = " Part of it may have been done already."
ELSEWHERE_NOTE = ("Your last message in {chat} may have been cut off; open that chat to see whether "
                  "it was answered.")
UNANSWERED_NOTE = ("Your last message was not answered here. The chat shows it if VAF kept it; the "
                   "up arrow brings it back.")
CHAT_GONE_NOTE = "The chat that was open can no longer be opened; this is a new one."
RESTART_QUESTION = "Restart only this terminal, not VAF? It asks for the password and {chat}."
RESTART_REPLY_NOTE = " The reply being written goes on."
GATE_GONE_NOTE = "That question is no longer open."
SWITCHING_NOTE = "Still opening the chat you picked; send your message once it is open."
OLDER_SERVICE_NOTE = ("The running VAF service is older than this terminal, so the agent works in "
                      "the service's folder and not in yours. `vaf restart` changes that.")
NO_FOLDER_NOTE = ("The agent cannot work in the folder this terminal was started in: {why}. Give it "
                  "full paths, or start the terminal in another folder.")
FILES_TOO_LARGE_NOTE = ("The files named in this message are too large to send together; name fewer "
                        "or smaller ones.")
# How a message that was not sent ends: back in the input box when the box was empty, else
# only said (the app never replaces what the person typed again).
BACK_IN_BOX = "Your message is back in the input box."
NOT_SENT = "Your message was not sent."
CHAT_CHANGED_NOTE = "Another chat opened before your message went out."
# Stopping a turn (module docstring, STOPPING A TURN). NOTHING_RUNNING_NOTE, ALREADY_STOPPING_NOTE
# and the STOPPED_ notes are the in-process lane's too (agent_bridge.py).
NOTHING_RUNNING_NOTE = "Nothing is running in this chat."
CUT_NOTE = ("This reply was too long to be shown whole here. Open another chat and then "
            "this one again to read all of it.")
OLDER_STEPS_NOTE = "1 earlier step of this reply is not shown."
OLDER_STEPS_MANY_NOTE = "{n} earlier steps of this reply are not shown."
ASKED_LATER_NOTE = "Waiting: this message is answered after the current reply."
ASKED_LATER_MANY_NOTE = "Waiting: the last {n} messages are answered after the current reply."
ALREADY_STOPPING_NOTE = "Already stopping the reply."
STOP_CHAT_CHANGED_NOTE = "Another chat opened before the stop went out; nothing was stopped."
STOPPED_NOTE = "Stopped."
STOPPED_DROPPED_NOTE = " Your messages sent after it were dropped too."
STOPPED_WAITING_NOTE = " Waiting messages were dropped too; send them again if needed."
STOPPED_KEPT_NOTE = " Its sub-agents keep running."
DROPPED_ELSEWHERE_NOTE = ("Waiting messages were dropped by a stop elsewhere; send them again if "
                          "needed.")
WAITING_GONE_NOTE = ("The messages waiting in this chat will not be answered any more; send them "
                     "again if needed.")

# How long the boot waits for the service to open the chosen chat, in seconds.
OPEN_TIMEOUT_S = 10.0
# How long `tools` waits for the service's list.
TOOLS_TIMEOUT_S = 10.0
RESTORE_TIMEOUT_S = 10.0
# How long a switch or a setting waits for the service's `config_saved`.
SAVE_TIMEOUT_S = 10.0
# The route of the local engine; how often a running switch is asked for, and how long nobody may
# answer before the terminal stops asking.
ENGINE_ROUTE = "/api/system/local-engine"
JOB_POLL_S, JOB_LOST_S = 1.5, 60.0
# How long quitting waits for the service to answer the removal of an untouched chat.
QUIT_WAIT_S = 2.0
# How long a start stopped by a signal waits for the new chat it already asked for, to
# learn its id and remove it again.
NEW_CHAT_GRACE_S = 1.0

# How long a wait has lasted before a line says so; until then the top bar does.
SAY_LOST_S = 10.0
# Connecting again: the pause between two tries, the longer one after LONG_WAIT_S, which is also
# how long a connection must have lasted for the next wait to start anew.
RETRY_S, RETRY_LONG_S, LONG_WAIT_S = 1.0, 5.0, 60.0
# The token is not used any more this long before its end.
TOKEN_MARGIN_S = 60.0

# How many ended turns, and unanswered messages taken for ended, are remembered.
_REMEMBERED = 64

THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"


class AttachedUnavailable(RuntimeError):
    """What the terminal asked the service and got no answer to (the local engine's state, a
    switch, the local model files). Its text is a sentence for the person, so a menu that renders
    the answer shows the reason."""


# ── the reasoning split ─────────────────────────────────────────────────────────────

class ThinkSplit:
    """The model's reasoning marks, split out of a text that arrives in pieces.

    The same state machine as the terminal's own stream (`_process_agent_message` in
    `vaf/cli/cmd/run.py`): outside a block a `<think>` opens one, inside it a `</think>`
    closes it, and the marks themselves are never shown. A piece may end in the first
    characters of the mark the machine waits for; those are held until the next piece shows
    whether they are the mark, and `flush` gives them back as text. The result is therefore
    the same however the text was cut."""

    def __init__(self) -> None:
        self.in_think = False
        self._held = ""

    def feed(self, text: str) -> List[Tuple[str, str]]:
        """(channel, text) pieces, channel `think` or `reply`, for `text` appended. One walk
        of an index over the text: cutting the rest off after every mark copied it once per
        mark, which on a text dense with marks grew with its square."""
        out: List[Tuple[str, str]] = []
        rest = self._held + str(text or "")
        self._held = ""
        pos, end = 0, len(rest)
        while pos < end:
            mark = THINK_CLOSE if self.in_think else THINK_OPEN
            channel = "think" if self.in_think else "reply"
            at = rest.find(mark, pos)
            if at != -1:
                if at > pos:
                    out.append((channel, rest[pos:at]))
                pos = at + len(mark)
                self.in_think = not self.in_think
                continue
            keep = min(_mark_prefix_len(rest, mark), end - pos)
            if end - keep > pos:
                out.append((channel, rest[pos:end - keep]))
            self._held = rest[end - keep:] if keep else ""
            break
        return out

    def flush(self) -> List[Tuple[str, str]]:
        """What is held, as text of the current channel: the stream is over."""
        held, self._held = self._held, ""
        if not held:
            return []
        return [("think" if self.in_think else "reply", held)]


def deleted_note(session_id, until: Any) -> str:
    """What is said of a deleted chat; `until` is `recoverable_until`, None when nobody can say
    that it comes back."""
    from datetime import datetime
    said = f"session {str(session_id)[:12]} deleted"
    try:
        day = datetime.fromisoformat(until).astimezone().strftime("%Y-%m-%d") if until else ""
    except (TypeError, ValueError, OverflowError, OSError):
        day = ""
    return (f"{said}; `vaf session deleted` shows its entry and `vaf session restore` brings it back "
            f"until {day}") if day else said


def _mark_prefix_len(text: str, mark: str) -> int:
    """The length of the longest end of `text` that is a proper beginning of `mark`."""
    for n in range(min(len(mark) - 1, len(text)), 0, -1):
        if text.endswith(mark[:n]):
            return n
    return 0


def split_reasoning(text: str) -> Tuple[str, str]:
    """(reply, reasoning) of a whole text, by the same split `ThinkSplit` applies piecewise."""
    splitter = ThinkSplit()
    pieces = splitter.feed(text) + splitter.flush()
    return ("".join(t for c, t in pieces if c == "reply"),
            "".join(t for c, t in pieces if c == "think"))


class StreamFeed:
    """The rounds of one turn, fed to the app as the frames grow (module docstring, THE STREAM).

    `update(key, content)`: `key` is the frame's `round` (None for a stream without one),
    `content` the round's whole text so far. Each key keeps what was fed and its own split
    state, so frames of several rounds may interleave: a piece of a round other than the one
    the live bubble shows starts a bubble of its own (`agent_round`). `finish` gives back what
    the splits held; `clear(key)` forgets a retracted round's text without taking it off the
    screen."""

    def __init__(self, events, on_text: Optional[Callable[[], None]] = None) -> None:
        self.events = events
        self._on_text = on_text
        self._fed: Dict[Any, str] = {}
        self._split: Dict[Any, ThinkSplit] = {}
        self._open: Any = _NOTHING
        self.any_bubble = False
        # Every reply piece of the turn, in the order it was shown (the turn's end compares
        # its final text with it).
        self.reply_shown = ""
        self._told_stale = False

    def reset(self) -> None:
        self._fed.clear()
        self._split.clear()
        self._open = _NOTHING
        self.any_bubble = False
        self.reply_shown = ""

    def add_reply(self, text: str) -> None:
        """Reply text beyond the streamed rounds (the turn's final text went further), shown
        in the bubble on screen, or in a bubble of its own when none is open."""
        self._emit(self._open if self._open is not _NOTHING else _FINAL_KEY, [("reply", text)])

    def seal(self) -> None:
        """The live bubble was closed by something else (a standalone message): the next piece
        of any round starts a new one."""
        self._open = _NOTHING

    def update(self, key, content) -> bool:
        """Feed what `content` adds for `key`; True when it extended what was fed."""
        content = content if isinstance(content, str) else ""
        fed = self._fed.get(key, "")
        if not content.startswith(fed):
            if not self._told_stale:
                logger.debug("a stream frame did not extend what was shown; nothing fed")
                self._told_stale = True
            return False
        suffix = content[len(fed):]
        self._fed[key] = content
        if suffix:
            self._emit(key, self._split.setdefault(key, ThinkSplit()).feed(suffix))
        return True

    def fed(self, key) -> str:
        """The text of this round that was fed."""
        return self._fed.get(key, "")

    def skip(self, key, content) -> None:
        """This much of the round is not shown; what goes past it is."""
        if isinstance(content, str) and content.startswith(self.fed(key)):
            self._fed[key] = content

    def clear(self, key=None) -> None:
        """A retraction: the round (`key`, else the one on screen) starts over, below."""
        if key is None and self._open is not _NOTHING:
            key = self._open
        self._fed.pop(key, None)
        self._split.pop(key, None)
        self._open = _NOTHING

    def finish(self) -> None:
        """The turn is over: every round's held characters, each in its own bubble."""
        for key in list(self._split):
            self._emit(key, self._split[key].flush())

    def _emit(self, key, pieces) -> None:
        pieces = [(c, t) for c, t in pieces if t]
        if not pieces:
            return
        if not self.any_bubble:
            self.events.agent_message_start()
            self.any_bubble = True
        elif self._open != key:
            _optional(self.events, "agent_round", key if isinstance(key, int) else 0)
        self._open = key
        for channel, text in pieces:
            if channel == "think":
                self.events.agent_think(text)
            else:
                if self._on_text is not None:
                    self._on_text()
                self.reply_shown += text
                self.events.agent_chunk(text)


_NOTHING = object()


# ── the chat list in the panel's shape ─────────────────────────────────────────────

def panel_rows(sessions) -> List[Dict[str, Any]]:
    """The wire's chat list (`session_list_payload` in vaf/core/session.py) in the shape the
    sessions panel reads (`SessionManager.list_ui`'s rows)."""
    rows = []
    for item in sessions or []:
        if not isinstance(item, dict):
            continue
        app_room = item.get("appRoom")
        app_room = app_room if isinstance(app_room, dict) else {}
        row = {
            "id": str(item.get("id") or ""),
            "name": str(item.get("title") or ""),
            "message_count": item.get("messageCount") or 0,
            "updated_at": str(item.get("date") or ""),
            "kind": item.get("kind") or "chat",
            "room_id": item.get("roomId"),
            "room_kind": item.get("roomKind") or "",
            "members": item.get("members") or 0,
            "closed": bool(item.get("closed")),
            "unread": item.get("unread") or 0,
            "invited": bool(item.get("invited")),
            "invited_by": item.get("invitedBy") or "",
            "app_room": {"connected": bool(app_room.get("connected"))},
        }
        rows.append(row)
    return rows


# ── the bridge ─────────────────────────────────────────────────────────────────────

class _Stop:
    """One stop of a chat, from the press until it is over (module docstring, STOPPING A TURN).
    `ask`: its request (`_asks`), which tells its acknowledgement from an earlier stop's;
    `waits`: this terminal's messages that had not ended at the press; `with_another`: more
    than one turn went with it; `dropped`: one of them never ran; `others`: one did not that
    the screen calls waiting; `acked` and `kept`: what the service answered."""
    __slots__ = ("ask", "waits", "with_another", "dropped", "others", "acked", "kept")

    def __init__(self, ask, waits, with_another: bool) -> None:
        self.ask = ask
        self.waits = set(waits)
        self.with_another = with_another
        self.dropped = self.others = self.acked = self.kept = False


def _turn_of(frame) -> Optional[str]:
    """The turn a frame names, or None."""
    turn = frame.get("turnId")
    return turn if isinstance(turn, str) and turn else None


def _end_of(frame) -> Any:
    """What a `message_complete` is known by: its turn, or the text of one that names none."""
    turn = _turn_of(frame)
    return ("", str(frame.get("content") or "").strip()) if turn is None else turn


def _remember(kept: "OrderedDict", key, value=None) -> None:
    kept[key] = value
    kept.move_to_end(key)
    while len(kept) > _REMEMBERED:
        kept.popitem(last=False)


def _count(value: Any) -> int:
    """A figure of a frame as a number that can be drawn; 0 for anything that is none."""
    try:
        return max(0, min(int(value), 10 ** 12)) if isinstance(value, (int, float)) else 0
    except (OverflowError, ValueError):         # infinite, or not a number
        return 0


class ServiceBridge(LocalCommands):
    """The app's bridge contract over the service's `/ws`. `socket` sends frames
    (`send(type, **fields)`), reads them (`recv(timeout)`, None once the connection ended)
    and closes (`ServiceSocket`); `end_token` ends this terminal's token, once. What needs no
    agent is `LocalCommands`' (local_commands.py)."""

    attached = True
    agent = None

    DECISIONS = {"once": "allow_once", "chat": "allow_chat", "always": "allow_always",
                 "cancel": "cancel"}

    def __init__(self, socket, events, *, end_token: Optional[Callable[[], None]] = None,
                 token: str = "", token_ends: float = 0.0, service=None) -> None:
        """`token`, the end of its 12 hours (`token_ends`, time of day) and the `service` it was
        given to are for connecting again."""
        self._socket = socket
        self._token, self._token_ends = token, token_ends
        self._service_pid = service.pid if service is not None else 0
        # The account the service named on the first connection; it answers for no other one.
        self._account = _account_of(socket)
        # While not connected: the wait of `_connect_again`, the turns that were open on screen
        # (`_connection_ended`), and the sentence of an end that is final. `_opened`: the
        # `history_update` that opened the chat; `_heard`: when the last frame came.
        self._wait: Any = None
        self._open = SimpleNamespace(mine={}, guessed=set(), seen=_NOTHING, elsewhere={},
                                     heard=0.0)
        self._ended_note = ""
        self._opened: Dict[str, Any] = {}
        self._opened_at = self._heard = 0.0
        self._told_update = False
        # The turn seen running that a reconnect left open in the chat on screen, by its id; and per
        # chat not on screen the turns that were open when a connection to this process ended, None
        # for a message the service had not answered (`_cut_off`, `_settle_left`).
        self._carried: Optional[str] = None
        self._bubble_turn: Optional[str] = None     # the turn that the bubble's own frames named
        self._undecided: set = set()    # turns that are over if the replay has nothing of them,
                                        # None for VAF's own words on the screen
        self._left: Dict[str, set] = {}
        self.events = events
        self._end_token = end_token
        self.session = SimpleNamespace(id="", name="", messages=[])
        self.history: list = []
        self.farewell = ""
        self._lock = threading.Lock()
        # This terminal's messages that have not ended, per chat: `client_id` -> the turn it
        # became (None until the service answered it). A chat left while its turn runs keeps
        # them: that turn's `message_complete` reaches every connection of the account, and
        # opening the chat again settles the rest (`_match_history`).
        self._unfinished: Dict[str, Dict[str, Optional[str]]] = {}
        # Whether this service answers messages (its first `chat_queued` came), and the
        # unanswered messages taken for ended until then (`_guess_ended`), with their chat.
        self._answers = False
        self._guessed: "OrderedDict[str, str]" = OrderedDict()
        # The turns that ended lately: whether they were dropped, and whether they have left
        # the queue. An end can come before the answer that names its message, and a late
        # frame of a turn that left must not count as a running one.
        self._over: "OrderedDict[str, Tuple[bool, bool]]" = OrderedDict()
        self._tools_ran = False
        # A tool of the turn on screen was cut off by a stop, from here or from elsewhere.
        self._tool_stopped = False
        self._streaming = False
        self._tool_starts: Dict[str, Tuple[str, str]] = {}     # call -> (tool, its start)
        # What is on the screen already, for a `live_replay` (module docstring): the tool steps of
        # the open turn, and the ends that were drawn (`_end_of`), True when a replay brought one or
        # the turn was closed here without a frame of its end.
        self._steps: set = set()
        self._drawn: "OrderedDict[str, bool]" = OrderedDict()
        self._replaying = False
        # The questions that wait for the replay to stand below them, and the rounds on the screen
        # whose text the live record had cut.
        self._held: List[Dict[str, Any]] = []
        self._cut: set = set()
        # The rounds on the screen that the live record had with less text: a retry may have begun
        # them anew. And what was drawn of the turn that ended last (turn, tools, texts): the
        # runner's correction pass can go on in it.
        self._begun_anew: set = set()
        self._ended: Tuple[Optional[str], set, Dict[Any, str]] = (None, set(), {})
        # The turns the screen says are answered later (`ASKED_LATER_NOTE`), until each has left.
        self._asked_later: set = set()
        # How many ends of a turn that names no id were told, per chat (`_runs_unseen`).
        self._unnamed_ends: Dict[str, int] = {}
        # While the avatar shows that a turn worked: the timer that ends it.
        self._ring: Optional[threading.Timer] = None
        # The machine-level job the service runs, as last heard; None when it runs none.
        self._job: Optional[Dict[str, Any]] = None
        self._rows: List[Dict[str, Any]] = []
        self._list_wanted = False
        # The open request for the tool list and the one of `restore`, each with its timer
        # (`_wait_for`). The service also sends a tool list on its own, at the connect: only one
        # asked for opens the overlay.
        self._waits: Dict[str, Dict[str, Any]] = {}
        # Every `restore` of this connection without an answer, oldest first, also one no longer
        # waited for: the service answers in order, so a late answer settles its own request
        # (`_restore_answered`). The tool list needs none of this: a late one is a right one.
        self._restores: List[Dict[str, Any]] = []
        # What `context` shows: the last figures of the chat on screen; empty for none yet.
        self._figures: Dict[str, Any] = {}
        self._local_lock = threading.Lock()
        # The `save_config` and the `get_models` requests without an answer, in the order they were
        # sent; what to say while a switch runs ("" for none); and the download a switch to
        # `local` from here waits for: the model asked about, then the repo once the service
        # downloads it ("" for none).
        self._saves: List[Dict[str, Any]] = []
        self._model_lists: List[Dict[str, Any]] = []
        self._save_lock = threading.Lock()
        self._switching = ""
        self._awaited_model = self._downloading = ""
        # Why the question before `undo` warns (`_undo_warning`): nothing says any more when a
        # reply ends. The connection ended while one was being written, until none of `_left` can
        # still write; or its chat was deleted, until another process of the service answers. Two
        # facts, because the first can end while the second stays.
        self._cut_off = self._chat_deleted = False
        # Every chat a list has shown: one of them that a later list lacks was deleted.
        self._listed: set = set()
        # The chat switches the service has not answered, in the order they were sent. The
        # service handles one connection's frames in order, so the answers come in that order,
        # also the late answer of a switch whose wait ran out (`expired`). A switch is matched
        # by its answer (`_on_history`), never by being the latest. `passed` is the
        # `client_id` of the first message sent after the request: the message moves the
        # service on, so the answer is not shown. `back` marks this terminal's own request
        # for the chat on screen (`_keep_shown`).
        self._switches: List[Dict[str, Any]] = []
        # Whether the service sent this connection another chat since it last answered for the
        # one on screen (`_keep_shown`).
        self._away = False
        # Whether this service marks the answer to a load (`live`); the chat it opens at the
        # connect shows it.
        self._marks_live = False
        # New chats whose answer came too late to be shown, until the service removed them.
        self._unopened: set = set()
        # Requests the service may refuse and has not answered (`_asks`): an `access_denied`
        # goes to the oldest of the kind its `command` names (`_on_denied`). A message's entry
        # names it (`client_id`).
        self._asks: List[Dict[str, Any]] = []
        # The turn seen running per chat (this terminal's or a browser's), from its frames to
        # its end, None when no frame named it; the stops that are not over; and the messages a
        # stop from elsewhere dropped: per chat those of the burst already told, and the chats
        # whose note waits for the bubble to close.
        self._running_seen: Dict[str, Optional[str]] = {}
        self._stops: Dict[str, _Stop] = {}
        self._drop_told: Dict[str, set] = {}
        self._drop_due: set = set()
        self._state_lock = threading.RLock()
        # (chat id, new name, lists seen) until the service's chat list shows the rename.
        self._renaming: Optional[List[Any]] = None
        # Chats this bridge created and nobody wrote in yet: left behind, they are removed
        # (the service removes only a chat that is still untouched).
        self._husks: set = set()
        self._made: set = set()
        self._husk_gone = threading.Event()
        # The chat the person sees: set once the app has shown it (the switch's events
        # return when the screen has them). A message goes only to that chat.
        self._shown_id = ""
        self._closed = False
        self._stopping = threading.Event()
        self._reader: Optional[threading.Thread] = None
        self._feed = StreamFeed(events, on_text=self.note_streaming_started)
        # Which optional fields of `chat` the service takes, and the folder this terminal's
        # messages work in (module docstring, THE FOLDER).
        self._chat_fields = _fields_taken(socket)
        self.work_folder = ""
        # Said once under the opened conversation (`request_transcript_replay`); `run_tui` puts
        # what `vaf run` has to say in front.
        self.start_notes = [] if "workFolder" in self._chat_fields else [OLDER_SERVICE_NOTE]

    def take_folder(self, folder: str) -> None:
        """Work in ``folder``, the one this terminal was started in, when the account it acts as
        may write there; said once at the start when it may not. The service judges it again
        for every message."""
        if "workFolder" not in self._chat_fields:
            return
        from vaf.core.config import get_local_admin_scope_id
        from vaf.core.workspace_guard import claimed_work_folder
        self.work_folder, why = claimed_work_folder(
            folder, user_scope_id=get_local_admin_scope_id(), user_role="admin")
        if why:
            self.start_notes.append(
                NO_FOLDER_NOTE.format(why=why if folder else "it does not exist"))

    # ── opening the chat (boot, before the reader runs) ─────────────────────────────
    def open_chat(self, session_id: Optional[str], timeout: float = OPEN_TIMEOUT_S,
                  should_stop: Optional[Callable[[], bool]] = None) -> None:
        """Open `session_id`, or a new chat, and wait for the service's answer. Raises
        `ChatRefused` when the service says that it cannot be opened or does not answer, and
        AttachFailed as soon as `should_stop()` says a signal was recorded (the wait is read
        in short slices for that)."""
        if should_stop is not None and should_stop():
            raise AttachFailed()                # before anything is asked of the service
        request = self._new_switch("load" if session_id else "new",
                                   str(session_id) if session_id else None, timer=False)
        if session_id:
            self._socket.send("load_session", id=str(session_id))
        else:
            self._socket.send("new_session")
        deadline = time.monotonic() + timeout
        stop_at = None
        while request in self._switches:
            if should_stop is not None and should_stop():
                # A new chat asked for is made by the service whether or not this start goes
                # on: its answer, which names it, is waited for a moment, so the boot's
                # cleanup can remove it. A load leaves nothing behind.
                if stop_at is None:
                    stop_at = time.monotonic() + (NEW_CHAT_GRACE_S if not session_id else 0.0)
                if time.monotonic() >= stop_at:
                    raise AttachFailed()
            left = deadline - time.monotonic()
            if left <= 0:
                raise ChatRefused(_not_opened(session_id))
            try:
                frame = self._socket.recv(timeout=min(left, 0.25) if should_stop else left)
            except TimeoutError:
                continue
            if frame is None:
                raise ChatRefused("The VAF service closed the connection before it opened "
                                  "the chat.")
            if frame.get("type") == "error":
                code = frame.get("code")
                if code == "access_denied":
                    raise ChatRefused(f"The VAF service refused to open {self._named(session_id)}.",
                                      gone=True)
                if frame.get("command") == "load_session":
                    if code == "not_found":
                        raise ChatRefused(f"C{self._named(session_id)[1:]} does not exist any "
                                          "more. `vaf session list` shows the chats.", gone=True)
                    raise ChatRefused(f"The VAF service could not open {self._named(session_id)}. "
                                      f"{_sentence_of(frame)} `vaf session list` shows the chats.",
                                      said=_sentence_of(frame))
            self._on_frame(frame, booting=True)

    def _named(self, sid) -> str:
        """How a sentence names a chat: by its title in the list, else by its whole id."""
        title = next((r["name"] for r in self._rows if r.get("id") == sid), "")
        return _chat_label(title, sid) if title else f"chat {sid}"

    def start(self) -> None:
        """Start reading the service's frames on a daemon thread of its own, once. The app
        starts it from its mount (its first `request_session_list`), when the screen can draw
        what arrives: a frame read before that (the open question a chat re-sends when it is
        opened) would reach an app that is not running yet and be lost. Until then the
        frames wait in the connection."""
        with self._lock:
            if self._reader is not None or self._stopping.is_set():
                return
            self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                            name="vaf-attach-reader")
        # Before the reader: an end it hears must come after this.
        self._held = self._open_questions(self._opened)
        self._mark_running(self._opened)
        if self.turn_running:
            self._presence("thinking")
        self._reader.start()
        self._ask_for_jobs()

    def _read_loop(self) -> None:
        while True:
            try:
                frame = self._socket.recv(None)
            except Exception:
                frame = None
            if frame is None:
                self._connection_ended()
                if self._connect_again():
                    self._ask_for_jobs()
                    continue
                return
            try:
                self._on_frame(frame)
            except Exception:
                logger.debug("frame not shown", exc_info=True)

    # ── connecting again (module docstring, WHEN THE CONNECTION ENDS) ────────────────
    @property
    def restart_chat(self) -> str:
        """The chat `restart` opens again, or "" for one without a message."""
        return str(self.session.id) if self.session.messages else ""

    @property
    def _not_connected(self) -> str:
        """What a command says while nothing can be sent."""
        return self._ended_note or CLOSED_NOTE

    def _connection_ended(self) -> None:
        """Nothing is waited for on this connection any more. What was open in the chat on screen
        is kept for `_take_up`."""
        sid = str(self.session.id)
        self._closed = True
        self._end_ring()
        self._draw_held()
        with self._lock:
            if self._unfinished or self._running_seen:
                self._cut_off = True
            waits = {chat: dict(turns) for chat, turns in self._unfinished.items()}
            guessed = dict(self._guessed)
            for client, chat in guessed.items():
                # Taken for ended by the end of a turn that may not have been its own.
                waits.setdefault(chat, {}).setdefault(client, None)
            self._open = SimpleNamespace(
                mine=waits.pop(sid, {}), guessed=set(guessed),
                seen=self._running_seen.get(sid, _NOTHING),
                elsewhere={chat: list(turns.values()) for chat, turns in waits.items()},
                heard=self._heard)
        self._take_wait("tools")
        restoring = self._take_wait("restore")
        with self._state_lock:
            self._restores = []
        with self._save_lock:
            unanswered = [*self._saves, *self._model_lists]
            self._saves, self._model_lists = [], []
        for request in unanswered:
            request["done"].set()
        if not self._stopping.is_set():
            self.events.presence("connecting", "")
            if restoring:
                self.events.system_note(RESTORE_UNANSWERED_NOTE)
            with self._state_lock:
                waited = [r for r in self._switches if not r["expired"]]
            for request in waited:
                self._cancel_timer(request)
                self._switch_timed_out(request)
            # The service asks again when the chat is opened, if it still waits.
            self.events.gate_decision("the connection ended")
        self._forget_requests()

    def _forget_requests(self) -> None:
        """No request and no turn of an ended connection is answered on another one."""
        with self._state_lock:
            for request in list(self._switches):
                self._end_switch(request)
            self._asks.clear()
            self._away = self._marks_live = False
            self._unopened.clear()
        with self._lock:
            for kept in (self._unfinished, self._running_seen, self._stops, self._drop_told,
                         self._drop_due, self._guessed):
                kept.clear()
            self._carried = None
            self._undecided = set()

    def _connect_again(self) -> bool:
        """Try until the chat is open on a new connection (True), or until the terminal quits or
        no try can help any more (False)."""
        now = time.monotonic()
        goes_on = self._wait is not None and now - self._opened_at < LONG_WAIT_S
        if not goes_on:
            self._wait = SimpleNamespace(since=now, lost=False, away=False, said=False)
        refused = ""                    # what VAF said about the chat, the last time it was asked
        wait, ended = self._wait, now
        while True:
            pause = 0.0
            if goes_on:
                pause = RETRY_S if time.monotonic() - wait.since < LONG_WAIT_S else RETRY_LONG_S
            if self._stopping.wait(pause):
                return False
            goes_on = True
            final, answered = None, ""
            try:
                if self._try_again():
                    self._opened_at = time.monotonic()
                    return True
            except _Final as exc:
                final = str(exc)
            except ChatRefused as exc:
                answered = exc.said
            except (AttachFailed, Exception):       # AttachFailed is a SystemExit
                logger.debug("connecting again failed", exc_info=True)
            if self._stopping.is_set():
                return False
            if final:
                self._end_for_good(final)
                return False
            if answered:
                # VAF is back and answers; the notes about a VAF that is away would be wrong.
                if answered != refused:
                    refused, wait.said = answered, True
                    self.events.system_note(UNREADABLE_NOTE.format(
                        chat=self._named(str(self.session.id)), said=answered))
                continue
            if not wait.lost and time.monotonic() - ended >= SAY_LOST_S:
                wait.lost = wait.said = True
                self.events.system_note(LOST_NOTE)
            elif not wait.away and time.monotonic() - ended >= LONG_WAIT_S:
                wait.away = wait.said = True
                chat = f" --session {self.restart_chat}" if self.restart_chat else ""
                self.events.system_note(STILL_AWAY_NOTE.format(chat=chat))

    def _try_again(self) -> bool:
        """One try: whether the chat is open again. Raises `_Final` when no later one can help.
        There is no way to the connection around the look at who listens there."""
        from vaf.harness import ws_client
        if time.time() >= self._token_ends - TOKEN_MARGIN_S:
            raise _Final(EXPIRED_NOTE)
        found = self._serving()
        if found is None:
            return False
        service, base, look = found
        try:
            socket = ws_client.ServiceSocket.connect(self._token, base=base, look=look)
        except ws_client.ServiceRefused as exc:
            if exc.final:
                raise _Final({ws_client.SIGNED_OUT: SIGNED_OUT_NOTE,
                              ws_client.OTHER_VERSION: OTHER_VERSION_NOTE}.get(
                                  exc.final, NO_GREETING_NOTE)) from None
            raise
        try:
            if self._account and _account_of(socket) != self._account:
                raise _Final(OTHER_ACCOUNT_NOTE)        # nothing was sent on this connection
            # `shutdown` closes this one from here on. It sets `_stopping` before it looks: a
            # socket that came too late for it is asked nothing (`open_chat`) and closed here.
            self._socket = socket
            self._forget_requests()
            before = self.session
            gone = self._open_again(str(before.id))
            self._take_up(before, gone, same=service.pid == self._service_pid)
        except BaseException:
            socket.close()
            raise
        self._service_pid = service.pid
        return True

    def _open_again(self, sid: str) -> bool:
        """Open the chat on screen on the new connection, or a new one when it is gone (True)."""
        stop = self._stopping.is_set
        if _has_file(sid):
            try:
                self.open_chat(sid, OPEN_TIMEOUT_S, stop)
                return False
            except ChatRefused as exc:
                if not exc.gone:
                    raise
        self.open_chat(None, OPEN_TIMEOUT_S, stop)
        return True

    def _take_up(self, before, gone: bool, *, same: bool) -> None:
        """The chat is open again: `before` is what this terminal had of it, `self.session` what
        the service has now. `gone`: it is another, new chat. `same`: the service's process is
        the one of the connection before, so a turn may still run."""
        sid, stored = str(self.session.id), self.session.messages
        was, active = self._open, same and self._opened.get("isActive") is True
        mine, seen = dict(was.mine), was.seen
        known = {_turn_of(m) for m in before.messages}
        texts = {m["client_id"]: m["content"] for m in before.messages if "client_id" in m}
        # A message the service had not answered yet is found by its text.
        free = [m for m in stored if m.get("role") == "user" and _turn_of(m)
                and _turn_of(m) not in known]
        for client, turn in mine.items():
            found = next((m for m in free if turn is None and _says_same(
                m, texts.get(client, ""))), None)
            if found is not None:
                mine[client] = _turn_of(found)
                free = [m for m in free if m is not found]
        for client in was.guessed.intersection(mine):
            # A service that names no turns stores none either: its text there is its end.
            if mine[client] is None and any(m.get("role") == "user" and not _turn_of(m)
                                            and _says_same(m, texts.get(client, ""))
                                            for m in stored):
                del mine[client]
        asked = {_turn_of(m) for m in stored if m.get("role") == "user"} - {None}
        answered = {_turn_of(m) for m in stored if m.get("role") == "assistant"} - {None}
        others = [m for m in stored if _stamp(m) > was.heard + 1.0
                  and _turn_of(m) not in known.union(mine.values(), (seen,)) - {None}
                  and _end_of(m) not in self._drawn]
        refusals = {turn: m for turn, m in _refusals(stored).items() if turn != self._bubble_turn
                    or str(m.get("content") or "").strip().startswith(self._feed.reply_shown.strip())}
        answered |= set(refusals)
        # One that came live did so under its turn.
        others = [m for m in others if not any(
            m is refusal and turn in self._drawn and any(
                old.get("role") == "assistant" and _says_same(old, str(m.get("content") or ""))
                for old in before.messages) for turn, refusal in refusals.items())]
        # A question something was stored behind is over, and the last ones may run or wait. What the
        # chat lacks, or shows as open while nothing runs, may have left the queue just now: then the
        # replay behind this history has the rest (`_on_replay` decides). Another process has none.
        replayed = same and not gone and "live" in self._opened
        last = ({_turn_of(m) for m in self._open_questions(dict(self._opened, isActive=True))}
                if replayed else asked if active else set()) - answered
        lacking = ({self._bubble_turn, *mine.values()} - asked - answered - {None} if replayed
                   else set())
        open_turns = last | lacking
        runs = {client: turn for client, turn in mine.items() if turn in open_turns}
        cut = [client for client, turn in mine.items() if turn not in asked | answered | open_turns]
        # VAF's own words on the screen, without their end, are over: the chat has them whole, or
        # later ones. They name no turn, and a question that waits behind them counts as what runs.
        words = self._feed.reply_shown.strip() if self._feed.fed(None) else ""
        told = bool(words) and any(
            m.get("role") == "assistant" and _turn_of(m) is None
            and (m in others or str(m.get("content") or "").strip().startswith(words))
            for m in stored)
        # The turn seen running, which can be a browser's or one nobody asked for.
        partial = self._feed.any_bubble or bool(self._steps)
        # Nothing was said to these questions; what is on the screen can be VAF's own words.
        over = set() if partial and not told else asked - open_turns
        reply_runs = reply_here = False
        if seen is not _NOTHING and seen not in mine.values():
            # One that names no turn is over once an answer was stored: a chat does one at a time.
            reply_here = (seen in answered or seen in over if seen
                          else told or any(m.get("role") == "assistant" for m in others))
            reply_runs = (seen in open_turns or (active and seen not in asked)) and not reply_here
        elif seen is not _NOTHING:
            reply_runs, reply_here = seen in runs.values(), seen in answered or seen in over
        reply_cut = seen is not _NOTHING and not reply_runs and not reply_here
        # A question that waited on the screen and was answered meanwhile.
        waited = {_turn_of(m) for m in before.messages if m.get("role") == "user"
                  } - {_turn_of(m) for m in before.messages if m.get("role") == "assistant"
                       } - set(_refusals(before.messages))
        late = waited.union(mine.values()) & answered - set(self._drawn)
        # What the chat does not keep would be gone from a screen drawn anew: the rest goes below it.
        only_here = partial and (reply_cut or (reply_runs and not active)) and not told and not gone
        redraw = not only_here and (
            told or (reply_here and not reply_runs) or len(runs) + len(cut) < len(mine) or bool(late)
            or (gone and bool(before.messages)))
        if only_here:
            # The questions of `late` are on the screen.
            said = [refusals[turn] for turn in late if turn in refusals]
            others = [m for m in stored if m in others or m in said
                      or (_turn_of(m) in late and m.get("role") != "user")]
        part_done = PART_DONE_NOTE if reply_cut and self._tools_ran else ""

        with self._lock:
            if runs:
                self._unfinished[sid] = runs
            if reply_runs:
                self._running_seen[sid] = seen
            if not same:
                self._left.clear()          # none of them runs in another process
                self._chat_deleted = False
            left = dict(was.elsewhere) if same else {}
            if same and gone and (was.mine or seen is not _NOTHING):
                # The chat on screen was replaced, so it is one of those not on screen now: what
                # was open there may still write. `_drop_deleted` tells whether it was deleted.
                left[str(before.id)] = [*was.mine.values(), *(() if seen is _NOTHING else (seen,))]
            for chat, turns in left.items():
                self._left.setdefault(chat, set()).update(turns)
            if not self._left:
                self._cut_off = False
            elif not active:
                self._settle_left(sid)
        self._drop_deleted()                # the list of this connection came before
        self._streaming = False
        if gone:
            self._no_figures()              # another chat: its own are not known yet
        if redraw:
            self._forget_turn()
            self._drawn.clear()
            self._draw_transcript(self._opened, stored, True)
        elif reply_cut or (self._feed.any_bubble and not reply_runs):
            self._close_turn("")
        self._carried = seen if reply_runs else None
        self._undecided = lacking if active else open_turns
        if self._feed.any_bubble and self._feed.fed(None) and self._bubble_turn is None:
            self._undecided = self._undecided | {None}
        if gone or not stored:
            self._husks.discard(str(before.id))
            if sid in self._made:
                self._husks.add(sid)
        if self._wait.said:
            self._wait.said = False
            self.events.system_note(CONNECTED_NOTE)
        if gone and before.messages:
            self.events.system_note(CHAT_GONE_NOTE)
        if cut:
            self.events.system_note((CUT_OFF_NOTE if len(cut) == 1
                                     else CUT_OFF_MANY_NOTE.format(n=len(cut)))
                                    + (part_done if seen in mine.values() else ""))
        if reply_cut and (seen not in mine.values() or seen in asked):
            self.events.system_note(REPLY_CUT_OFF_NOTE + part_done)
        if not gone and self._asked_later - asked - answered - {seen, *mine.values()}:
            self.events.system_note(WAITING_GONE_NOTE)
        self._asked_later &= last
        self._say_elsewhere(same)
        if others and not redraw and not gone:
            self._draw_transcript(self._opened, others, False)
        self._read_greeting()
        if gone:
            _optional(self.events, "chrome_changed")
        if self._renaming is not None:
            self._renaming[2] = 2           # this connection's first list decides it
            self._check_rename()
        if self._list_wanted:
            self._list_wanted = False
            _optional(self.events, "session_list", list(self._rows))
        self._mark_running(self._opened)
        self._closed = False                # the screen is right: from here on messages go out
        self._show_presence()

    def _say_elsewhere(self, same: bool) -> None:
        """Name the chats not on screen in which a message was open: in the same process
        (`same`) one the service had taken goes on, and any other may be lost."""
        for chat, turns in self._open.elsewhere.items():
            if not same or None in turns:
                name = next((r["name"] for r in self._rows if r.get("id") == chat), "")
                self.events.system_note(ELSEWHERE_NOTE.format(chat=_chat_label(name, chat)))

    def _read_greeting(self) -> None:
        """What the service that answered now can take, and whether VAF was updated."""
        from vaf.core.update_check import version_on_disk
        had, self._chat_fields = self._chat_fields, _fields_taken(self._socket)
        if "workFolder" in self._chat_fields - had:
            self.start_notes = []
            self.take_folder(start_folder())
            self.say_start_notes()
        from vaf import __version__
        if not self._told_update and version_on_disk() not in ("", __version__):
            self._told_update = True
            self.events.system_note(UPDATED_NOTE)

    def _end_for_good(self, sentence: str) -> None:
        """No later try can help: `sentence` says why, now and to every later command."""
        self._ended_note = sentence
        was, part_done = self._open, PART_DONE_NOTE if self._tools_ran else ""
        if was.seen is not _NOTHING or self._feed.any_bubble:
            self._close_turn("")
        self.events.system_note(sentence)
        if was.mine:
            self.events.system_note(UNANSWERED_NOTE + part_done)
        self._say_elsewhere(False)
        self.events.presence("disconnected", "")

    # ── the frames ──────────────────────────────────────────────────────────────────
    def _on_frame(self, frame: Dict[str, Any], booting: bool = False) -> None:
        self._heard = time.time()
        kind = frame.get("type")
        if kind == "session_list":
            if not isinstance(frame.get("sessions"), list):
                return              # no list of chats: read as an empty one, every chat was deleted
            self._rows = panel_rows(frame["sessions"])
            self._drop_deleted()
            if not booting:
                self._check_rename()
            if self._list_wanted and not booting:
                self._list_wanted = False
                _optional(self.events, "session_list", list(self._rows))
            return
        if kind == "history_update":
            self._on_history(frame, booting)
            return
        if kind == "session_delete_result":
            self._on_deleted(frame)
            return
        if kind == "error":
            self._on_error(frame)
            return
        if booting:
            return
        if kind == "chat_queued":
            self._on_chat_queued(frame)     # for any chat: the person may have left it since
            return
        if kind == "tools_list":
            self._on_tools(frame)           # names no chat
            return
        if kind == "context_restore":
            self._on_restored(frame)        # for any chat: the person may have left it since
            return
        if kind in ("config_saved", "models_list"):
            waiting = self._saves if kind == "config_saved" else self._model_lists
            with self._save_lock:
                request = waiting.pop(0) if waiting else None
            if request is not None:
                request["answer"] = frame
                request["done"].set()
            return
        if kind in ("model_download_progress", "model_download_done"):
            self._on_download(frame)
            return
        if kind == "maintenance_progress":
            self._on_maintenance(frame)
            return
        sid = str(frame.get("sessionId") or "")
        if sid != str(self.session.id):
            # A chat no longer on screen: its ends count, nothing is drawn.
            if kind == "message_complete":
                self._end_turn(sid, _turn_of(frame))
            elif kind == "turn_left_queue":
                self._end_turn(sid, _turn_of(frame), dropped=frame.get("dropped") is True,
                               left=True)
            elif kind == "generation_stopped":
                self._take_ask("stop", sid)
            return
        handler = _HANDLERS.get(kind)
        if handler is not None:
            handler(self, frame)

    def _on_history(self, frame: Dict[str, Any], booting: bool) -> None:
        self._marks_live = self._marks_live or "live" in frame
        # The chat the service opened on its own at connect (`autoLoad`) is never the one
        # this terminal chose.
        if frame.get("autoLoad"):
            return
        sid = str(frame.get("sessionId") or "")
        messages = [m for m in (frame.get("messages") or []) if isinstance(m, dict)]
        with self._state_lock:
            # One step with `submit_turn`'s check: a message either overtakes this answer, or
            # finds another chat open and is not sent.
            # A repaint of the chat answers no request and does not list the messages that wait.
            # It has messages and no `live`: a load's answer has `live`, a new chat's no messages.
            repaint = self._marks_live and "live" not in frame and bool(messages)
            request, newer = ((None, False) if repaint
                              else self._answered_switch(sid, bool(messages)))
            # Not shown: no switch's answer (a repaint), this terminal's own request, one a message overtook, and a late answer to a switch the person was
            # told had failed with a newer switch on its way, whose answer decides.
            shown = (request is not None and not request["back"] and not request["passed"]
                     and not (request["expired"] and newer))
            previous = self.session
            if shown:
                name = next((r["name"] for r in self._rows if r.get("id") == sid), "") or ""
                self.session = SimpleNamespace(id=sid, name=name, messages=messages)
            if sid != str(self.session.id):
                self._away = True
            elif request is not None:
                self._away = False
        if not shown:
            if request is not None and request["mode"] == "new":
                self._unopened.add(sid)         # opened too late: it is removed again
                self._remove_untouched(sid)
            elif request is not None and sid == str(self.session.id):
                # What ended here while the service was elsewhere; nothing is drawn.
                self._match_history(sid, frame.get("isActive"), messages)
                self._mark_running(frame)
                self._settle_stop(sid)
                self._show_presence()
            self._keep_shown()
            return
        if str(previous.id) in self._husks:
            left = ""                    # nobody wrote in it: it is removed, it does not stay
        else:
            left = CLEARED_KEPT_NOTE + (
                CLEARED_RUNNING_NOTE if self._turn_running_in(str(previous.id)) else "")
        if request["mode"] == "new":
            self._husks.add(sid)
            self._made.add(sid)
        if booting:
            # The app's mount replays it under the banner; opened again, `_take_up` reads it.
            self._shown_id, self._opened = sid, frame
            return
        self._forget_turn()
        self._drawn.clear()
        self._asked_later.clear()
        if previous.id != sid:
            self._no_figures()                  # those on screen are the other chat's
            self._take_wait("restore")          # asked for the chat left: nothing to say here
        if previous.id and previous.id != sid:
            # Only the chat on screen streams here: a turn seen in the one left is no longer
            # seen, and a stop or a note waiting for its bubble is no longer waited for.
            self._forget_view(str(previous.id))
            self._remove_if_untouched(previous.id)
            self._drop_deleted()
        self._match_history(sid, frame.get("isActive"), messages)
        self._mark_running(frame)
        _optional(self.events, "session_switched", sid, len(messages))
        self._draw_transcript(frame, messages, True)
        _optional(self.events, "chrome_changed")
        self._shown_id = sid
        # The bar shows the chat now on screen, not what the one left was doing (a stop, a
        # reply): the service sends no presence for a chat that is opened. The same chat
        # opened again while it is being stopped is still being stopped.
        self._presence("thinking" if self.turn_running else "idle")
        if request["expired"]:
            # The service did open it, after the note that it had not: it is the chat the
            # service now sends, so it is the one shown, said out loud.
            self.events.system_note(f"{_chat_label(name, sid)} opened after all")
        if request["cleared"]:
            self.events.system_note(CLEARED_NOTE + left)

    def _keep_shown(self) -> None:
        """The service sent another chat than the one on screen and no switch is on its way
        that decides it: ask for the chat on screen again. Nothing is said, and as an
        `expired` request it holds up neither a message nor a switch. One at a time; one that
        is refused or not answered is not repeated by itself."""
        with self._state_lock:
            sid = str(self.session.id)
            if (not sid or not self._away or self._closed or self._stopping.is_set()
                    or any(r["timer"] or not r["expired"] for r in self._switches)):
                return
            request = self._new_switch("load", sid, back=True)
        if not self._send("load_session", id=sid):
            self._end_switch(request)

    def _ask_failed(self, request: Dict[str, Any]) -> None:
        """`_keep_shown`'s request was refused or its wait ran out: it is not repeated by itself.
        Another chat that opened since is asked for in its place."""
        with self._state_lock:
            if request["wanted"] == str(self.session.id):
                self._away = False
        self._keep_shown()

    def _drop_deleted(self) -> None:
        """This terminal's messages in a chat that was deleted, here or in the browser, have
        ended for it: the service sends the end of a turn to the owner of a stored chat, so
        none comes any more. A deletion is told by the chat list alone. Not for the chat on
        screen, whose frames still arrive."""
        shown = {str(r.get("id")) for r in self._rows}
        self._listed |= shown
        with self._lock:
            deleted = [sid for sid in {*self._unfinished, *self._left}
                       if sid in self._listed - shown and sid != str(self.session.id)]
            gone = [(sid, list(self._unfinished.get(sid, ()))) for sid in deleted]
            for sid in deleted:
                self._left.pop(sid, None)
            self._chat_deleted = self._chat_deleted or bool(deleted)
        for sid, clients in gone:
            for client in clients:
                self._end_message(sid, client)

    def _forget_view(self, sid: str) -> None:
        with self._lock:
            self._running_seen.pop(sid, None)
            self._stops.pop(sid, None)
            self._drop_told.pop(sid, None)
            self._drop_due.discard(sid)

    def _match_history(self, sid: str, active, messages) -> None:
        """A chat was opened: end this terminal's messages in it whose end was sent while
        another chat was on screen (module docstring, ITS OWN MESSAGES). The service answers in
        order, so a message it had not answered yet was sent after this load: it stays, unless
        the service answers none."""
        if not isinstance(active, bool):
            return
        if not active:
            self._forget_view(sid)
            with self._lock:
                self._settle_left(sid)
        here = {_turn_of(m) for m in messages}
        with self._lock:
            gone = [(client, turn) for client, turn in self._unfinished.get(sid, {}).items()
                    if (turn is None and not active and not self._answers)
                    or (turn is not None and (not active or turn not in here))]
            for client, turn in gone:
                if turn is None:
                    _remember(self._guessed, client, sid)
        for client, _turn in gone:
            self._end_message(sid, client)
        if self._asked_later - here:
            self._waiting_dropped(sid)
        self._asked_later &= here

    @staticmethod
    def _open_questions(frame) -> List[Dict[str, Any]]:
        """The questions of a loaded chat that run or wait, oldest first: its last messages, each
        with its turn (module docstring, A REPLY THAT ALREADY RUNS)."""
        if frame.get("isActive") is not True or not isinstance(frame.get("live"), bool):
            return []
        found: List[Dict[str, Any]] = []
        for message in reversed(frame.get("messages") or []):
            if (not isinstance(message, dict) or message.get("role") != "user"
                    or _turn_of(message) is None):
                break
            found.insert(0, message)
        return found

    def _mark_running(self, frame) -> None:
        """The chat on screen was loaded while a turn of it runs, which may have shown nothing yet
        (module docstring, A REPLY THAT ALREADY RUNS): it counts as running until its end."""
        asked = [_turn_of(m) for m in self._open_questions(frame)]
        with self._lock:
            left = [turn for turn in asked if turn not in self._over]
            if left or (not asked and frame.get("isActive") is True and frame.get("live") is True):
                self._running_seen.setdefault(str(self.session.id), left[0] if left else None)

    def _draw_transcript(self, frame, messages, fresh: bool) -> None:
        """Draw these messages of a loaded chat; its open questions wait for the replay."""
        waits = [m for m in self._open_questions(frame) if m in messages]
        with self._lock:
            self._held = waits
        self._draw_messages(messages[:len(messages) - len(waits)], fresh)

    def _draw_messages(self, messages, fresh: bool = False) -> None:
        from vaf.cli.tui_app.agent_bridge import AgentBridge
        _optional(self.events, "transcript_replay",
                  AgentBridge._transcript_entries(SimpleNamespace(messages=messages)), fresh)

    def _draw_held(self, turn: Optional[str] = None) -> None:
        """Draw the question of this turn if it waits for the replay; without a turn all that do,
        and say how many of them are not being answered yet."""
        with self._lock:
            now = [m for m in self._held if turn is None or _turn_of(m) == turn]
            self._held = [m for m in self._held if m not in now]
            runs = self._running_seen.get(str(self.session.id), _NOTHING)
        if not now:
            return
        self._draw_messages(now)
        if turn is None:
            runs = _turn_of(now[0]) if runs is _NOTHING else runs
            later = [_turn_of(m) for m in now if _turn_of(m) != runs]
            self._asked_later.update(later)
            waiting = len(later)
            if waiting:
                self.events.system_note(ASKED_LATER_NOTE if waiting == 1
                                        else ASKED_LATER_MANY_NOTE.format(n=waiting))

    def _answered_switch(self, sid: str, has_messages: bool):
        """The outstanding switch `sid`'s answer belongs to, taken off the list with every
        switch sent before it (answers come in order, so those were answered nothing: an older
        service sends none for a chat it cannot load). Returns (request, newer switches
        left) or (None, False). A load is matched by its chat id. A new chat's answer is an
        empty chat that was in none of the lists known when it was asked for and is no chat
        a load waits for: so an empty chat loaded late is never taken for the new one. Of two
        loads of one chat the first is taken: the last one would take the requests between
        them off the list, whose answers may still come (a new chat's would stay unused in
        the list). The terminal's own request is no newer switch: the person chose nothing by
        it."""
        loads = {r["wanted"] for r in self._switches if r["mode"] == "load"}
        for index, request in enumerate(self._switches):
            if request["mode"] == "load" and sid == request["wanted"]:
                break
            if (request["mode"] == "new" and not has_messages
                    and sid not in request["known"] and sid not in loads):
                break
        else:
            return None, False
        for gone in self._switches[:index + 1]:
            self._end_switch(gone)
        return request, any(not r["back"] for r in self._switches)

    def _drop_overtaken(self, client: str) -> None:
        """The service answered this message: every switch asked for before it was answered
        nothing, since the answers come in order."""
        with self._state_lock:
            for request in [r for r in self._switches if client and r["passed"] == client]:
                self._end_switch(request)

    def _on_deleted(self, frame: Dict[str, Any]) -> None:
        sid = str(frame.get("id") or "")
        self._take_ask("delete", sid)
        if sid in self._unopened:
            self._unopened.discard(sid)     # the person was told that it did not open
            return
        if sid in self._husks:
            self._husks.discard(sid)
            self._husk_gone.set()
            if frame.get("deleted") and not self._stopping.is_set():
                self.events.system_note("the empty session you left was discarded")
            return
        if frame.get("deleted"):
            self.events.system_note(deleted_note(sid, frame.get("recoverable_until")))
        elif frame.get("error"):
            self.events.event_note("Session", str(frame["error"]), "error")
        else:
            self.events.event_note("Session", f"{sid[:12]} not found", "warning")
        self._list_wanted = True

    def _on_error(self, frame: Dict[str, Any]) -> None:
        code = frame.get("code")
        command = frame.get("command")
        command = command if isinstance(command, str) and command else None
        # A service that does not know the type names no command in its answer.
        if self._restores and (command == "restore_context"
                               or (command is None and code == "unknown_type")):
            if self._restore_answered():
                self.events.system_note(TOO_OLD_NOTE if code == "unknown_type"
                                        else RESTORE_REFUSED_NOTE)
            return
        if code == "access_denied" or command == "load_session":
            self._on_denied(command, frame)
            return
        if command == "stop_generation":
            # Any other error answering a stop ends it too (the oldest outstanding one, as a
            # refusal would): no acknowledgement follows.
            with self._state_lock:
                entry = next((a for a in self._asks if a["kind"] == "stop"), None)
                if entry is not None:
                    self._asks.remove(entry)
            self._stop_ended(entry["target"] if entry is not None else str(self.session.id))
        elif command == "chat":
            # The service could not take a message: the oldest one it had not answered.
            with self._state_lock:
                entry = next((a for a in self._asks if a["kind"] == "chat"), None)
            if entry is not None:
                self._message_refused(entry)
        self.events.system_note(str(frame.get("message") or "the VAF service answered an "
                                                             "error"))

    # ── requests the service may refuse ─────────────────────────────────────────────
    def _ask(self, kind: str, target: str, client: str = "") -> Dict[str, Any]:
        entry = {"kind": kind, "target": str(target), "client_id": client}
        with self._state_lock:
            self._asks.append(entry)
        return entry

    def _take_ask(self, kind: str, target: str) -> Optional[Dict[str, Any]]:
        """The oldest request of this kind and target was answered (or ended): it can no
        longer be the one refused. Returns it, or None."""
        with self._state_lock:
            entry = next((a for a in self._asks
                          if a["kind"] == kind and a["target"] == str(target)), None)
            if entry is not None:
                self._asks.remove(entry)
            return entry

    def _drop_ask(self, entry: Optional[Dict[str, Any]]) -> None:
        # By identity: two requests of one kind for one chat are equal as dicts.
        with self._state_lock:
            self._asks[:] = [a for a in self._asks if a is not entry]

    def _on_denied(self, command: Optional[str], frame: Dict[str, Any]) -> None:
        """An `access_denied`, or any `error` that answers a load, given to the request it
        refuses.

        `command` (the client type the refusal answers) names the kind: the refusal goes to
        the oldest outstanding request of that kind, since the service handles one
        connection's frames in order. A type this bridge never sends takes no request. A
        refused `gate_response` names itself; the gate keeps no request here.

        Without `command` (a service started before that field, at the same protocol
        version) the refusal goes to the oldest outstanding load, rename, delete or stop,
        and to a message only when none of those waits: a message goes to the chat on
        screen, which this account opened already, so a refused message is the rarest of
        them. Named boundary of that fallback only: a message refused while one of those
        also waits is taken for that request's refusal."""
        with self._state_lock:
            if command is None:
                entry = (next((a for a in self._asks if a["kind"] != "chat"), None)
                         or next((a for a in self._asks if a["kind"] == "chat"), None))
                wanted = ""
            else:
                wanted = _DENIED_KIND.get(command, "")
                entry = (next((a for a in self._asks if a["kind"] == wanted), None)
                         if wanted else None)
            if entry is not None:
                self._asks.remove(entry)
            request = None
            if entry is not None and entry["kind"] == "load":
                request = next((r for r in self._switches if r["ask"] is entry), None)
                if request is not None and any(r["mode"] == "load" for r in
                                               self._switches[:self._switches.index(request)]):
                    # Maybe the late refusal of a load given up before it: this one may still
                    # be answered, so it stays listed as given up too.
                    request["expired"] = True
                    self._cancel_timer(request)
                elif request is not None:
                    self._end_switch(request)
        if request is not None and request["back"]:
            self._ask_failed(request)           # nobody waits for it: nothing is said
            return
        kind = entry["kind"] if entry is not None else ""
        target = entry["target"] if entry is not None else ""
        if entry is None and wanted in ("stop", "gate"):
            kind = wanted                  # the refusal names itself, request or not
        if kind == "load":
            chat = self._named(target)
            if frame.get("code") == "access_denied":
                said = f"cannot open {chat}: this account may not open it"
            elif frame.get("code") == "not_found":
                said = f"{chat} does not exist any more"
            else:
                said = f"cannot open {chat}: {_sentence_of(frame).rstrip('.')}"
            self.events.event_note("Session", f"{said}; the current chat stays", "error")
            self._keep_shown()
        elif kind == "rename":
            if self._renaming is not None and self._renaming[0] == target:
                self._renaming = None
            self.events.event_note("Session", f"cannot rename {target[:12]}: this account "
                                              "may not change it", "warning")
        elif kind == "delete":
            self._husks.discard(target)
            self._husk_gone.set()
            self.events.event_note("Session", f"cannot delete {target[:12]}: this account "
                                              "may not delete it", "warning")
        elif kind == "chat":
            self._message_refused(entry)
            self.events.event_note("Session", "the VAF service refused that message for "
                                              "this account", "error")
        elif kind == "stop":
            self._stop_ended(target or str(self.session.id))
            self.events.event_note("Session", "the VAF service refused to stop this chat for "
                                              "this account", "warning")
        elif kind == "gate":
            self.events.event_note("Session", "the VAF service refused that answer for this "
                                              "account", "error")
        else:
            self.events.event_note("Session", "the VAF service refused that for this "
                                              "account", "error")

    # ── this terminal's messages and the turns they became ──────────────────────────
    def _end_message(self, sid: str, client: str, *, dropped: bool = False) -> bool:
        """One message of this terminal has ended (or never will run, `dropped`); False when
        it had ended before. A message a stop from here waited for tells that stop; another
        that was dropped is due a note, one per burst: every message still waiting then fell
        with it, so a later drop of one of those says nothing more."""
        with self._lock:
            mine = self._unfinished.get(sid) or {}
            if client not in mine:
                return False
            del mine[client]
            if not mine:
                self._unfinished.pop(sid, None)
            stop = self._stops.get(sid)
            if stop is not None and client in stop.waits:
                stop.waits.discard(client)
                stop.dropped = stop.dropped or dropped
            elif dropped and client not in self._drop_told.get(sid, ()):
                self._drop_is_due(sid, {client, *mine})
        with self._state_lock:
            self._asks[:] = [a for a in self._asks
                             if not (a["kind"] == "chat" and a["client_id"] == client)]
        return True

    def _drop_is_due(self, sid: str, told: set) -> None:
        """A note is due that a stop from elsewhere dropped messages of this chat, `told` of this
        terminal's. The ones the screen calls waiting are in it, when it is their chat: a drop in
        another one can be told late and says nothing of them. Under `_lock`."""
        self._drop_told[sid] = told
        self._drop_due.add(sid)
        if sid == str(self.session.id):
            self._asked_later.clear()

    def _waiting_dropped(self, sid: str) -> None:
        """A message of another client that the screen calls waiting never runs: said with the stop
        from here if there is one, else like this terminal's own, once per burst."""
        with self._lock:
            stop = self._stops.get(sid)
            if stop is not None:
                stop.others = True
                return
            self._drop_is_due(sid, set(self._unfinished.get(sid) or {}))

    def _message_refused(self, entry: Dict[str, Any]) -> None:
        """The service did not take this message (its request in `_asks`): it never runs, so no
        frame ends it. It ends here."""
        self._drop_overtaken(entry["client_id"])
        self._end_message(entry["target"], entry["client_id"])
        if entry["target"] == str(self.session.id):
            self._settle_stop(entry["target"])
            self._show_presence()

    def _settle_left(self, sid: str, turn: Any = _NOTHING) -> None:
        """`turn` of this chat has ended, or without one nothing runs in it: once none is left
        that can still write, the question before `undo` warns no more. Under `_lock`."""
        left = self._left.get(sid)
        if left is None:
            return
        left.clear() if turn is _NOTHING else left.discard(turn)
        if not left:
            del self._left[sid]
            if not self._left:
                self._cut_off = False

    def _end_turn(self, sid: str, turn: Optional[str], *, dropped: bool = False,
                  left: bool = False) -> bool:
        """A frame ended `turn` of this chat (`left`: it is out of the queue): whether that
        ended a message of this terminal. A second end of the turn changes nothing."""
        with self._lock:
            client = None
            if turn is None:
                self._unnamed_ends[sid] = self._unnamed_ends.get(sid, 0) + 1
            else:
                _remember(self._over, turn, (dropped, left))
                self._settle_left(sid, turn)
                client = next((c for c, t in (self._unfinished.get(sid) or {}).items()
                               if t == turn), None)
        if client is not None:
            return self._end_message(sid, client, dropped=dropped)
        return False if left else self._guess_ended(sid)

    def _guess_ended(self, sid: str) -> bool:
        """A turn this terminal does not know ended, and the service has answered no message
        yet: on one that never does, it was the oldest unanswered message's (module docstring,
        ITS OWN MESSAGES). Not for the end of a round whose stop was acknowledged: that
        acknowledgement ended the messages it was pressed for."""
        with self._lock:
            stop = self._stops.get(sid)
            if self._answers or (stop is not None and stop.acked):
                return False
            client = next((c for c, t in (self._unfinished.get(sid) or {}).items()
                           if t is None), None)
            if client is None:
                return False
            _remember(self._guessed, client, sid)
        return self._end_message(sid, client)

    def _on_chat_queued(self, frame) -> None:
        """The service's answer to a message: the turn it became. The first one shows that this
        service answers, so every message taken for ended before (`_guess_ended`) is counted
        again until its own answer; one whose turn has ended already ends."""
        turn, client = _turn_of(frame), str(frame.get("client_id") or "")
        sid = str(frame.get("sessionId") or "")
        self._drop_overtaken(client)
        with self._lock:
            self._answers = True
            recounted, self._guessed = self._guessed, OrderedDict()
            for early, chat in recounted.items():
                self._unfinished.setdefault(chat, {}).setdefault(early, None)
            if turn is None or client not in (self._unfinished.get(sid) or {}):
                return
            self._unfinished[sid][client] = turn
            for message in self.session.messages:
                if message.get("client_id") == client:
                    message["turnId"] = turn        # by which `_take_up` knows it
            over = self._over.get(turn)
        with self._state_lock:
            self._asks[:] = [a for a in self._asks
                             if not (a["kind"] == "chat" and a["client_id"] == client)]
        if over is not None:
            self._end_message(sid, client, dropped=over[0])
        if sid == str(self.session.id) and (over is not None or recounted):
            self._settle_stop(sid)
            self._show_presence()

    def _on_turn_left(self, frame) -> None:
        """`turn_left_queue` in the chat on screen: a turn is out of the queue. One that ran
        ended with its `message_complete` before, and then nothing is left to do; one that left
        without is closed here."""
        sid, turn = str(self.session.id), _turn_of(frame)
        dropped = frame.get("dropped") is True
        # Not the one whose words are on the screen: it says itself when it ends.
        before = set() if dropped else (self._asked_before(turn) & self._waits_for(sid)
                                        - {self._bubble_turn})
        if before:
            self._end_left(sid, before)
        ended = self._end_turn(sid, turn, dropped=dropped, left=True)
        shown = self._end_shown(turn)
        waited = turn in self._asked_later
        self._asked_later.discard(turn)
        if waited and dropped and not ended:
            self._waiting_dropped(sid)
        with self._lock:
            seen = self._running_seen.get(sid)
            # Also a bubble still open with no turn seen running: a turn state (`idle`) ended
            # it and its `message_complete` never came. Not VAF's own words, which name no turn.
            closes = not dropped and (
                self._feed.any_bubble if sid not in self._running_seen
                else (seen is None and not shown and not (turn is not None and self._feed.fed(None)
                                                          and self._bubble_turn is None))
                or turn is None or seen == turn)
            # The question a load showed as the next one (`_mark_running`), dropped while it waited.
            closes = closes or (dropped and turn is not None and seen == turn)
            if closes:
                self._running_seen.pop(sid, None)
        if closes:
            self._close_turn("", seen)
        if closes or ended or waited:
            self._settle_stop(sid)
            self._show_presence()

    def _cut_carried(self, sid: str) -> None:
        """The turn a reconnect left open is over, and the chat has no answer of it."""
        over, part_done = self._carried, PART_DONE_NOTE if self._tools_ran else ""
        with self._lock:
            lost = over in (self._unfinished.get(sid) or {}).values() and not any(
                m.get("role") == "user" and _turn_of(m) == over for m in self.session.messages)
        shown = self._feed.any_bubble or bool(self._steps)
        self._close_turn("", over)
        self._end_turn(sid, over, left=True)
        if lost or shown:                       # else the chat has all there is of it
            self.events.system_note((CUT_OFF_NOTE if lost else REPLY_CUT_OFF_NOTE) + part_done)

    def _end_left(self, sid: str, over: set) -> None:
        """These turns, open when the terminal connected again, are out of the queue, and no frame
        says so."""
        with self._lock:
            if self._running_seen.get(sid) in over:
                del self._running_seen[sid]
        if self._carried in over:
            self._cut_carried(sid)
        with self._lock:
            mine = [turn for turn in (self._unfinished.get(sid) or {}).values() if turn in over]
        lost = set(mine) - {_turn_of(m) for m in self.session.messages if m.get("role") == "user"}
        for turn in mine:
            self._end_turn(sid, turn, left=True)
        self._asked_later -= over
        if lost:
            self.events.system_note(CUT_OFF_NOTE if len(lost) == 1
                                    else CUT_OFF_MANY_NOTE.format(n=len(lost)))
        self._settle_stop(sid)
        self._show_presence()

    def _waits_for(self, sid: str) -> set:
        """The turns this chat counts as open: those of this terminal's messages, and the one seen."""
        with self._lock:
            return {*(self._unfinished.get(sid) or {}).values(), self._running_seen.get(sid)}

    def _asked_before(self, turn: Optional[str]) -> set:
        """The questions the chat had last when it was opened again, up to the one of `turn`, or
        all when `turn` was sent from here since: a chat does one turn at a time, so once `turn` runs
        they are over. One that got no answer is stored like one that waits."""
        asked = [_turn_of(m) for m in self._open_questions(self._opened)]
        if turn in asked:
            return set(asked[:asked.index(turn)])
        return set(asked if asked and turn is not None and any(
            "client_id" in m and _turn_of(m) == turn for m in self.session.messages) else ())

    def _seen_running(self, frame, running: bool = True) -> None:
        """A frame of the chat on screen that shows a turn running there (or ended)."""
        sid, turn = str(frame.get("sessionId") or ""), _turn_of(frame)
        if self._carried is not None and turn not in (None, self._carried):
            # Another turn of the chat runs or ended, so the one a reconnect left open is over, and
            # the stored chat did not have it: nothing of the new one may go into its bubble.
            self._cut_carried(sid)
        before = self._asked_before(turn) & self._waits_for(sid)
        if before:
            self._end_left(sid, before)
        self._bubble_turn = turn or self._bubble_turn
        with self._lock:
            if not running:
                self._running_seen.pop(sid, None)
                return
            if turn is not None and self._over.get(turn, (False, False))[1]:
                return                      # a late frame of a turn that has left the queue
            seen = self._running_seen[sid] = turn or self._running_seen.get(sid)
            stop = self._stops.get(sid)
            if stop is not None and seen is not None:
                # A turn that is no message's this stop waits for was stopped with them.
                mine = self._unfinished.get(sid) or {}
                stop.with_another = stop.with_another or seen not in {
                    mine.get(client) for client in stop.waits}

    def _presence(self, state: str, detail: str = "") -> None:
        """A presence of the turn on screen; while it is being stopped, the bar keeps saying
        so (`stopping`) whatever its winding-down frames would show. Nothing while the terminal
        is not connected, which the bar says then."""
        if self._closed:
            return
        self._end_ring()
        with self._lock:
            stopping = str(self.session.id) in self._stops
        self.events.presence("stopping" if stopping else state, "" if stopping else detail)

    def _show_presence(self) -> None:
        """The bar for the chat on screen as it stands now. The ring of a turn that worked is seen
        to its end."""
        if self.turn_running:
            self._presence("thinking")
        elif self._ring is None:
            self._presence("idle")

    def _show_success(self) -> None:
        """The avatar's ring after a turn that used tools, then the resting state, as in process."""
        self._presence("success")
        ring = threading.Timer(SUCCESS_RING_S, self._ring_over)
        ring.daemon = True
        ring.name = "vaf-attach-ring"
        self._ring = ring
        ring.start()

    def _ring_over(self) -> None:
        self._ring = None
        self._show_presence()
        if self.turn_running:
            self._show_presence()           # it began while the resting state was being shown

    def _end_ring(self) -> None:
        ring, self._ring = self._ring, None
        if ring is not None:
            ring.cancel()

    def _on_status(self, frame) -> None:
        status = frame.get("status")
        if status == "thinking":
            self._seen_running(frame)
            self._presence("thinking")
        elif status == "idle":
            self._seen_running(frame, False)
            self._settle_stop(str(self.session.id))
            if not self.busy:
                self._show_presence()

    def _on_message_update(self, frame) -> None:
        if frame.get("role", "assistant") != "assistant":
            return
        self._seen_running(frame)
        key, text = _round_of(frame), frame.get("content")
        if key in self._begun_anew and isinstance(text, str) and not self._feed.fed(key).startswith(text):
            self._begun_anew.discard(key)
            if not text.startswith(self._feed.fed(key)):
                self._feed.clear(key)
        if self._feed.update(key, text) and not self._replaying:
            self._cut.discard(key)

    def _on_message_append(self, frame) -> None:
        text = str(frame.get("content") or "")
        if not text.strip():
            return
        if frame.get("role") == "user":
            _optional(self.events, "wake_message", text, str(frame.get("kind") or "timer"))
            return
        # A standalone message (an automation's result, a thinking question): a bubble of its
        # own, never merged into a reply being streamed.
        self.events.agent_message_start()
        splitter = ThinkSplit()
        for channel, piece in splitter.feed(text) + splitter.flush():
            (self.events.agent_think if channel == "think" else self.events.agent_chunk)(piece)
        self.events.agent_message_done()
        self._feed.seal()

    def _on_turn_end(self, frame) -> None:
        sid, turn, content = str(self.session.id), _turn_of(frame), str(frame.get("content") or "")
        with self._lock:
            seen = self._running_seen.get(sid, _NOTHING)
            stopped = sid in self._stops
        shown = not self._replaying and self._end_shown(turn)
        if shown and seen not in (_NOTHING, turn):
            # An end once more, and something else runs already: that one's bubble, steps and state
            # stay as they are.
            self._end_turn(sid, turn)
            self._settle_stop(sid)
            self._show_presence()
            return
        self._seen_running(frame, False)
        # A turn that failed ends without a text.
        worked = bool(self._tools_ran and content.strip()) and not (stopped or self._tool_stopped
                                                                    or self._replaying)
        # The end the replay or the transcript had, once more. Not when the turn went on since (the
        # runner's correction pass ends it a second time).
        again = (shown and self._drawn.get(turn, True) and not self._feed.any_bubble
                 and not self._tools_ran)
        if turn is not None:
            tools, texts = self._ended[1:] if self._ended[0] == turn else (set(), {})
            self._ended = (turn, tools | {step[1] for step in self._steps},
                           {**texts, **self._feed._fed})
        if not again:
            self._close_turn(content)
        _remember(self._drawn, _end_of(frame), self._replaying)
        self._end_turn(sid, turn)
        self._settle_stop(sid)
        # A message that has not ended (one sent after a stop) waits for its own turn.
        if worked and not self.turn_running:
            self._show_success()
        else:
            self._show_presence()

    def _end_shown(self, turn: Optional[str]) -> bool:
        """Whether the end of this turn is on the screen: drawn, or its answer in the transcript."""
        return turn is not None and (turn in self._drawn or any(
            m.get("role") == "assistant" and _turn_of(m) == turn for m in self.session.messages)
            or turn in _refusals(self.session.messages))

    def _unheard(self, sid: str, events: List[dict]) -> List[dict]:
        """`events` of a replay without VAF's own words whose end is on the screen: they name no
        turn, so the text of the end tells them (`_end_of`). A chat that counted as running for
        them does no more."""
        own, heard = [], set()
        for number, event in enumerate(events):
            if _turn_of(event) is None:
                own.append(number)
                if event["type"] == "message_complete":
                    end = _end_of(event)        # an end without a text tells nothing
                    heard.update(own if end[1] and end in self._drawn else ())
                    own = []
        with self._lock:
            if heard and self._running_seen.get(sid, _NOTHING) is None:
                del self._running_seen[sid]
        return [event for number, event in enumerate(events) if number not in heard]

    def _on_replay(self, frame) -> None:
        """`live_replay`: what the running turn did before this chat was opened (module docstring,
        A REPLY THAT ALREADY RUNS). One event that cannot be read costs only itself."""
        events, sid = frame.get("events"), str(self.session.id)
        over, self._undecided = self._undecided - {
            _turn_of(event) for event in (events if isinstance(events, list) else ())
            if isinstance(event, dict)}, set()
        if over:
            # They left the queue before the chat was sent (`_take_up`): nothing more comes of them.
            if None in over:
                with self._lock:
                    if self._running_seen.get(sid, _NOTHING) is None:
                        del self._running_seen[sid]
                self._close_turn("")
                self.events.system_note(REPLY_CUT_OFF_NOTE)
            self._end_left(sid, over - {None})
            self._mark_running(self._opened)
            self._show_presence()
        stored = {_turn_of(m) for m in self.session.messages if m.get("role") == "assistant"}
        events = [event for event in (events if isinstance(events, list) else ())
                  if isinstance(event, dict) and event.get("type") in _REPLAYED
                  and str(event.get("sessionId") or sid) == sid
                  and (_turn_of(event) is None or _turn_of(event) not in stored)]
        events = self._unheard(sid, events)
        # A round the record lacks was taken back, and its retry has written nothing yet.
        self._begun_anew |= set(self._feed._fed) - {_round_of(event) for event in events
                                                    if event["type"] == "agent_message_update"}
        news = {_turn_of(event) for event in events if self._after_the_end(event)}
        last = {_turn_of(event): event for event in events}     # an end before them is the first one
        events = [event for event in events
                  if _turn_of(event) not in self._drawn or self._after_the_end(event)
                  or (event["type"] == "message_complete" and _turn_of(event) in news
                      and last[_turn_of(event)] is event)]
        older = _older_steps(events)
        said = False
        self._replaying = True
        try:
            for event in events:
                turn = _turn_of(event)
                try:
                    self._close_open_turn(sid, turn)
                    if turn is not None:
                        self._draw_held(turn)
                    if _step_of(event) in older:
                        if not said:
                            said = True
                            self.events.system_note(OLDER_STEPS_NOTE if len(older) == 1
                                                    else OLDER_STEPS_MANY_NOTE.format(n=len(older)))
                        self._skip_step(event)
                    else:
                        self._draw_event(event)
                except Exception:
                    logger.debug("a replayed event not shown", exc_info=True)
        finally:
            self._replaying = False
        with self._lock:
            if self._held and _turn_of(self._held[0]) not in self._over:
                # What ran before it has ended in the replay.
                self._running_seen.setdefault(sid, _turn_of(self._held[0]))
        self._draw_held()
        if self.turn_running:
            self._show_presence()

    def _after_the_end(self, event) -> bool:
        """Whether this event of a replay is a step that the turn that ended last did after its end:
        a tool or a round that was not on the screen then. The correction's text has no round."""
        turn, tools, texts = self._ended
        step = _step_of(event)
        if turn is None or _turn_of(event) != turn or step is None:
            return False
        if step[0] == "tool":
            return isinstance(event.get("toolId"), str) and event["toolId"] not in tools
        text = event.get("content")
        return step[2] not in texts or (step[2] is None and isinstance(text, str)
                                        and not texts[None].startswith(text))

    def _draw_event(self, event) -> None:
        """One event of a replay, through the handler of its live frame. A text the record had cut
        is drawn without the mark, so that the live rest goes on from it."""
        content, key = event.get("content"), _round_of(event)
        cut = isinstance(content, str) and content.endswith(CUT_MARK)
        if cut:
            content = content[:-len(CUT_MARK)]
            event = dict(event, content=content)
        if event["type"] == "agent_message_update" and isinstance(content, str):
            shown = self._feed.fed(key)
            if not content.startswith(shown) and not shown.startswith(content):
                self._feed.clear(key)       # taken back while this terminal was away
            elif not cut and len(content) < len(shown):
                self._begun_anew.add(key)   # the next text that differs shows whether it was
            if cut and len(shown) <= len(content):
                self._cut.add(key)
        elif event["type"] == "message_complete" and cut:
            # Not the whole answer: the live end that follows has it, or the turn leaves the queue
            # and `_close_turn` says that a part is missing.
            self._seen_running(event)
            if not self._feed.any_bubble:
                self._feed.update(_FINAL_KEY, content)
            if len(split_reasoning(content)[0]) >= len(self._feed.reply_shown):
                self._cut.add(_FINAL_KEY)       # else the rounds on the screen have more
            if _turn_of(event) is not None:
                return
            event = dict(event, content="")         # VAF's own words: no other frame ends them
        _HANDLERS[event["type"]](self, event)

    def _skip_step(self, event) -> None:
        """A step of the running turn that is not drawn: a later frame of it draws nothing either."""
        self._seen_running(event)
        if event["type"] == "tool_update":
            self._tools_ran = True
            self._new_step(event)
        else:
            self._feed.skip(_round_of(event), event.get("content"))

    def _close_open_turn(self, sid: str, turn: Optional[str]) -> None:
        """Another turn's events follow in a replay, and the one on screen has no end there: it is
        over, or the next one's rounds would run into its bubble. A turn a reconnect left open is
        `_seen_running`'s to end."""
        with self._lock:
            seen = self._running_seen.get(sid)
        if (None in (seen, turn) or seen == turn or self._carried is not None
                or not (self._feed.any_bubble or self._steps)):
            return                          # nothing of it is on the screen
        self._close_turn("", seen)
        self._end_turn(sid, seen, left=True)

    def _close_turn(self, content: str, turn: Optional[str] = None) -> None:
        """The turn on screen is over, with this final text: its bubble is closed. `turn`: one that
        ends here without a frame that says so; a replay can bring it once more."""
        if turn is not None and (self._feed.any_bubble or self._steps):
            _remember(self._drawn, turn, True)
        if not self._feed.any_bubble and content.strip():
            # Nothing of this turn was streamed (a delegation's acknowledgement, a reply the
            # stream did not carry): the final text is the turn's one bubble.
            self._feed.update(_FINAL_KEY, content)
        self._feed.finish()
        whole = False
        if content.strip():
            # The final text may go past what the stream showed: a stream of reasoning only,
            # or a round whose last frame did not extend what was shown. What goes past is
            # shown; a final text that differs from what was shown (not an extension of it)
            # is not fed again.
            final_reply = split_reasoning(content)[0]
            shown = self._feed.reply_shown
            whole = final_reply.startswith(shown)
            if len(final_reply) > len(shown) and final_reply.startswith(shown):
                self._feed.add_reply(final_reply[len(shown):])
        # A tool whose end never came: the turn was cut off, or its end was missed while the
        # terminal was not connected.
        for name, _started in self._tool_starts.values():
            self.events.tool_end(name, bool(content.strip()), "", "")
        self.events.agent_message_done()
        self.events.turn_finished(self._tools_ran)
        if self._cut and not whole:
            self.events.system_note(CUT_NOTE)
        if content.strip():
            self.session.messages.append({"role": "assistant", "content": content})
        self._forget_turn()

    def _forget_turn(self) -> None:
        """Nothing is kept of a turn on screen: it is over, or its chat is drawn anew or left."""
        self._feed.reset()
        self._tool_starts.clear()
        self._steps.clear()
        self._cut.clear()
        self._begun_anew.clear()
        self._tools_ran = self._tool_stopped = False
        self._streaming = False
        self._carried = self._bubble_turn = None

    def _on_stopped(self, frame) -> None:
        """`generation_stopped`: the service's acknowledgement of a stop, never the turn's end
        (module docstring, STOPPING A TURN). Nothing of the reply ends here and the feed keeps
        what it fed: the stopped round's later frames add only what is new, and its
        `message_complete` ends the turn once. A message the service had not answered by now
        ends here: the service handled it before the stop, so it is one that answers none, and
        that sends nothing for the ones it dropped either."""
        sid = str(self.session.id)
        ask = self._take_ask("stop", sid)
        with self._lock:
            stop = self._stops.get(sid)
            if stop is None or stop.ask is not ask:
                return                      # an earlier stop's, whose chat was opened again
            stop.acked = True
            stop.kept = frame.get("subagentsKept") is True
            mine = self._unfinished.get(sid) or {}
            unanswered = [c for c in stop.waits if mine.get(c) is None]
            stop.dropped = stop.dropped or len(unanswered) > 1
        for client in unanswered:
            self._end_message(sid, client)
        self._settle_stop(sid)
        self._show_presence()

    def _settle_stop(self, sid: str) -> None:
        """Say what a stop of the chat on screen left to say, once nothing of it is live: the
        stop from here that is over, and a message a stop from elsewhere dropped. Both in one note
        and only below a closed bubble."""
        with self._lock:
            live = sid in self._running_seen or self._feed.any_bubble
            stop = self._stops.get(sid)
            over = stop is not None and stop.acked and not stop.waits and not live
            if over:
                self._stops.pop(sid, None)
            due = sid in self._drop_due and not live
            if due:
                self._drop_due.discard(sid)
        if over:
            self.events.system_note(
                STOPPED_NOTE
                + (STOPPED_WAITING_NOTE if stop.others or due
                   else STOPPED_DROPPED_NOTE if stop.dropped and stop.with_another else "")
                + (STOPPED_KEPT_NOTE if stop.kept else ""))
        elif due:
            self.events.system_note(DROPPED_ELSEWHERE_NOTE)

    def _stop_ended(self, sid: str) -> None:
        """A stop the service refused or failed: nothing waits for it any more."""
        with self._lock:
            self._stops.pop(sid, None)
        if sid == str(self.session.id):
            self._show_presence()

    def _on_tool(self, frame) -> None:
        sub = frame.get("subType")
        self._seen_running(frame)
        if not self._new_step(frame):
            return
        name = str(frame.get("name") or "")
        if sub == "start":
            self._tools_ran = True
            args = frame.get("data")
            if isinstance(args, str):
                try:
                    import json
                    args = json.loads(args)
                except Exception:
                    args = None
            from vaf.cli.tui_app.agent_bridge import tool_args_preview
            self._tool_starts[str(frame.get("toolId") or name)] = (
                name, str(frame.get("timestamp") or ""))
            self.events.tool_start(name, tool_args_preview(args))
            self._presence("working", name)
            return
        if sub not in ("end", "error"):
            return
        _name, started = self._tool_starts.pop(str(frame.get("toolId") or name), ("", ""))
        self._tool_stopped = self._tool_stopped or frame.get("aborted") == "stopped"
        output = frame.get("data")
        if output is not None and not isinstance(output, str):
            import json
            output = json.dumps(output, ensure_ascii=False, default=str)
        self.events.tool_end(name, sub == "end" and not frame.get("aborted"),
                             _duration(started, str(frame.get("timestamp") or "")),
                             output or "")
        self._presence("thinking")

    def _new_step(self, frame) -> bool:
        """Whether this tool step is not on the screen yet: the same one can come live and in a
        `live_replay`. One without an id or a time cannot be told apart and counts as new."""
        step = tuple(frame.get(key) for key in ("turnId", "toolId", "subType", "timestamp"))
        if not all(isinstance(part, str) and part for part in step[1:]):
            return True
        step = (_turn_of(frame),) + step[1:]
        if step in self._steps:
            return False
        self._steps.add(step)
        return True

    def _on_gate(self, frame) -> None:
        from vaf.cli.tui_app.agent_bridge import show_gate_event
        self._seen_running(frame)
        show_gate_event(self.events, frame, str(frame.get("sessionId") or ""))

    def _on_gate_decision(self, frame) -> None:
        self.events.gate_decision(str(frame.get("decision") or ""),
                                  str(frame.get("gate_id") or ""))

    def _on_gate_expired(self, frame) -> None:
        self.events.system_note(GATE_GONE_NOTE)

    def _on_context(self, frame) -> None:
        stats = frame.get("stats")
        if not isinstance(stats, dict):
            return
        used, total = _count(stats.get("tokens")), _count(stats.get("max_tokens"))
        if total:
            self._figures = stats
            self.events.context(used, total)

    def _no_figures(self) -> None:
        self._figures = {}
        self.events.context(0, 0)

    def show_context(self) -> None:
        """`context`: the last figures the service sent for the chat on screen."""
        stats = self._figures
        if not stats:
            self.events.system_note(NO_FIGURES_NOTE)
            return
        tokens, total = _count(stats.get("tokens")), _count(stats.get("max_tokens"))
        status: Dict[str, Any] = {"tokens": tokens, "max_tokens": total,
                                  "usage_percent": tokens / total if total else 0.0}
        for name, key in (("messages", "message_count"), ("files_touched", "files_touched"),
                          ("errors", "errors")):
            if key in stats:
                status[name] = _count(stats[key])
        if isinstance(stats.get("intent_goal"), str):
            status["intent_goal"] = stats["intent_goal"]
        self.events.context_status(status)

    def restore_context(self) -> None:
        """`restore`: the service's agent reads the stored chat on screen again. It goes to the
        chat the person sees, or nowhere (as `stop_turn`)."""
        sid = str(self.session.id)
        if sid != self._shown_id:
            self.events.system_note(RESTORE_CHAT_CHANGED_NOTE)
            return
        self._wait_for("restore", RESTORE_TIMEOUT_S, RESTORE_UNANSWERED_NOTE, "restore_context",
                       self._restores, sessionId=sid)

    def _restore_answered(self, chat: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """An answer came: it belongs to the oldest `restore` without one (of `chat`, when the
        answer names it). That request when it is still waited for, else None."""
        with self._state_lock:
            at = next((i for i, r in enumerate(self._restores)
                       if chat is None or r["sessionId"] == chat), None)
            request = None if at is None else self._restores.pop(at)
        return request and self._take_wait("restore", request)

    def _on_restored(self, frame) -> None:
        chat = str(frame.get("sessionId"))
        if not self._restore_answered(chat) or chat != str(self.session.id):
            return
        if frame.get("status") == "queued":
            self.events.system_note(RESTORED_NOTE)
        elif frame.get("reason") == "busy":
            note = REPLY_NOTE if self.turn_running else REPLY_PLAIN_NOTE
            self.events.system_note(note.format(what="restore"))
        else:
            self.events.system_note(RESTORE_REFUSED_NOTE)

    def _on_log(self, frame) -> None:
        entry = frame.get("entry")
        if isinstance(entry, dict):
            self.events.event_note(str(entry.get("source", "")), str(entry.get("message", "")),
                                   str(entry.get("level", "info")))

    def _on_retraction(self, frame) -> None:
        key = frame.get("round")
        self._feed.clear(key if isinstance(key, int) and not isinstance(key, bool) else None)

    # ── what the app calls ──────────────────────────────────────────────────────────
    @property
    def busy(self) -> bool:
        """A message this terminal sent in the chat on screen has not ended yet."""
        with self._lock:
            return bool(self._unfinished.get(str(self.session.id)))

    @property
    def turn_running(self) -> bool:
        """A turn runs in the chat on screen: one this terminal sent, or one seen running."""
        return self._turn_running_in(str(self.session.id))

    def _turn_running_in(self, sid: str) -> bool:
        with self._lock:
            return bool(self._unfinished.get(sid)) or sid in self._running_seen

    def stop_turn(self, *, from_key: bool = False) -> None:
        """Stop the reply being written in the chat on screen (esc, `interrupt`). Sent only
        while a turn runs there (module docstring, STOPPING A TURN); with nothing running
        the key says nothing, since esc is pressed for many reasons, and the command says
        so. One stop per chat until it is over; the top bar says "stopping" meanwhile, and no
        note is drawn inside the live round."""
        if self._closed:
            if not from_key:
                self.events.system_note(self._not_connected)
            return
        # The stop goes to the chat the person sees, or nowhere: the reader can take the
        # bridge to another chat (a late switch's answer) before the screen shows it.
        sid = str(self.session.id)
        if sid != self._shown_id:
            if not from_key:
                self.events.system_note(STOP_CHAT_CHANGED_NOTE)
            return
        if not self._turn_running_in(sid):
            if not from_key:
                self.events.system_note(NOTHING_RUNNING_NOTE)
            return
        # Recorded before the frame goes out: the reader may hold the answer before `send`
        # returns. What the stop waits for is what this terminal had sent when it was pressed.
        ask = self._ask("stop", sid)
        with self._lock:
            already = sid in self._stops
            if not already:
                mine = self._unfinished.get(sid) or {}
                self._stops[sid] = _Stop(ask, mine, len(mine) > 1 or (
                    sid in self._running_seen
                    and self._running_seen[sid] not in mine.values()))
        if already:
            self._drop_ask(ask)
            if not from_key and not self._feed.any_bubble:
                self.events.system_note(ALREADY_STOPPING_NOTE)
            return
        self.events.presence("stopping", "")
        if not self._send("stop_generation", sessionId=sid):
            self._drop_ask(ask)
            with self._lock:
                self._stops.pop(sid, None)

    def send_refusal(self) -> str:
        """Why a typed message cannot go out now, or "": asked by the app before it shows the
        message, so a message that is not sent never looks sent."""
        if self._closed:
            return self._not_connected
        if self._active_switch() is not None:
            return SWITCHING_NOTE
        self._draw_held()                   # they were asked before the message that is shown next
        return ""

    def _send(self, kind: str, **fields) -> bool:
        """Whether the frame went out; said when it did not. That the connection is over is the
        reader's to find. The socket is read before the look at `_closed`: `_try_again` puts the
        next one there while `_closed` is set, so a frame never goes out on a connection whose
        chat is not open yet."""
        socket = self._socket
        if not self._closed:
            try:
                socket.send(kind, **fields)
                return True
            except Exception:
                logger.debug("a frame did not go out", exc_info=True)
        self.events.system_note(self._not_connected)
        return False

    def submit_turn(self, text: str) -> bool:
        """A typed message, as a `chat` frame for the open chat. A second one while a turn runs
        is queued by the service behind it, as in the browser. `@path` gives the agent the file's
        text as the in-process lane does (module docstring, THE FOLDER). Returns whether the frame went out: the app takes the message
        off the screen when it did not."""
        # The message goes to the chat the person sees, or nowhere: the reader can take the
        # bridge to another chat (a late switch's answer) before the screen shows it, and
        # while the file reads below run.
        session = self.session
        sid = str(session.id)
        if sid != self._shown_id:
            self.events.system_note(CHAT_CHANGED_NOTE)
            return False
        files = at_files.read_at_files(
            text, lambda msg: self.events.event_note("Error", msg, "error"))
        if at_files.inlined_size(text, files) > at_files.AT_FILES_LIMIT:
            self.events.system_note(FILES_TOO_LARGE_NOTE)
            return False
        fields: Dict[str, Any] = {"content": text}
        if "atFiles" not in self._chat_fields:
            fields["content"] = at_files.inline_at_files(text, files)
        elif files:
            fields["atFiles"] = [{"path": p, "content": c} for p, c in files.items()]
        if "workFolder" in self._chat_fields:
            fields["workFolder"] = self.work_folder     # "": the agent is told there is none
        client = str(uuid.uuid4())
        with self._state_lock:
            # One step with `_on_history`: from here on no answer to an earlier switch moves
            # the screen, since this message takes the service to the chat it is written in.
            changed, closed = self.session is not session, self._closed
            if not changed and not closed:
                for request in self._switches:
                    request["passed"] = request["passed"] or client
        if closed:                      # the request of `_open_again` is none a message overtakes
            self.events.system_note(self._not_connected)
            return False
        if changed:
            self.events.system_note(CHAT_CHANGED_NOTE)
            return False
        self.history.append((time.strftime("%H:%M"), text))
        self.events.turn_started(text)
        # Everything about the turn is recorded for the chat it is sent to, and before the
        # frame goes out: the reader may end the turn, or finish a switch, before `send`
        # returns.
        with self._lock:
            self._unfinished.setdefault(sid, {})[client] = None
        self._ask("chat", sid, client)
        message = {"role": "user", "content": text, "client_id": client}
        session.messages.append(message)
        was_husk = sid in self._husks
        self._husks.discard(sid)
        self._presence("thinking")
        if not self._send("chat", sessionId=sid, client_id=client, **fields):
            self._end_message(sid, client)
            with self._lock:
                self._open.mine.pop(client, None)
            if message in session.messages:
                session.messages.remove(message)
            if was_husk:
                self._husks.add(sid)
            self._show_presence()
            return False
        return True

    def answer_gate(self, word: str, question: tuple) -> None:
        """Answer `question`, the chat and id the gate screen carries: one that is no longer
        open is answered nothing, and the service says so (`gate_expired`)."""
        chat, gate_id = question
        self._send("gate_response", decision=self.DECISIONS.get(word, "cancel"),
                   gate_id=gate_id, sessionId=chat)

    # Each expectation is set BEFORE its frame goes out: the reader may hold the answer
    # before `send` returns.
    def load_session(self, session_id: str) -> None:
        request = self._begin_switch("load", str(session_id))
        if request is not None and not self._send("load_session", id=str(session_id)):
            self._end_switch(request)       # its frame never went out: no answer will come

    def new_session(self, *, cleared: bool = False) -> None:
        request = self._begin_switch("new", None, cleared=cleared)
        if request is not None and not self._send("new_session"):
            self._end_switch(request)

    def clear_conversation(self) -> None:
        """`clear`: an empty context is a new chat, and the one on screen stays with the
        service. Nothing changes until the new one is open."""
        self.new_session(cleared=True)

    def _active_switch(self) -> Optional[Dict[str, Any]]:
        with self._state_lock:
            return next((r for r in self._switches if not r["expired"]), None)

    def _new_switch(self, mode: str, wanted: Optional[str], *, timer: bool = True,
                    cleared: bool = False, back: bool = False) -> Dict[str, Any]:
        """A switch request, recorded before its frame goes out. `known`: every chat this
        terminal knows of now (the list, the chat on screen, the chats loads wait for), none
        of which can be the answer to a new chat. `ask`: a load's entry in `_asks`, by which a
        refusal finds it. `cleared`: `clear` asked for it, which is said once the chat is on
        screen. `back`: `_keep_shown` asked for it, so nobody waits for it."""
        with self._state_lock:
            known = {str(r.get("id")) for r in self._rows}
            known.add(str(self.session.id))
            known |= {str(r["wanted"]) for r in self._switches if r["mode"] == "load"}
            request = {"mode": mode, "wanted": wanted, "known": known, "expired": back,
                       "timer": None, "cleared": cleared, "passed": "", "back": back,
                       "ask": self._ask("load", wanted) if mode == "load" else None}
            self._switches.append(request)
        if timer:
            # A service from before the answer to every load says nothing for a chat it cannot
            # load: the wait ends with a note.
            waiter = threading.Timer(OPEN_TIMEOUT_S, self._switch_timed_out, args=(request,))
            waiter.daemon = True
            waiter.name = "vaf-attach-switch"
            request["timer"] = waiter
            waiter.start()
        return request

    def _begin_switch(self, mode: str, wanted: Optional[str], *,
                      cleared: bool = False) -> Optional[Dict[str, Any]]:
        """One switch at a time for the person: a second one while one is open is refused."""
        if self._closed:
            self.events.system_note(self._not_connected)
            return None
        if self._active_switch() is not None:
            self.events.event_note("Session", "still opening the chat picked before; try "
                                              "again in a moment", "warning")
            return None
        return self._new_switch(mode, wanted, cleared=cleared)

    @staticmethod
    def _cancel_timer(request: Dict[str, Any]) -> None:
        waiter, request["timer"] = request.get("timer"), None
        if waiter is not None:
            waiter.cancel()

    def _end_switch(self, request: Dict[str, Any]) -> None:
        """Nothing waits for this switch any more: off the list, with its timer and the entry
        a refusal would find. By identity: two requests for one chat can be equal as dicts."""
        with self._state_lock:
            self._switches[:] = [r for r in self._switches if r is not request]
            self._drop_ask(request["ask"])
        self._cancel_timer(request)

    def _switch_timed_out(self, request: Dict[str, Any]) -> None:
        """The wait for an answer ran out. The request stays on the list, marked expired, so
        its late answer is still recognised as its own; the person may switch again. This
        terminal's own request (`back`) is given up without a word and not sent again."""
        with self._state_lock:
            if not any(r is request for r in self._switches) or self._stopping.is_set():
                return
            request["expired"] = True
            request["timer"] = None
            # The service answers a load at once, also a refusal: a load whose wait ran out
            # was a chat that an older service could not load, which gets no answer there. Its
            # ask is settled, so a later refusal is not taken for it (named boundary: a service slower than
            # the wait that then refuses it gives that refusal to the next request, `_on_denied`).
            self._drop_ask(request["ask"])
        if request["back"]:
            self._ask_failed(request)
            return
        title = next((r["name"] for r in self._rows if r.get("id") == request["wanted"]), "")
        self.events.event_note("Session", _not_opened(request["wanted"], title), "error")
        self._keep_shown()

    def rename_session(self, session_id: str, new_name: str) -> None:
        """Rename a chat. Reported once the service's chat list shows the new name, never on
        the strength of the request alone: the service answers a rename with the list only."""
        name = " ".join(str(new_name).split())
        if not name:
            self.events.event_note("Session", "a name cannot be empty", "warning")
            return
        if self._renaming is not None:
            # One at a time: the confirmation is a chat list, which names no request.
            self.events.event_note("Session", "still renaming the chat before; try again in a "
                                              "moment", "warning")
            return
        self._renaming = [str(session_id), name, 0]
        self._list_wanted = True
        ask = self._ask("rename", str(session_id))
        if not self._send("rename_session", id=str(session_id), newName=name):
            self._renaming = None
            self._drop_ask(ask)

    def _check_rename(self) -> None:
        """A chat list after a rename: the row under its new name is the success; no row is
        the failure. Under its old name it may be a list sent before the rename landed, so
        two more lists are waited for."""
        renaming = self._renaming
        if renaming is None:
            return
        sid, name, seen = renaming
        row = next((r for r in self._rows if r.get("id") == sid), None)
        if row is not None and row.get("name") == name:
            self._renaming = None
            self._take_ask("rename", sid)
            if str(self.session.id) == sid:
                self.session.name = name
            self.events.system_note(f"session renamed to {name}")
            _optional(self.events, "chrome_changed")
            return
        if row is None or seen >= 2:
            self._renaming = None
            self._take_ask("rename", sid)
            self.events.event_note("Session", f"cannot rename {sid[:12]}: the VAF service "
                                              "did not take the new name", "warning")
            return
        renaming[2] = seen + 1

    def delete_session(self, session_id: str) -> None:
        """Delete a chat; the person confirmed it in the app's own dialog. The chat on screen
        is refused, as in the in-process lane."""
        if str(self.session.id) == str(session_id):
            self.events.event_note("Session", "cannot delete the session you are in - "
                                              "switch to another one first", "warning")
            return
        ask = self._ask("delete", str(session_id))
        if not self._send("delete_session", id=str(session_id), confirmed=True):
            self._drop_ask(ask)

    def list_sessions(self) -> list:
        return list(self._rows)

    def request_session_list(self) -> None:
        self.start()
        self._list_wanted = True
        self._send("get_sessions")

    def describe_session(self) -> None:
        s = self.session
        parts = [f"id {s.id}"]
        if s.name:
            parts.append(f"name {s.name}")
        parts.append(f"{len(s.messages)} messages")
        parts.append("attached to the VAF service")
        self.events.system_note(" · ".join(parts))

    def transcript_entries(self) -> list:
        from vaf.cli.tui_app.agent_bridge import AgentBridge
        return AgentBridge._transcript_entries(self.session)

    def request_transcript_replay(self) -> None:
        """The opened chat's conversation under the start banner (the boot read it),
        drawn before the reader draws what follows it."""
        waits = len(self._open_questions(self._opened))
        messages = self.session.messages
        if len(messages) > waits:
            self._draw_messages(messages[:len(messages) - waits])
        self.start()
        self.say_start_notes()                  # below the conversation, where they are read

    def note_streaming_started(self) -> None:
        if not self._streaming:
            self._streaming = True
            self._presence("talking")

    def begin_stopping(self) -> None:
        self._stopping.set()
        self.cancel_listen()

    def show_tools(self) -> None:
        """`tools`: the service's tools, asked for and shown when they arrive (`_on_tools`)."""
        self._wait_for("tools", TOOLS_TIMEOUT_S, TOOLS_UNANSWERED_NOTE, "get_tools")

    def _wait_for(self, what: str, limit: float, unanswered: str, kind: str,
                  owed: Optional[List[Dict[str, Any]]] = None, **fields) -> None:
        """Send a frame that is answered once: one request of a kind at a time, and one that
        gets no answer within `limit` seconds says `unanswered`. `owed` lists it until its
        answer comes, also when nobody waits any more."""
        with self._state_lock:
            if what in self._waits:
                return
            request = self._waits[what] = dict(fields)
            waiter = threading.Timer(limit, self._unanswered, args=(what, request, unanswered))
            waiter.daemon = True
            waiter.name = f"vaf-attach-{what}"
            request["timer"] = waiter
            if owed is not None:
                owed.append(request)
        waiter.start()
        if not self._send(kind, **fields):
            self._take_wait(what)
            if owed is not None:
                with self._state_lock:
                    owed[:] = [r for r in owed if r is not request]

    def _take_wait(self, what: str,
                   request: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """The open request of this kind is over (with `request`, only when it is that one):
        the request, or None when none was open."""
        with self._state_lock:
            wait = self._waits.get(what)
            if wait is None or (request is not None and wait is not request):
                return None
            del self._waits[what]
        self._cancel_timer(wait)
        return wait

    def _unanswered(self, what: str, request: Dict[str, Any], note: str) -> None:
        # Its own request only: a timer that already ran out while the answer was read is not
        # cancelled any more, and another request may be open by now.
        if self._take_wait(what, request):
            self.events.system_note(note)

    def _on_tools(self, frame) -> None:
        if not self._take_wait("tools"):
            return
        rows = []
        if not frame.get("error") and frame.get("tools"):
            from vaf.cli.tool_catalog import describe_entries
            try:
                rows = describe_entries(frame["tools"])
            except Exception:
                logger.debug("a tool list that cannot be read", exc_info=True)
        if rows:
            _optional(self.events, "tool_rows", rows)
        else:
            self.events.system_note(TOOLS_FAILED_NOTE)

    # What `LocalCommands` asks of a bridge.
    def _run_local(self, fn) -> None:
        def _run():
            if not self._local_lock.acquire(blocking=False):
                self.events.system_note(LOCAL_WAIT_NOTE)
                self._local_lock.acquire()
            try:
                fn()
            except Exception as exc:
                self.events.event_note("Error", f"the command failed: {exc}", "error")
            finally:
                self._local_lock.release()

        threading.Thread(target=_run, daemon=True, name="vaf-attach-local").start()

    def _undo_place(self) -> str:
        folder = start_folder()
        return f" in {folder}" if folder else ""

    def _export_source(self):
        """The chat the person sees when the command is given, read from the store: this
        bridge keeps only what the frames showed. Read without taking it over
        (`restore_state`, `repoint`)."""
        sid = self._shown_id
        with self._lock:
            seen = self._running_seen.get(sid, _NOTHING)
            ends = self._unnamed_ends.get(sid, 0)

        def _read():
            from vaf.core.session import SessionManager
            # Asked now: the reply may have ended while another command ran before this one.
            running = self._turn_running_in(sid) or self._runs_unseen(sid, seen, ends)
            manager = SessionManager()
            try:
                chat = manager.load(sid, restore_state=False, repoint=False)
            except FileNotFoundError:
                chat = None             # a new chat the service removed or did not store yet
            if chat is None or not chat.messages:
                raise NothingToExport(NOTHING_STORED_NOTE + (
                    NOTHING_STORED_RUNNING_NOTE if running else ""))
            return manager, chat, EXPORT_RUNNING_CLAUSE if running else ""
        return _read

    def _runs_unseen(self, sid: str, seen: Any, ends: int) -> bool:
        """Whether the turn seen running in this chat earlier (`seen`) may still run, though this
        terminal no longer sees the chat: another one is on screen, or the connection ended. The
        end of a turn is told for every chat. `ends`: how many without an id were told by then (VAF's
        own words, the summary of a sub-agent, name no turn)."""
        with self._lock:
            return (seen is not _NOTHING and seen not in self._over
                    and (seen is not None or self._unnamed_ends.get(sid, 0) == ends)
                    and (self._closed or sid != str(self.session.id)))

    # The in-process lane's timers and seams, which the service owns here.
    def drain_tick(self) -> None:
        """The service's runner delivers the sub-agent results (Rule 4.3)."""

    def queue_tick(self) -> None:
        """The service consumes its task queue."""

    def refresh_context(self) -> None:
        """The gauge follows the service's `context_status` frames."""

    def on_sink_event(self, evt) -> None:
        """No agent here, no sink."""

    # ── what this terminal does not do ──────────────────────────────────────────────
    unavailable_commands = {"halt": HALT_NOTE}

    def command_refusal(self, word: str, *, toast: bool = False) -> str:
        """Why the command `word` cannot run now, or "": asked by the app before anything
        else, a confirmation question or a picker included. `toast`: it is read over Settings."""
        if self._closed and word in ("clear", "model"):
            return self._not_connected
        if word == "model":
            return self._switching or self._reply_refusal("switch", toast=toast)
        if word == "undo":
            if not start_folder():
                return UNDO_FOLDER_GONE_NOTE
            return self._reply_refusal("undo")
        return self.unavailable_commands.get(word, "")

    def _reply_refusal(self, what: str, *, toast: bool = False) -> str:
        """Why `what` waits for the end of a reply, or "". A reply of any chat this terminal
        sent a message in counts: one left by `clear` or a switch goes on in the service, in the
        same files and on the same model."""
        with self._lock:
            writing = [*self._unfinished, *self._running_seen]
        if not writing:
            return ""
        if str(self.session.id) in writing:
            return (REPLY_PLAIN_NOTE if toast else REPLY_NOTE).format(what=what)
        name = next((r["name"] for r in self._rows if r.get("id") == writing[0]), "")
        return REPLY_ELSEWHERE_NOTE.format(chat=_chat_label(name, writing[0]), what=what)

    @property
    def _undo_warning(self) -> str:
        """What the question before `undo` adds: one sentence, of the reason that lasts longer."""
        if self._chat_deleted:
            return UNDO_DELETED_NOTE
        return UNDO_CUT_OFF_NOTE if self._cut_off else ""

    def command_question(self, word: str) -> str:
        """What `undo`, `clear` and `restart` do while attached is not what the registry's
        question says: the folder is this terminal's own, `clear` opens another chat, and
        `restart` ends no reply, leaves the service alone and signs in again."""
        if word == "undo":
            return (f"Undo the last snapshot{self._undo_place()}? Files there are rewritten."
                    + self._undo_warning)
        if word == "clear":
            return CLEAR_QUESTION + (
                "" if str(self.session.id) in self._husks else CLEAR_KEPT_QUESTION)
        if word == "restart":
            return RESTART_QUESTION.format(
                chat="opens this chat again" if self.restart_chat else "opens a new chat"
            ) + (RESTART_REPLY_NOTE if self.turn_running else "")
        return ""

    # ── what the service's agents take over (module docstring) ──────────────────────
    def _exchange(self, open_requests: str, kind: str, **fields) -> Optional[Dict[str, Any]]:
        """Send a frame whose answer names no request, and wait for that answer: its frame, or
        None when none came. `open_requests` names the list of the open requests of this kind,
        which the service answers in the order it got them. Never on the UI thread."""
        request: Dict[str, Any] = {"done": threading.Event(), "answer": None}
        with self._save_lock:               # listed in the order the frames go out
            waiting = getattr(self, open_requests)      # here: a lost connection replaces it
            waiting.append(request)
            if not self._send(kind, **fields):
                waiting.remove(request)
                return None
        request["done"].wait(SAVE_TIMEOUT_S)
        return request["answer"]

    def _save_config(self, values: Dict[str, Any]) -> str:
        """Send `values` as `save_config` and wait for the answer: "" once the service took
        them, else how the sentence "the VAF service ..." ends. Never on the UI thread."""
        answer = self._exchange("_saves", "save_config", config=values)
        if answer is None:
            return NOT_CONFIRMED
        if answer.get("status") == "success":
            return ""
        error = str(answer.get("error") or "").rstrip(". ")
        return NOT_TAKEN + (f": {error}" if error else "")

    def apply_provider_change(self, provider: str = "", model: str = "", *, new_key: str = "",
                              ask: bool = True) -> None:
        """Switch the provider, its model or its key: the switch of every terminal here, then
        the service takes the values over. `ask`: a switch to `local` that starts a download
        asks first and changes nothing until it is answered with yes."""
        self._start_switch(SWITCH_RUNNING_NOTE, self._switch_error,
                           lambda: self._switch_provider(provider, model, new_key, ask))

    def _start_switch(self, running: str, broke: Callable[[], None],
                      work: Callable[[], Optional[tuple]]) -> None:
        """Do one switch at a time, off the UI thread. `running` is what a second one is told,
        `broke` says that `work` failed on an error of its own, and `work` returns the question to
        ask first with what a yes does, or nothing."""
        refusal = self.command_refusal("model")      # again: the picker may have been open long
        if refusal:
            self.events.system_note(refusal)
            return
        self._switching = running

        def _run():
            question = None
            try:
                question = work()
            except Exception:
                broke()
            finally:
                self._switching = ""
            if question:
                self.events.ask_yes(*question)

        try:
            threading.Thread(target=_run, daemon=True, name="vaf-attach-switch").start()
        except Exception:                   # no thread left: on the UI thread it ends the app
            self._switching = ""
            broke()

    def _switch_provider(self, provider: str, model: str, new_key: str,
                         ask: bool) -> Optional[tuple]:
        """`apply_provider_change`'s work (`_start_switch`)."""
        from vaf.core import provider_switch
        from vaf.core.config import Config
        target = provider or str(Config.get("provider", "local") or "local")
        missing = ""
        if target == provider_switch.LOCAL:
            from vaf.core.backend import missing_local_model
            missing = missing_local_model()
            if missing and ask:
                from vaf.core.local_engine import CURATED_MODELS
                gb = dict(CURATED_MODELS).get(missing)
                size = f"{gb:.2f} GB" if gb else "several GB"
                return DOWNLOAD_QUESTION.format(model=missing, size=size), lambda: (
                    self.apply_provider_change(provider, model, new_key=new_key, ask=False))
        # Before the write: the service may start the download as soon as the file says `local`.
        awaited, self._awaited_model = self._awaited_model, missing
        result = provider_switch.switch_provider(
            target, model if provider else "", new_key=new_key, verify=self._check_key,
            # Again: the key check takes seconds, and a message may have gone out meanwhile.
            before_write=lambda: self._reply_refusal("switch"))
        if result.status != "done":
            self._awaited_model = awaited
            self.events.event_note("Provider", result.text, "warning")
            return None
        if result.note:
            self.events.event_note("Provider", result.note, "warning")
        values = {"provider": result.provider}
        if result.model:
            values[f"api_model_{result.provider}"] = result.model
        why = self._save_config(values)
        # Before the sentence: whoever reads it finds the model it names in the top bar.
        self.events.chrome_changed()
        if why:
            if why != NOT_CONFIRMED:        # unanswered, the service may still download the model
                self._awaited_model = ""
            self.events.event_note("Provider", SAVED_BUT_NOTE.format(why=why), "warning")
        elif result.provider == provider_switch.LOCAL:
            # The result's text names the provider only; what runs is the engine in use.
            from vaf.core import local_engine
            self.events.system_note(f"The provider is set to local · {local_engine.label()}."
                                    + SWITCHED_NOTE + LOCAL_LOADS_NOTE)
        else:
            self.events.system_note(result.text + SWITCHED_NOTE)
        return None

    def _on_download(self, frame) -> None:
        """The download a switch to `local` from here started, one line at its start and one at
        its end; any other one is not shown. One that did not finish stays awaited: the service
        goes on with another model, or tries again at the next message."""
        if frame.get("type") == "model_download_progress":
            if self._awaited_model and not self._downloading:
                self._downloading = str(frame.get("repo_id") or self._awaited_model)
                self.events.system_note(DOWNLOAD_STARTED_NOTE.format(repo=self._downloading))
        elif self._downloading:
            repo, self._downloading = self._downloading, ""
            if frame.get("success"):
                self._awaited_model = ""
                self.events.system_note(DOWNLOADED_NOTE)
            else:
                error = str(frame.get("error") or "").rstrip(". ")
                self.events.system_note(NOT_DOWNLOADED_NOTE.format(
                    repo=repo, why=f" ({error})" if error else ""))

    def _ask_for_jobs(self) -> None:
        """Ask for the machine-level job that may run already: its earlier frames went to those
        who were connected. Nobody waits for the answer, so a frame that does not go out is not
        said."""
        try:
            self._socket.send("get_maintenance_status")
        except Exception:
            logger.debug("a frame did not go out", exc_info=True)

    def _on_maintenance(self, frame) -> None:
        """A machine-level job of the service (the engine's setup, the memory database): one
        notice at its start and one at its end, not one per frame. The answer to
        `_ask_for_jobs` names no job once it is over: one whose end this terminal missed is said
        to be over, not how it went."""
        now = {"kind": str(frame.get("kind") or ""), "error": str(frame.get("error") or "")[:200],
               **{key: frame[key] if type(frame.get(key)) is int else 0
                  for key in ("done", "total")}}
        active, was = frame.get("active") is True, self._job
        self._job = now if active else None
        if was is not None and (not active or now["kind"] != was["kind"]):
            over = now if now["kind"] == was["kind"] else dict(was, unseen=True)
            _optional(self.events, "maintenance", over, False)
        if active and (was is None or now["kind"] != was["kind"]):
            _optional(self.events, "maintenance", now, True)

    def save_service_setting(self, key: str, value: Any) -> None:
        """Have the service write a setting its agents hold as a copy, and tell the app what
        became of it (`setting_saved`)."""
        problem = self._not_connected if self._closed else (
            self._reply_refusal("change it", toast=True) if key == "n_ctx" else "")
        if problem:
            self.events.setting_saved(key, value, problem)
            return

        def _run():
            from vaf.core.config import Config
            why = self._save_config({key: value})
            if not why and Config.get(key) != value:
                why = NOT_TAKEN
            self.events.setting_saved(key, value, f"the VAF service {why}." if why else "")

        try:
            threading.Thread(target=_run, daemon=True, name="vaf-attach-setting").start()
        except Exception:
            logger.warning("the setting was not sent", exc_info=True)
            self.events.setting_saved(key, value, "it could not be sent; try again.")

    # ── the local engine and its model (module docstring, THE LOCAL ENGINE) ─────────
    def _serving(self):
        """The service that runs now, its address and the look at who listens there, which it has
        just passed; None when none runs. The token goes nowhere else."""
        from vaf.core.instance import find_service
        from vaf.core.parent_relay import internal_api_base
        service = find_service()
        if service is None:
            return None
        base = internal_api_base()

        def look() -> None:
            _check_serving(service, base, wait=False)
        look()
        return service, base, look

    def _ask_engine(self, method: str, body: Optional[Dict[str, Any]] = None,
                    query: str = "") -> Dict[str, Any]:
        """The answer of the local engine's route. Raises `AttachedUnavailable` with the sentence
        that says why there is none. Never on the UI thread."""
        from vaf.harness import ws_client
        if self._closed:
            raise AttachedUnavailable(self._not_connected)
        if time.time() >= self._token_ends - TOKEN_MARGIN_S:
            raise AttachedUnavailable(EXPIRED_NOTE)
        try:
            found = self._serving()
            if found is None:
                raise AttachedUnavailable(NO_SERVICE_NOTE)
            _service, base, look = found
            return ws_client.service_request(self._token, method, ENGINE_ROUTE + query, body,
                                             base=base, look=look)
        except (AttachRefused, ws_client.ServiceRefused) as exc:    # the first is a SystemExit
            raise AttachedUnavailable(exc.reason) from None

    def engine_state(self, model: Optional[str] = None) -> Dict[str, Any]:
        """What the engine and model submenus show (`local_engine.state` of the service, with
        `model` for another vLLM model's download state). Raises ValueError for an answer without
        its parts, as a service of another version may give."""
        from urllib.parse import quote
        state = self._ask_engine("GET", query="" if model is None else "?model=" + quote(model))
        if not (state.get("engine") in ("llama", "vllm")
                and all(isinstance(state.get(part), dict) for part in ("support", "vllm"))):
            raise ValueError("the local engine's state has not its shape")
        return state

    def list_local_models(self) -> List[str]:
        """The names of the local model files the service has."""
        answer = self._exchange("_model_lists", "get_models")
        if answer is None:
            raise AttachedUnavailable(f"the VAF service {NOT_ANSWERED}")
        models = answer.get("models")
        return sorted(m for m in models if isinstance(m, str)) if isinstance(models, list) else []

    def apply_engine(self, engine: str, model: Optional[str] = None, install: bool = False,
                     gpu_share: Any = None, *, make_local: bool = False) -> None:
        """Have the service switch the local engine, its vLLM model or GPU memory, and say its
        steps and its end. `make_local`: a done switch also moves an API provider's chat to this
        machine. What has to be asked first was asked (`screens.switch_engine`)."""
        body: Dict[str, Any] = {"engine": engine, "install": bool(install)}
        body.update({key: value for key, value in (("model", model), ("gpu_share", gpu_share))
                     if value is not None})
        self._start_switch(LOCAL_SWITCH_NOTE, self._engine_broke, lambda: self._switch_engine(
            body, make_local))

    def _engine_broke(self) -> None:
        logger.warning("engine switch failed", exc_info=True)
        self.events.event_note("Engine", ENGINE_BROKE_NOTE, "error")

    def _switch_engine(self, body: Dict[str, Any], make_local: bool) -> Optional[tuple]:
        """`apply_engine`'s work (`_start_switch`)."""
        from vaf.core.config import Config
        try:
            started = self._ask_engine("POST", body).get("started_at")
        except AttachedUnavailable as exc:
            self.events.event_note("Engine", str(exc), "warning")
            return None
        job = self._follow_engine_job(started)
        if job is None:
            return None
        if job.get("error") or not isinstance(job.get("result"), dict):
            logger.warning("the service's engine switch failed: %s", job.get("error"))
            self.events.event_note("Engine", ENGINE_BROKE_NOTE, "error")
            return None
        done = self._engine_done(job["result"], str(job.get("log") or SERVICE_LOG))
        self.events.chrome_changed()
        if done and make_local and str(Config.get("provider", "local") or "local") != "local":
            try:
                question = self._switch_provider("local", "", "", True)
            except Exception:       # its own sentence: the engine did switch
                logger.warning("the provider did not follow the engine", exc_info=True)
                self.events.event_note("Provider", PROVIDER_LEFT_NOTE, "error")
                return None
            return question and (*question, ENGINE_ONLY_NOTE)
        return None

    def _follow_engine_job(self, started: Any) -> Optional[Dict[str, Any]]:
        """The service's switch that began at `started`, once it has ended, with its steps said on
        the way; None when this terminal quits first, or cannot learn the end, which it says. The
        connection may end meanwhile and come back; a service that was started again has no such
        job any more."""
        said, answered = None, time.monotonic()
        while not self._stopping.wait(JOB_POLL_S):
            try:
                job = self._ask_engine("GET").get("job")
            except AttachedUnavailable:
                if self._ended_note or time.monotonic() - answered >= JOB_LOST_S:
                    break
                continue
            answered = time.monotonic()
            if not isinstance(job, dict) or job.get("started_at") != started:
                break
            if not job.get("running"):
                return job
            if job.get("phase") != said:
                said = job.get("phase")
                self._engine_step(job)
        if not self._stopping.is_set():
            self.events.event_note("Engine", JOB_LOST_NOTE, "warning")
        return None

    def apply_local_model(self, filename: str) -> None:
        """Have the service save another local model file, which its engine and its agents then
        follow. Replies that this cuts off were asked about (`screens.choose_local_model`)."""
        from vaf.core import local_engine
        if local_engine.is_vllm():
            self.events.event_note("Model", GGUF_UNDER_VLLM_NOTE, "warning")
            return
        self._start_switch(LOCAL_SWITCH_NOTE, self._model_broke,
                           lambda: self._switch_model(filename))

    def _model_broke(self) -> None:
        logger.warning("local model switch failed", exc_info=True)
        self.events.event_note("Model", "the local model switch failed on an internal error; "
                                        "try again", "error")

    def _switch_model(self, filename: str) -> None:
        """`apply_local_model`'s work (`_start_switch`)."""
        from vaf.core.config import Config
        local = str(Config.get("provider", "local") or "local") == "local"
        why = self._save_config({"model": filename})
        if not why and Config.get("model") != filename:
            why = NOT_TAKEN
        self.events.chrome_changed()
        if why:
            self.events.event_note("Model", f"{filename}: the VAF service {why}.", "warning")
        else:
            self.events.system_note((MODEL_SET_NOTE if local else MODEL_KEPT_NOTE).format(
                name=filename))

    def stop_speech(self, *, announce: bool = True) -> None:
        """No speech plays in this process; the quiet stop every submit makes is no
        command."""
        if announce:
            self.events.system_note(HALT_NOTE)

    # ── the way out ─────────────────────────────────────────────────────────────────
    def _remove_if_untouched(self, session_id: str) -> None:
        """A chat this bridge created and nobody wrote in: the service removes it when it is
        still untouched by its own rule (a `delete_session` without `confirmed`), and keeps it
        otherwise."""
        if session_id in self._husks:
            self._husk_gone.clear()
            if not self._remove_untouched(session_id):
                self._husks.discard(session_id)

    def _remove_untouched(self, session_id: str) -> bool:
        """Ask the service to remove this chat if it is untouched; whether that went out."""
        ask = self._ask("delete", str(session_id))
        sent = self._send("delete_session", id=str(session_id))
        if not sent:
            self._drop_ask(ask)
        return sent

    def shutdown(self) -> None:
        """Close the connection and end the token, whatever else fails."""
        self.begin_stopping()
        self._end_ring()
        for what in ("tools", "restore"):
            self._take_wait(what)
        with self._state_lock:
            for request in self._switches:
                self._cancel_timer(request)
        try:
            self.farewell = self._farewell()
            current = str(self.session.id)
            if current in self._husks and not self._closed:
                self._remove_if_untouched(current)
                if self._reader is not None and self._reader.is_alive():
                    self._husk_gone.wait(QUIT_WAIT_S)
        except Exception:
            logger.debug("leaving the chat failed", exc_info=True)
        finally:
            try:
                self._socket.close()        # a later one is closed by who opened it (`_try_again`)
            except Exception:
                pass
            if self._reader is not None:
                # One that is connecting again ends by itself, at the latest with the 10 s of a
                # connection nobody answers; nothing of it is waited for.
                self._reader.join(timeout=0.2 if self._closed else QUIT_WAIT_S)
            self.end_token()

    def end_token(self) -> None:
        end, self._end_token = self._end_token, None
        if end is not None:
            try:
                end()
            except Exception:
                logger.debug("ending the terminal's token failed", exc_info=True)

    def _farewell(self) -> str:
        session_id = str(self.session.id)
        count = len(self.session.messages)
        running = self.turn_running and not self._closed
        if not session_id or not (count or running):
            return ""
        said = f" ({count} message{'' if count == 1 else 's'})" if count else ""
        return "\n".join([
            f"Chat {session_id} stays with the VAF service{said}."
            + (FAREWELL_RUNNING if running else ""),
            "", "  To come back to it, in the browser or here:",
            f"    vaf run --session {session_id}"])


_FINAL_KEY = "final"


def _round_of(frame) -> Optional[int]:
    """The generation round a frame names, or None."""
    key = frame.get("round")
    return key if isinstance(key, int) and not isinstance(key, bool) else None


def _step_of(event) -> Optional[tuple]:
    """What an event of a replay is a part of: a tool call or a round's text. None for the rest."""
    if event["type"] == "tool_update":
        call = event.get("toolId")
        return ("tool", _turn_of(event), call if isinstance(call, str) and call else id(event))
    if event["type"] == "agent_message_update":
        return ("text", _turn_of(event), _round_of(event))
    return None


def _older_steps(events) -> set:
    """The steps of a replay beyond the newest REPLAY_CAP. A tool that still runs is none of them:
    its end is news."""
    steps = list(OrderedDict.fromkeys(_step_of(e) for e in events if _step_of(e) is not None))
    ended = {_step_of(e) for e in events
             if e["type"] != "tool_update" or e.get("subType") in ("end", "error")}
    return {step for step in steps[:-REPLAY_CAP] if step in ended}

_HANDLERS = {
    "status_update": ServiceBridge._on_status,
    "agent_message_update": ServiceBridge._on_message_update,
    "agent_message_append": ServiceBridge._on_message_append,
    "message_complete": ServiceBridge._on_turn_end,
    "generation_stopped": ServiceBridge._on_stopped,
    "turn_left_queue": ServiceBridge._on_turn_left,
    "tool_update": ServiceBridge._on_tool,
    "gate_required": ServiceBridge._on_gate,
    "gate_decision": ServiceBridge._on_gate_decision,
    "gate_expired": ServiceBridge._on_gate_expired,
    "context_status": ServiceBridge._on_context,
    "new_log": ServiceBridge._on_log,
    "clear_last_assistant": ServiceBridge._on_retraction,
    "live_replay": ServiceBridge._on_replay,
}

# The events of a `live_replay` this terminal draws; the rest are the views of a sub-agent, a
# workflow and a document, which it has none of.
_REPLAYED = ("agent_message_update", "tool_update", "message_complete")
# What the service puts behind a text it cut (docs/web-ui/WEBUI_WEBSOCKET_FLOW.md, the chat's
# live record).
CUT_MARK = " [truncated]"


# The client type an `access_denied` names (`command`) -> the kind of request it refuses.
_DENIED_KIND = {"load_session": "load", "rename_session": "rename",
                "delete_session": "delete", "chat": "chat",
                "stop_generation": "stop", "gate_response": "gate"}


class ChatRefused(Exception):
    """The service did not open the chat it was asked for. `gone`: asking again cannot help, for
    this account there is no such chat (any more). `said`: the service's own sentence about a
    chat it cannot read."""

    def __init__(self, reason: str, *, gone: bool = False, said: str = "") -> None:
        super().__init__(reason)
        self.gone, self.said = gone, said


class _Final(Exception):
    """Why the terminal does not connect again: the sentence for the person."""


def _fields_taken(socket) -> frozenset:
    """Which optional fields of `chat` the service on this connection takes."""
    greeting = getattr(socket, "greeting", None)
    taken = greeting.get("chatFields") if isinstance(greeting, dict) else None
    return frozenset(taken if isinstance(taken, list) else ())


def _account_of(socket) -> str:
    """The account the service answers this connection for, or "" when its greeting names none."""
    greeting = getattr(socket, "greeting", None)
    return str(greeting.get("accountId") or "") if isinstance(greeting, dict) else ""


def _says_same(message, text: str) -> bool:
    return str(message.get("content") or "").strip() == text.strip()


def _refusals(messages) -> Dict[str, Dict[str, Any]]:
    """By turn, what the chat has right behind a question that names a turn when it names none itself:
    the refusal of a turn no model could answer, or VAF's own words behind one that said nothing.
    What came live has no time and stands behind every question, so it tells nothing."""
    return {_turn_of(asked): m for asked, m in zip(messages, messages[1:])
            if asked.get("role") == "user" and _turn_of(asked) and m.get("role") == "assistant"
            and _turn_of(m) is None and m.get("timestamp")}


def _stamp(message) -> float:
    """When the service stored a message, or 0.0."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(message.get("timestamp"))).timestamp()
    except Exception:
        return 0.0


def _chat_label(name: str, sid: str) -> str:
    """How a note names a chat: its title when it has one, else the start of its id."""
    return f'chat "{name}"' if name else f"chat {sid[:12]}"


def _sentence_of(frame: Dict[str, Any]) -> str:
    """The service's sentence in an `error`."""
    return str(frame.get("message") or "").strip() or "The VAF service named no reason."


def _not_opened(session_id, title: str = "") -> str:
    if session_id and title:
        return (f'The VAF service did not open chat "{title}". `vaf session list` shows the '
                "chats.")
    if session_id:
        return (f"The VAF service did not open chat {session_id}. `vaf session list` shows "
                "the chats.")
    return ("The VAF service did not open a new chat. Try again; `vaf health` shows whether "
            "the service is well.")


def _duration(start: str, end: str) -> str:
    from datetime import datetime
    try:
        secs = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except Exception:
        return ""
    return f"{max(secs, 0.0):.1f}s"


# ── the boot (plain terminal, before the app takes the screen) ─────────────────────

class AttachFailed(SystemExit):
    """The attach boot stops with exit 1: the person stopped it (Ctrl+C, a closed window), or
    the door did not open."""

    def __init__(self) -> None:
        super().__init__(1)


class AttachRefused(AttachFailed):
    """This terminal cannot attach; `reason` is a sentence for the person. Nothing was printed:
    whoever asked for the attach decides whether the terminal ends or runs its own agent
    (`_run_app` in vaf/cli/cmd/run.py). `about_chat`: VAF answers and only the chat does not open,
    so an agent in this terminal is no way out."""

    def __init__(self, reason: str, *, about_chat: bool = False) -> None:
        super().__init__()
        self.reason, self.about_chat = reason, about_chat


class StoreRefused(AttachRefused):
    """The account store failed at once; a service that is starting brings it up."""


# ── the token's lifecycle and the signals ───────────────────────────────────────────
#
# THE RULE THAT CLOSES THE CLASS. While the lane owns anything that must end (a mint in flight,
# a token, a bridge), a signal handler never raises: it records the signal, and asks a running
# app to exit. Only code ends the token, at the points where it checks what was recorded. An
# exception thrown into an arbitrary statement (between a thread's start and the `try` that
# owns it, inside a join, inside the token's end) was the race three rounds of review kept
# finding one instance of; there is now no such exception. Blocking the signals with
# `pthread_sigmask` was measured against this and does not hold: a signal the main thread
# blocks is delivered to another thread of the process, and CPython then runs the Python
# handler on the main thread all the same; it also does not exist on Windows.
#
# TWO PATHS END A TOKEN: its owner, through `end_token` (the boot's failure, the bridge's
# shutdown), and the worker that minted it for nobody (`_run_auth`'s `undo`: the start
# stopped waiting for the store), in the worker's own thread, never a new one. The handlers
# stay installed until that work has ended (`_wait_for_inflight`, inside `exit_on_signals`),
# so neither a second Ctrl+C (`vaf run`'s handler sweeps the session store's empty chats)
# nor a second SIGTERM or SIGHUP (their default kills the process) meets it.

# The account-store work still running, by the Event its worker sets when it has finished,
# its undo included: an Event, never `Thread.join`, which CPython ends at once for a thread
# whose earlier join was interrupted. How long the lane waits for it on its way out, in all
# (the end of the token at shutdown counts against the same time).
_INFLIGHT: set = set()
_INFLIGHT_LOCK = threading.Lock()
EXIT_WAIT_S = 10.0
# After this long a wait says what it waits for, once.
SLOW_NOTE_S = 1.0


ENDING_NOTE = "Ending this terminal's sign-in ..."
STAYS_LISTED_NOTE = ("VAF's account database does not answer. The sign-in stays listed under "
                     "Settings, Account until it expires; end it there.")
STOPPING_NOTE = "Stopping as soon as the sign-in has finished ..."
SIGNING_IN_NOTE = "Signing this terminal in ..."
STARTING_NOTE = "The VAF service is starting; waiting for it ..."
WAITING_NOTE = "Waiting for the VAF service's web server ..."
# The lines said once per process: a slow store and the exit wait after it say one line.
_said: set = set()


def _say_once(line: str) -> None:
    if line in _said:
        return
    _said.add(line)
    from vaf.cli.ui import UI
    UI.info(line)


def _teardown_left() -> float:
    """What is left of the lane's one teardown budget (`EXIT_WAIT_S` from the first teardown
    step, `stopping_at`): the token's end and the exit wait share it, so a slow store holds
    the terminal at most that long in all."""
    guard = _ACTIVE_GUARD[-1] if _ACTIVE_GUARD else None
    if guard is None:
        return EXIT_WAIT_S
    if guard.stopping_at is None:
        guard.stopping_at = time.monotonic()
    return max(0.0, guard.stopping_at + EXIT_WAIT_S - time.monotonic())


def _wait_for_inflight(deadline: float) -> None:
    """Wait, until `deadline` (monotonic), for the account-store work still running; say
    what it waits for, once, and what a person can do when the time ran out first."""
    with _INFLIGHT_LOCK:
        pending = [done for done in _INFLIGHT if not done.is_set()]
    if not pending:
        return
    _say_once(ENDING_NOTE)
    for done in pending:
        done.wait(max(0.0, deadline - time.monotonic()))
    if not all(done.is_set() for done in pending):
        _say_once(STAYS_LISTED_NOTE)


def _run_auth(work, *, timeout: float = 30.0, undo=None, slow_note: str = "",
              stop_note: str = ""):
    """`work(db)` against the account store, on a thread of its own with its own event loop,
    so the caller's wait can end (its timeout, a signal) while the store still works. On that
    thread the store hands out an engine for this one use (vaf/memory/database.py), so the two
    calls of one process (the mint at the start, the end at quit) share no connection.

    The caller owns the result when it returns it. When its wait runs out (TimeoutError), or
    ends in an exception, the result is nobody's: a worker that publishes into that state
    runs `undo(db, value)` itself, in its own thread (for the mint: it ends the token it
    made). The lock makes the two sides agree on which of them owns the result. Inside the
    attached lane nothing ends the wait but its timeout (`exit_on_signals` never raises while
    the lane owns work); a caller without that guard whose wait a KeyboardInterrupt ends
    leaves a result that had already arrived to nobody (named boundary: only tests call it
    so). `slow_note` is said once when the wait passes `SLOW_NOTE_S`; `stop_note` once when a
    signal is recorded while it waits, so a Ctrl+C that has to wait for the store is
    answered at once (the wait is read in short slices for both)."""
    import asyncio

    box: Dict[str, Any] = {}
    lock = threading.Lock()
    abandoned = threading.Event()
    done = threading.Event()

    async def _with_db(job):
        from vaf.auth.database import get_auth_db
        async with get_auth_db() as db:
            return await job(db)

    def _go():
        try:
            try:
                value, error = asyncio.run(_with_db(work)), None
            except BaseException as exc:      # handed to the caller's thread
                value, error = None, exc
            with lock:
                if error is None:
                    box["value"] = value
                else:
                    box["error"] = error
                mine = abandoned.is_set()
            if mine and error is None and value and undo is not None:
                try:
                    asyncio.run(_with_db(lambda db: undo(db, value)))
                except Exception:
                    logger.debug("undoing an abandoned result failed", exc_info=True)
        finally:
            with _INFLIGHT_LOCK:
                _INFLIGHT.discard(done)
            done.set()

    with _INFLIGHT_LOCK:
        _INFLIGHT.add(done)
    worker = threading.Thread(target=_go, daemon=True, name="vaf-attach-auth")
    started = time.monotonic()
    deadline = started + timeout
    try:
        worker.start()
        while not done.wait(max(0.0, min(0.1, deadline - time.monotonic()))):
            if time.monotonic() >= deadline:
                break
            guard = _ACTIVE_GUARD[-1] if _ACTIVE_GUARD else None
            if stop_note and guard is not None and guard.signalled:
                _say_once(stop_note)
            # Once the stop was said, the wait is not described a second way.
            if (slow_note and time.monotonic() - started >= SLOW_NOTE_S
                    and not (stop_note and stop_note in _said)):
                _say_once(slow_note)
    except BaseException:
        with lock:
            abandoned.set()
        if not worker.is_alive() and not done.is_set():
            with _INFLIGHT_LOCK:              # never started: nothing to wait for
                _INFLIGHT.discard(done)
        raise
    with lock:
        if "value" not in box and "error" not in box:
            abandoned.set()
            raise TimeoutError("the account store did not answer")
    if "error" in box:
        raise box["error"]
    return box.get("value")


async def _end_session(db, minted) -> None:
    from vaf.auth import sessions
    await sessions.end_session(db, minted[0])


def _end_token_now(token: str) -> None:
    """End this terminal's session row of `token` (`sessions.end_session`), or say that it stays:
    while an update runs, the store is not there."""
    async def _do(db):
        await _end_session(db, (token,))
    try:
        _run_auth(_do, timeout=_teardown_left(), slow_note=ENDING_NOTE)
    except Exception:
        _say_once(STAYS_LISTED_NOTE)
        raise


def mint_token() -> Tuple[str, Callable[[], None]]:
    """The terminal's token for the local admin's account, and the function that ends it.
    Raises `AttachRefused` when there is no such account or the store cannot be asked:
    `StoreRefused` when the store failed at once, which is worth another try while the service
    starts, and not when it accepted and stayed silent."""
    from vaf.auth import sessions
    from vaf.auth.user_admin import UserAdminError, find_user
    from vaf.core.config import get_local_admin_username

    username = get_local_admin_username()

    async def _mint(db):
        user = await find_user(db, username)
        if user is None or not user.is_active:
            return None
        return await sessions.mint_terminal_token(db, user)

    try:
        minted = _run_auth(_mint, undo=_end_session,
                           slow_note=SIGNING_IN_NOTE, stop_note=STOPPING_NOTE)
    except sessions.ProgramTokenRefused as exc:
        raise AttachRefused(exc.message) from None
    except UserAdminError as exc:           # the name in the settings means several accounts
        raise AttachRefused(exc.message) from None
    except Exception as exc:
        kind = AttachRefused if isinstance(exc, TimeoutError) else StoreRefused
        raise kind("VAF's account database cannot be used for this terminal's sign-in; `vaf "
                   "repair` checks the services.") from exc     # the boot logs the cause
    if minted is None:
        raise AttachRefused(f"There is no active account named {username!r} on this machine "
                            "(`vaf users list` shows them).")
    token = minted[0]
    return token, lambda: _end_token_now(token)


def _signalled(guard) -> None:
    """A point where the boot may stop for a recorded signal: it raises, and the boot's own
    cleanup ends what it owns."""
    if guard is not None and guard.signalled:
        raise AttachFailed()


def _check_serving(service, base: str, *, wait: bool) -> None:
    """Raise `AttachRefused` unless the service's own process (`service`, what `find_service`
    named), one of this account and data folder, listens at `base`, the address this terminal
    is about to connect to. The token goes there, and any program can hold that port while the
    service does not."""
    from urllib.parse import urlsplit

    from vaf.core import instance
    from vaf.core.platform import get_vaf_dir
    found = instance.wait_until_serving(
        service, urlsplit(base).port, wait=wait,
        on_wait=lambda starting: _say_once(STARTING_NOTE if starting else WAITING_NOTE))
    if found != instance.SERVING:
        raise AttachRefused({
            instance.GONE: "The VAF service stopped while this terminal was waiting for it.",
            instance.STILL_STARTING: "The VAF service is still starting.",
            instance.OTHER_ACCOUNT: "The VAF that runs on this computer belongs to another "
                                    "account, or runs with administrator rights.",
            instance.OTHER_FOLDER: "The running VAF service does not use this terminal's data "
                                   f"folder ({get_vaf_dir()}). If it should, `vaf restart` "
                                   "repairs it.",
        }.get(found, "The VAF service runs, but its web server does not answer; `vaf health` "
                     "shows why."))


def _mint_while_starting(service, guard) -> Tuple[str, Callable[[], None]]:
    """`mint_token`, asked again every second while the service is still starting: it brings up
    the database the account store is in."""
    from vaf.core.instance import startup_left
    deadline = time.monotonic() + (startup_left(service.pid) if service is not None else 0.0)
    while True:
        try:
            return mint_token()
        except StoreRefused:
            if time.monotonic() >= deadline:
                raise
        _say_once(SIGNING_IN_NOTE)
        time.sleep(1.0)
        _signalled(guard)


def _load_for_later() -> None:
    """Import the client, and what only connecting again or `restart` needs of VAF: after an
    update the files on disk are another version than this process
    (`test_a_reconnect_loads_nothing` in tests/test_tui_reconnect.py)."""
    import websockets.sync.client  # noqa: F401

    import vaf.core.work_folder
    import vaf.core.workspace_guard
    import vaf.tools.filesystem  # noqa: F401 - what `take_folder` asks


def _has_file(session_id: str) -> bool:
    """Whether the store holds this chat. A file that cannot be looked at counts: the service
    then says whether it opens."""
    from vaf.core.session import InvalidSessionId, SessionManager, existing_session_files
    try:
        return bool(existing_session_files(SessionManager().storage_dir, session_id, first=True))
    except InvalidSessionId:
        return False
    except OSError:
        return True


def open_the_door() -> None:
    """The terminal's password, asked once per process (vaf/cli/gate.py). Raises `AttachFailed`
    with one line said when it does not open, or when the person stopped it there."""
    from vaf.cli.gate import require_admin_password
    from vaf.cli.ui import UI
    try:
        opened = require_admin_password()
    except AttachFailed:
        # Ctrl+C at the password prompt: the prompt's line ends, and it says what the
        # in-process lane says.
        print()
        UI.info("Authentication failed.")
        raise
    if not opened:
        UI.info("Authentication failed.")
        raise AttachFailed()


def boot_service_bridge(events, theme_key: str, session_id: Optional[str], *,
                        guard=None, service=None, new_if_missing: bool = False) -> ServiceBridge:
    """The attach lane's boot, in the plain terminal: the door, the wait for the service's web
    server, the token, the connection, the chat; and the microphone check, while the terminal is
    still plain. Raises `AttachRefused` with the reason when it cannot attach, and a plain
    `AttachFailed` when the person stopped it or the door did not open; the token ends on every
    way out after its mint. Everything the in-process boot does besides (module docstring, WHAT
    RUNS WHERE) is the service's.

    `service` is the running service (`instance.find_service`); without it (tests) nothing is
    waited for and nobody asks whose port it is. `new_if_missing`: a `session_id` the store does
    not hold opens a new chat, as in process, instead of asking the service for it.

    With `guard` (`exit_on_signals`): a signal before the mint ends the start at once (nothing
    is owned yet); from the mint on (`guard.owning`) it is only recorded, and the boot stops
    at its next point (`_signalled`), through its cleanup. The bridge is handed to the guard
    before it is returned: from then on the caller's teardown owns it."""
    from vaf.auth.sessions import TERMINAL_TOKEN_HOURS
    from vaf.cli.ui import UI
    from vaf.harness.ws_client import ServiceRefused, ServiceSocket

    open_the_door()
    socket = bridge = end_token = base = None
    try:
        if service is not None:
            from vaf.core.parent_relay import internal_api_base
            base = internal_api_base()
            _check_serving(service, base, wait=True)
        # Before anything is owned: a Ctrl+C here ends a start that has nothing to end.
        check_microphone(UI)
        missing = session_id if new_if_missing and session_id and not _has_file(session_id) else ""
        if missing:
            session_id = None

        if guard is not None:
            guard.owning = True
        token_ends = time.time() + TERMINAL_TOKEN_HOURS * 3600.0
        token, end_token = _mint_while_starting(service, guard)
        _signalled(guard)
        if service is not None:
            # Again right before the token goes out, to the address just looked at: the account
            # store can take 30 seconds. The client is imported before the look, not after it.
            _load_for_later()
            _check_serving(service, base, wait=False)
        try:
            socket = ServiceSocket.connect(token, base=base, look=None if service is None else (
                lambda: _check_serving(service, base, wait=False)))
        except ServiceRefused as exc:
            raise AttachRefused(exc.reason) from None
        bridge = ServiceBridge(socket, events, end_token=end_token, token=token,
                               token_ends=token_ends, service=service)
        bridge.take_folder(start_folder())
        if missing:
            bridge.start_notes.append(SESSION_MISSING_NOTE.format(id=missing))
        if session_id:
            # An older service says nothing about a chat it cannot load, and a long chat takes
            # a moment, so the wait below is silent; this line says what it waits for.
            UI.info(f"Opening chat {session_id} ...")
        try:
            bridge.open_chat(session_id,
                             should_stop=(lambda: guard.signalled) if guard else None)
        except ChatRefused as exc:
            raise AttachRefused(str(exc), about_chat=bool(exc.gone or exc.said)) from None
        _signalled(guard)
        if guard is not None:
            guard.bridge = bridge
        return bridge
    except BaseException as exc:
        # The teardown's one budget starts here (`_teardown_left`): the token's end and the
        # exit wait share it.
        if guard is not None and guard.stopping_at is None:
            guard.stopping_at = time.monotonic()
        if bridge is not None:
            # A new chat the service already made for this start is not left behind: the
            # service removes it when it is still untouched (`_remove_if_untouched`).
            bridge._remove_if_untouched(str(bridge.session.id))
        if socket is not None:
            socket.close()
        try:
            if end_token is not None:
                end_token()
        except Exception:
            logger.debug("ending the terminal's token failed", exc_info=True)
        # Not foreseen (a package that is missing, a stored value of another shape), or the
        # cause of a refusal: the sentences name no exception, the crash log has it.
        cause = exc if isinstance(exc, Exception) else exc.__cause__
        if cause is not None:
            import traceback

            from vaf.core.log_helper import append_crash_log
            path = append_crash_log("attach", "".join(traceback.format_exception(cause)))
        if isinstance(exc, Exception):
            raise AttachRefused("The sign-in to the VAF service failed"
                                + (f"; {path} has the details." if path else ".")) from None
        raise


# The guard in force, so `vaf run` installs it once, before anything of the attached lane
# starts, and `run_tui` takes the same one.
_ACTIVE_GUARD: list = []


@contextlib.contextmanager
def exit_on_signals():
    """While attached, SIGINT, SIGTERM and SIGHUP (the terminal window closed) end the lane
    the way Ctrl+Q does, so its teardown runs: the connection closes and the token's session
    ends. `vaf run`'s own SIGINT handler (vaf/cli/cmd/run.py) is never reached while attached:
    it sweeps the session store's empty chats, which are the service's.

    The handler (module comment above, THE RULE THAT CLOSES THE CLASS):
    - nothing owned yet (`owning` false: the checks before the start, the door): it ends the
      start with exit 1, since nothing has to end;
    - otherwise it never raises. It records the signal (`signalled`, which the boot and
      `_run_tui` read at their points), and with an app it sets `exit_requested` and asks a
      running loop to exit the app (public asyncio).

    On the way out it waits for the account-store work still running (`_wait_for_inflight`,
    up to `EXIT_WAIT_S` from `stopping_at`) BEFORE it gives the previous handlers back.
    Reentrant: an inner use yields the guard in force. Main thread only (a handler cannot be
    set elsewhere, and nothing is changed then). Named boundary, Windows: no SIGHUP, and a
    console window closed ends the process without a handler; the token stays listed until
    it expires."""
    if _ACTIVE_GUARD:
        yield _ACTIVE_GUARD[-1]
        return
    import asyncio
    import signal

    holder = SimpleNamespace(app=None, bridge=None, owning=False, signalled=False,
                             stopping=False, stopping_at=None)

    def _handler(signum, _frame):
        holder.signalled = True
        if not holder.owning:
            raise AttachFailed()
        app = holder.app
        if app is None or holder.stopping:
            return
        app.exit_requested = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        try:
            loop.call_soon_threadsafe(app.exit)
        except RuntimeError:
            pass

    previous = {}
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, _handler)
        except (ValueError, OSError):
            pass
    _ACTIVE_GUARD.append(holder)
    try:
        yield holder
    finally:
        holder.stopping = True
        start = holder.stopping_at if holder.stopping_at is not None else time.monotonic()
        try:
            _wait_for_inflight(start + EXIT_WAIT_S)
        finally:
            _ACTIVE_GUARD.remove(holder)
            for number, handler in previous.items():
                try:
                    signal.signal(number, handler)
                except (ValueError, OSError):
                    pass
