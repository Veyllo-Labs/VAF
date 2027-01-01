# The Terminal App (`vaf run`)

`vaf run` opens a full-screen terminal app (built on Textual). It chats with the VAF
service that already runs on this machine (`vaf start`, `vaf tray`), or runs an agent of its
own when none runs ([Which way a start takes](#which-way-a-start-takes)). A session opens
with a start block in the shape of `neofetch`, centred rather than pinned to a
corner: the Veyllo mark as terminal art, then version, the agent's name
from its identity, the session name and id, the active model, the local date
and time, and the one line that says how to reach older sessions. Below
that: a scrolling
transcript with streamed answers and the model's reasoning as a separate muted
think block, tool cards, event narration, the sub-agent status line, the
context-usage bar, the agent's avatar, and keyboard-complete overlays for
settings, model, history, sessions and help.

The transcript is strictly chronological - newest at the bottom, always: a
reply streamed after a tool call appears below that tool card (anything
mounted below the live reply seals it; the next chunk opens a new one at the
bottom). Answers render as markdown - headings, lists, emphasis and fenced
code with syntax highlighting - not as raw `**stars**`. Streaming chunks are
coalesced at 100 ms rather than re-rendered per token: the parser reparses only
the tail, so the cost stays flat as the answer grows. The view follows a
growing answer, but only while the reader is already at the newest line -
scroll up to read something and the transcript leaves you there until you come
back down. Following is the transcript's own anchored state, evaluated inside
the layout pass, not a scroll position recomputed after each growth: widget
heights are set after the mount, so a measurement taken between the two reads a
transcript that grew on its own as a reader who scrolled away. The reasoning
block is
deliberately NOT markdown; it is plain muted text, because reasoning is not
authored as markup. The avatar is the agent's bracket body with the animated eye,
`[ ● ]`, drawn in the head row of the NEWEST reply (`[ ● ] VAF · HH:MM`);
older replies drop it, and there is no fixed avatar chrome anywhere else. The
eye animates with the agent's state (blink when idle, pulse when thinking,
orbiting satellite when a tool runs, ring on success) and stays white in every
theme. The previous lanes remain available:

| Lane | How to get it | What it is |
|------|---------------|------------|
| `app` (default), attached | `vaf run` while a VAF service runs, or `vaf run --web`, which starts one when none runs | The full-screen terminal app described here, as a client of the service: the service runs the agent ([Attached to the VAF service](#attached-to-the-vaf-service)). |
| `app`, in process | `vaf run` while none runs, or `vaf run --local` | The same app with an agent of its own in the terminal. |
| `modern` | `tui_mode: modern` in the config | The prompt-toolkit lane with the bottom toolbar. |
| `classic` | `vaf run --classic` | The plain text prompt. |

The `tui_mode` config key picks the default lane; the `--classic` flag
overrides it per invocation (see
[CONFIG_SCHEMA.md](../setup/CONFIG_SCHEMA.md)).

### Which way a start takes

`_run_app` in `vaf/cli/cmd/run.py` decides, first match wins:

| Typed or set | What starts |
|---|---|
| `--attach` or `--web` with `--local` or `--classic` | nothing: one sentence, exit 1 |
| `--web` | VAF is started when none runs, then as in the last row, whatever `tui_mode` says ([below](#starting-vaf-from-the-terminal-vaf-run---web)) |
| `--attach` | attached, or one sentence and exit 1 |
| `--classic`, `tui_mode` `modern` or `classic` | that interface, with an agent of its own |
| `--local` | the app with an agent of its own |
| no terminal on stdin (a script, a pipe, a unit) | the app with an agent of its own; no service is looked for and nothing is said |
| no VAF service found | the app with an agent of its own; nothing is said |
| otherwise | attached; when that cannot work, the app with an agent of its own, and why |

"A terminal on stdin" is the door's own rule (`gate.is_interactive`). A caller with a terminal and
nobody at it passes the door with `VAF_SKIP_PASSWORD_GATE=1` and then attaches like a person.

What a start has to tell the person stands in the transcript, below the opened conversation
(`start_notes` on both bridges): a line printed before the app is behind its screen until the
terminal is quit. An attached start says that it is attached and how to run the agent in the
terminal, `--local` beside a running service says what a second agent costs (and that `vaf run`
uses the service, unless it belongs to another account or data folder), `-v` while attached
says where the service's log is. The update line follows, and last what the bridge itself has to
say (a folder the agent cannot work in, a service older than the terminal, what came along for the
machine owner from before their account). A chat asked for with
`--session` that the store does not hold opens a new one and is named there; with `--attach` the
service is asked for it instead, which ends the start when it does not open.

### Starting VAF from the terminal: `vaf run --web`

`_WebStart` in `vaf/cli/cmd/run.py`. The flag starts VAF when none runs and is `vaf run` from there
on, so there is one way into the app and the terminal has no web server of its own. The order is
fixed: look for a service, check who holds its port, ask for the password, start, wait, attach. The
service is started the way `vaf start` does it (headless; in server mode its systemd unit), so it
needs no display and works over SSH.

| Situation | What happens |
|---|---|
| VAF runs | attached; the transcript names the web interface's address |
| none runs | VAF is started and attached to; the transcript says so, and the terminal's last line that it keeps running, and where |
| wrong password, Ctrl+C at the password, or a command VAF started for the agent | nothing is started, exit 1 |
| something else holds port 8002, or a recorded VAF process does not answer | nothing is started; the app with an agent of its own, and why |
| VAF does not come up, or the sign-in to it fails | the app with an agent of its own, and why (VAF ended, with the log's place; VAF is still starting; under systemd, that it did not answer in time; or the sign-in's reason, with the address when VAF serves it) |
| with `--attach` | the same, but one sentence and exit 1 instead of an agent of its own |
| no terminal on stdin | VAF is found or started, the address is printed, exit 0; no chat and no agent. A message is refused: `vaf prompt` is for scripts |
| the full-screen app cannot load | the previous interface, as without the flag; nothing is started |

The started VAF keeps running after the terminal quits, because browsers, the Veyllo App,
messengers or a second terminal may use it by then; `vaf stop` ends it. No browser is opened. The
address is this machine's own; over SSH, `vaf server status` has the one for the network.
`web_ui_enabled` does not matter here: it decides about the tray's window. NAMED BOUNDARY: where the
account store takes longer than about 40 s to come up (the first download of the Docker images),
the terminal runs its own agent beside the service it just started, as `vaf run` does right after
`vaf start`. Guard: `tests/test_run_web_service.py`.

`restart` starts the same command line again; a first message in it was sent before and is not
sent a second time (`RESTARTED_ENV` in `vaf/cli/reexec.py`). Attached, it comes back to the chat on
screen, in place of the command line's `--session`; with an agent of its own it opens a new chat, or
the one `--session` names.

The bottom row carries the key hints on the left and the live context usage on
the right, and the two do not fit together below roughly 120 columns. Rather
than let the row clip mid-label, the strip does the arithmetic itself: the
context bar drops its token counts first, then its caption and half its cells,
and only when that is not enough do whole hint pairs drop from the right. What
is shown is always shown whole. While the figures of the chat on screen are not
known, the bar is empty and has no number.

## Architecture: a client over the framework seams

The app is a client in one of two ways. While the VAF service runs, it owns no agent and is
a client of the service's versioned `/ws`
([Attached to the VAF service](#attached-to-the-vaf-service)). With an agent of its own (no
service runs, or `--local`) it is an in-process client of the same seams the web UI uses,
described in this section.
Either way there is no second turn implementation:

- **Module map** (`vaf/cli/tui_app/`): `theme_bridge.py` converts the vaf theme
  catalog (`vaf.cli.themes.THEMES`, single source of truth) into Textual
  themes - the default theme is monochrome, a black-to-white ramp so the chrome
  never competes with the content, with only the three semantic colours
  (success, warning, error) kept as desaturated hues because telling a gate
  warning from an error is the one job colour still has. Both terminal lanes
  read that catalog, so the look is the same in either. The active theme is the
  `theme` config key - and only the Settings > Theme row writes it. `t` and
  `theme <name>` change the look for THIS SESSION, exactly as the classic
  lane's `theme` command always did: browsing must not choose. (It used to
  persist on every press, and walking the list once therefore ended with the
  LAST catalog entry as the startup default - matrix, which reads as a plain
  green terminal; the next start then looked like the VAF theme was gone. The
  same person hit that twice before this line existed.) A stored theme that no
  longer exists falls back to the default rather than stranding the user.
  That key is also
  what answers *which* theme is current, everywhere: `ThemeManager.current()`
  resolves it on first read and then holds it for the process, so the settings
  marker, the `vaf-settings` menu and the colours on screen cannot disagree.
  `ThemeManager.set_theme()` overrides that cache for one session without
  writing to disk, which is exactly what the classic lane's `theme <name>`
  command does. Every theme in the
  catalog is dark by contract (pinned by a test): the agent's mark and several
  accents are white, so a light background would make them invisible. `widgets.py` holds transcript and chrome widgets; `screens.py` the
  overlays; `agent_bridge.py` the single agent lane; `service_bridge.py` the same bridge
  contract over the service's `/ws`; `local_commands.py` what a terminal
  does itself whoever runs the agent (voice input, `repair`, `undo`, `export`, the sub-agent
  tasks line, the narration listener), which both bridges inherit; `app.py` the assembly and
  `run_tui` entry point. Textual is imported lazily inside the `vaf run`
  dispatch, so every other command keeps the slim import graph.
- **Turns** run through the imported classic function `_process_agent_message`
  (streaming, think-state machine, the web mirror published on the event port,
  session persistence),
  rendered through a small duck surface that maps the classic `dim` style onto
  the think channel. One daemon worker lane serializes turns and drains
  (`chat_step` is not reentrant) - a daemon deliberately, so quitting mid-turn
  never blocks process exit; shutdown cancels a waiting gate through the same
  resolve contract first.
- **Sub-agent results** are drained by the imported `_check_subagent_results`
  (the exactly-once claim lives there, unchanged), on a timer instead of the
  classic notifier thread; the summary turn runs with the classic flags
  (`disable_workflows=True`, `disable_tools=False`).
- **Engine events** arrive over `agent.set_event_sink` (tool_start/tool_end/
  gate_required/gate_decision) and become tool cards and the gate overlay.
- **Narration** (`UI.event`: Router, Context, Memory lines) arrives as `new_log`
  events of the event port (`vaf/core/narration.py`): the app listens with
  `vaf.add_event_listener` for the time it runs and renders each line as an
  event line in the transcript. With app mode on (`UI.set_app_mode`) the
  terminal printer (`vaf.cli.tui._print_narration`) prints nothing, while every
  other listener, the web interface included, still gets the line.
- **The coder's panel, the research panel and the librarian header** are a
  second CLI listener (`vaf/cli/agent_panels.py`), painted from the agents'
  events (`coder_output`, `research_state`, `librarian_state`) and the
  narration, in a plain terminal and a sub-agent window. They stay off in app
  mode, and the printer is silent while a panel draws, so a line shows once, in
  the research panel's log. In app mode the bridge shows the coder's lines and
  its finished files as `Coder` event notes instead. Those notes stay in the
  app: they no longer reach the web chat's step list, as they did while they
  were narration lines. Two other lanes show less than before, too: `vaf
  prompt` shows no coder progress (it used to paint the panel's frames into its
  machine output), and an application's own process gets no `[Coder]` lines in
  an inline workflow's output (it hears `coder_output`). The coder publishes its
  events with or without a chat, so the classic lane (`vaf run --classic`)
  shows its whole panel. The research agent's live view needs a chat, and the
  classic lane binds none: its own research runs show plain step lines, and a
  research window it spawns shows the panel's header and log without the
  section, stage and loop.
- **The confirmation gate**: an agent bound to a chat puts a question that
  needs a person on the framework's store of open questions
  (`vaf.wait_for_confirmation`) and waits up to 300 s. The app shows its gate
  screen from the `gate_required` sink event and answers through
  `vaf.answer_confirmation` with the id of the question that screen shows (a
  word typed on a screen whose question is gone answers nothing); quitting
  answers an open question "cancel". It is the same door the web UI and any
  application use, and the store needs no `[server]` extra, so the app confirms
  on a slim install too. The classic prompt lane (`vaf run --classic`) has no
  chat: it registers its terminal prompt (`vaf/cli/terminal_confirm.py`) as the
  agent's responder (`set_confirmation_responder`). Named boundary: the modern
  prompt lane binds a chat and nobody answers there, so a gated
  call waits its 300 s and is cancelled; a terminal prompt under
  `prompt_toolkit`'s `patch_stdout` is a change of its own. The modal offers
  what the gate keeps: "always (tool)" instead of "always (tool + this folder)"
  when the event's `always_trusts_folder` is false,
  and only "allow once" and "cancel" when `offer_standing` is false (the other
  keys do nothing there). The plain terminal prompt lists the same choices.
  The window keeps the chat and the id of the question it shows, and an answer names
  those (`GateScreen.question`). A second question gets a window above the first one, so
  none is swallowed. A question decided elsewhere closes its own window and no other.
  Only a key pressed in the window answers, and only once the window has stood there for
  about a second without a key while the app kept up (`QuestionScreen._beat`): a person who was
  typing a message when it opened has not read it, and a held key repeats sooner than that.
  Until then the row with the keys is dim, and a key pressed too early says so until the row is
  bright. What counts is when the key was pressed, not when the app got to it. A busy app starts
  the second anew ten times at most, so a slow machine cannot refuse every key for good. Quitting
  (Ctrl+Q) works at any time. A key and a decision from elsewhere in the same moment: the
  decision holds, and the key is not sent.

### Idle cost: only the cells that change are drawn

In Textual a content update lays the screen out by default, and a layout pass
is a reflow of the WHOLE screen: the compositor walks every mounted widget and
builds a new map. A transcript of 50 exchanges is about 1,000 widgets, 200
exchanges about 4,000. The idle animations therefore repaint with two rules
(`widgets.py`):

- A frame that equals the one on screen is not drawn again. The agent's dot
  ticks ten times a second, but an idle eye only moves at a blink or a drift
  step, seconds apart; the tasks line skips the identical board its poll
  repeats every 1.5 s.
- A cell whose size cannot change repaints only its own cells
  (`update(..., layout=False)`): the dot (`width: 5; height: 1`), the top
  bar's left cell (`1fr` in a one-row bar), a running tool card's spinner
  cell and the tasks line (`height: 1`). The cells that are `width: auto` (the
  top bar's model chip, a tool card's status) keep the layout update and are
  drawn only when their text changes.

The top bar's pulse runs only while the agent works, the same pause and resume
the dot uses; session name, model chip and mic each have a watcher, so a change
is on screen at once without a running timer. The state word (ready, working,
stopping, disconnected) stays visible on a narrow terminal: when the row cannot
hold both halves, the model chip and the mic mark give way, and a session name
that still does not fit is cut with an ellipsis (`TopBar._fit`, re-read on every
resize). Measured headless with a fake
agent, main-thread CPU in a 10 s idle window: 50 exchanges 53 % before, 1 %
after (15 reflows a second before, none after); 200 exchanges 84 % before,
0.5 % after; while the agent thinks without streaming, 50 exchanges 48 % before,
7 % after. `tests/test_tui_idle_repaint.py` pins it by counting how often the
transcript is arranged while the dot and the spinner tick.

### Control characters never reach the terminal

Most of what the transcript and the overlays show was written by somebody else: a room
peer, the Veyllo App, a mail or messenger contact, a sub-agent's result, and the model,
whose output a web page or a mail can steer. Textual removes only BEL, BS, VT, FF and CR
from what it prints, so an ESC or a C1 byte in such text went to the terminal as a command:
measured before this existed, a window-title sequence, a screen clear, an OSC 8 link, an
OSC 52 clipboard write, the C1 forms of CSI and OSC, NUL, DEL and U+202E reached the
output of every transcript widget.

Every line of the app now passes one line filter (`TerminalTextFilter` in `app.py`,
installed through `VafApp.get_line_filters`). It sits at the sink rather than at the
widgets because the app has more than 110 places that put text on screen (`Static(` 73
times, `.update(` 23, `notify(` 20); Textual applies the filter to every strip of every
widget, toast and overlay, so the next widget is covered too. The definition is the
framework's, `vaf.terminal_text` (`vaf/core/terminal_text.py`):

- A complete escape sequence goes as a whole: a CSI (colours, cursor moves, a screen
  clear), a string sequence ended by BEL or ST (a title, OSC 8, OSC 52), and every other
  escape sequence (ESC c, a terminal reset). A tool's coloured output therefore reads as its
  text, without `[31m` fragments. A string sequence is sought only up to 2048 characters
  and never across a newline, so an unterminated one cannot swallow the text after it.
- Then every remaining C0 character except newline and tab, DEL, every C1 character, the
  twelve bidirectional controls and any lone surrogate. A malformed sequence therefore loses
  its control characters and shows the rest as text. Textual itself drops the BEL that ends
  a title sequence before the filter sees the line, so in the app such a title shows its
  body (`0;...`) as text; it no longer reaches the terminal as a command.
- A style's link target that holds such a character loses the link: Textual writes the
  target raw into its OSC 8 sequence, so a target with an ESC or a BEL in it could reset the
  terminal or write the clipboard. A sequence is matched on the line's joined text, so it
  goes whole even where styles split it into several segments, and the width it took comes
  back as spaces at the end of that run, so a line keeps the width Textual laid it out with.
- Zero-width and other format characters (U+200B, the joiners, U+2060, U+FEFF) stay: they
  drive no terminal, and ZWJ is part of emoji and of Persian and Indic text.

The classic and modern lanes print through `TerminalConsole`, a Rich console that cleans
every line it renders, link targets included, and a string printed with markup off already
before Rich lays it out. A string printed with markup ON goes to Rich's markup parser
unchanged: cleaning it first would rebuild a tag that `rich.markup.escape` left alone
because a control character stood in it (`[` NUL `link=...]`). Every Rich console in VAF is
one (pinned by an AST scan in `tests/test_terminal_text.py`, which also refuses importing
`Console` from Rich anywhere else). Rich's own colours, cursor moves and clears pass, since
they come from styles and control segments rather than from text.

Named boundaries: `vaf env exec` and `vaf env logs` print a container program's standard
output byte for byte, as `docker exec` and `docker logs` do, because removing its control
characters would break that program's colours and progress bars.

### Brackets in text from others show as written

Rich reads `[...]` as markup, so a reply's `arr[i]` lost its `[i]`, a lone `[/link]` raised
a markup error that stopped the answer, and `[link=https://...]label[/link]` became a link
whose address nobody saw. The classic and modern lanes now print the reply stream with
markup off; the narration lines, the sub-agent result panels, a user's message box and the
`/context` and `/session` panels escape the text of others where it enters their markup
(`escape_markup`, `vaf/core/terminal_text.py`). `TerminalConsole` shows a markup string
that does not parse as text, prints emoji codes such as `:CD:` as text, and keeps a markup
link only when it is a local `file:` link whose label is the absolute path it opens, shown
as it is (no part of it concealed, reversed or on a background colour of its own), which
is how VAF writes its own links (`file_link`); any other, a link to another host or a
network share included, keeps its label and loses the link. A coder link the model repeats
in its reply therefore shows as written in the stream (`[link=file:///...]/path[/link]`),
as it already did in the full-screen app, whose transcript renders Markdown. The app's
toasts show their message as text too: `VafApp.notify` passes `markup=False` whatever the
caller asked for. The named boundaries (`Panel` titles, the long tail of VAF's own values
in markup) are listed in
[USER_ISOLATION.md](../security/USER_ISOLATION.md#text-from-others-on-a-terminal).

The copy of a turn that the prompt interface and the full-screen app store in the chat and
show in the browser (`_reply_web_copy` in `vaf/cli/cmd/run.py`) keeps the reply as written
too: `arr[i]`, a Markdown link, a task list's `[x]`, a route such as `app/[id]/page.tsx` and
status lines such as `[Generation stopped by user]` reach the live chat in the browser and
the saved chat unchanged, where the browser renders them as it renders a web chat's reply. Only a file link
VAF wrote (`file_link`) appears there as the path it opens (`own_links_as_labels` in
`vaf/core/terminal_text.py`), the same rule a web chat's own reply, the messenger replies and
the Veyllo App follow; any other link stays as written, its address visible. A chat reloaded
in the browser shows that copy unchanged too: the web server's transcript projection
(`_stored_reply_text` in `vaf/harness/web_server.py`) keeps every bracket of a stored reply. Before,
this copy deleted every `[...]` group and turned a bracket holding "dim" into hidden
reasoning; chats saved before the change keep what they lost, because the file does not
hold the deleted text. Reasoning is folded only where the model marked it: the engine
streams a model's reasoning channel as `<think>`, and a model's own `<think>` tags pass
through; plain text stays the reply, in any language, as it does in a web chat. Named boundary: the
full-screen app's transcript replay (`_transcript_entries` in
`vaf/cli/tui_app/agent_bridge.py`) and `/export` show a stored reply exactly as stored and
never cleaned it; replies are stored without VAF's `[ASYNC_ACK]` status tag
(`returned_turn_copy` in `vaf/core/session.py`), and only a chat saved before that still shows
the tag there. A model reads such a chat without it: the full-screen app's chat switch and the
prompt interface's `/session <id>` switch put a stored chat back into the agent's history
through the engine's replay (`load_session_context`), which reads each message through
`model_text`.

The prompt interface keeps one chat for what you type (`_terminal_chat` in
`vaf/cli/cmd/run.py`): the chat the run opened (`vaf run --session <id>`, or the new chat it
starts with) until `/session <id>` switches to another (with the slash: in the prompt
interface a bare `session <id>` is a message). Every typed or spoken turn binds the
agent and the saved chat to that one chat. A chat whose file is gone is created again under its
id. A chat that cannot be read is not replaced: the terminal says so, runs no message, saves
nothing into it (`quit` and Ctrl+C leave the file as it is, `/export` has nothing to export),
and still runs every command, so `/session <id>` switches away and `quit` ends the session.

## Attached to the VAF service

While VAF runs as a service (`vaf start` or `vaf tray`), `vaf run` opens the app without loading
a second agent or model in the terminal, or even the engine's code
(`tests/test_attached_start_imports.py`). The service runs the
turn; the app shows it. The start banner says so in a row of its own (`mode  attached to the
VAF service`); its model row is what the shared configuration names.

**What runs where.** The service owns the agent, the model, the task queue, the sub-agent
results (its runner delivers them, never the terminal), the timer and background-command
turns, the Docker services and the at-rest migration. The terminal boots none of them: no
agent, no model load, no queue sweep, no wake runner, no heartbeat, no listening socket. The
open connection is what counts as a client for the tray. The app talks to the service
through `ServiceBridge` (`vaf/cli/tui_app/service_bridge.py`), which keeps the app's bridge
contract and speaks the service's versioned `/ws` (`vaf/harness/ws_client.py`, the protocol
of [WEBUI_WEBSOCKET_FLOW.md](../web-ui/WEBUI_WEBSOCKET_FLOW.md#message-types)) on this
machine's own address of the server (port 8001, or the plain internal port 8005 while TLS is
on).

**When it cannot attach.** Every reason is one sentence (`AttachRefused`). The default shows it
in the transcript with "The agent runs in this terminal instead." and starts the app with an
agent of its own; `--attach` prints it and ends with exit code 1, and never starts an agent. A
start the person stopped (Ctrl+C, a closed window), or whom the door refused, ends with exit code
1 either way. The password is asked once: the door stays open for the process.

| Why | Said after at most |
|---|---|
| No service runs (`vaf.core.instance.find_service`, the tray's singleton port); only `--attach` says it | at once |
| Another program, or a VAF of another account of this computer, holds port 8002 | half a second |
| `websockets` (the `server` extra) is not installed | at once |
| The running service belongs to another account (seen by root's terminal; everybody else cannot see such a service), or its owner cannot be read (on Windows, one started with administrator rights) | at once |
| The service does not use this terminal's data folder (another home folder), or its record there (`instance.json`) is gone, which `vaf restart` writes again; the sentence says so | once it serves |
| The service has just started and does not serve yet | 40 s after its start |
| The service runs, and its process does not hold the web server's port | 3 s |
| The service ended while it was waited for | at once |
| No active account of the local admin, or its record was changed | at once |
| The account store cannot be reached | 1 s; for a service that has just started, 40 s after its start |
| The account store accepts and stays silent | 30 s, then up to 10 s for the sign-in's end |
| The service refuses the sign-in, stays silent, or speaks another protocol version | 10 s |
| The chat asked for cannot be opened (not this account's, gone, unreadable) | at once; 10 s with a service that was not restarted after an update |
| Something unforeseen (a missing package); the details are in the crash log | at once |

**Waiting for the service.** A VAF that was started a moment ago needs seconds until it holds its
singleton port and then until its web server opens, which first waits up to 25 s for the database.
`instance.await_service` waits for the first while a tray process of this account younger than
40 s runs, at most 40 s in all, and not when something else holds the port.
`instance.wait_until_serving` waits for the second. The terminal says once "The VAF service is
starting; waiting for it ...". While the service is that young, an account store that refuses is
asked again every second. Each wait counts on a clock of its own, so a changed time of day does not
make it longer. Named boundary: without a service, every start of the app at a terminal reads the
start time of every process once (about 35 ms on a Linux machine with 560 processes; Windows and
macOS are not measured).

**Whose port.** Before the terminal makes its token, and again right before it connects, the
service's own process must be the one listening on the port (`wait_until_serving` reads that
process's sockets). A port that answers says nothing about who answers. The process must run as the
terminal's own user, since root's terminal can see every user's service, and its record must stand
in the terminal's data folder: a terminal with another home folder has other keys, so a sign-in of
it could not work. A server whose VAF runs as root is used by root's terminal. The last look comes
when the port has answered and before one byte is sent, so a program that took the port in between
gets a connection and no token. Named boundary: a service that closes its port and opens it again
within that moment, with another program on it in between, passes both looks.

**The sign-in.** The service's `/ws` wants a token from this machine too. After the terminal
door (`require_admin_password`, which refuses a command VAF started for the agent before
anything else) and the look at the port, the terminal mints one for the local admin's account
(`vaf.auth.sessions.mint_terminal_token`): 12 hours, valid only from this machine (the
`this_machine` claim), listed as "Terminal app" under Settings, Account and in
`vaf users sessions`, where it can be ended like any session. The terminal keeps it in memory
only and sends it to the service as the `vaf_token` cookie, never in an address. Quitting
ends it, and so do a refused connection, an error after the mint, closing the terminal window
(SIGHUP) and SIGTERM or SIGINT from outside.

**Signals while attached** (`exit_on_signals` in `service_bridge.py`, installed by `vaf run`
before it looks for the service, so `vaf run`'s own Ctrl+C handler, whose sweep of
empty chats would reach every account's chats in the service's store, is never the one a
signal meets; an app with an agent of its own starts after it and has that handler). Before the
token is minted (the checks, the password door, the wait for the service) a signal ends the
start: nothing has to end yet. From the mint on, the handler never raises: it records the
signal, and with the app running it asks the app to exit. The code that owns the token ends
it at its next step (after the mint, after the connection, while it waits for the chat, in
the teardown), so no signal can land between two statements of the token's lifecycle, also
not a second one during its end. Two paths end a token: its owner (the start's failure, the
quit), and the worker that minted it for nobody (the account store answered after the start
stopped waiting, 30 seconds), which ends it in its own thread. On its way out the lane waits
up to 10 seconds in all for the store's work, counted from the teardown's first step and
shared by the token's end and the wait after it, with its handlers still in force; it says
"Ending this terminal's sign-in ..." once when it has to wait, and when the store has not
answered by then, or refuses at once because an update is running, that the sign-in stays listed
under Settings, Account until it expires and can be ended there. A terminal killed outright (SIGKILL) leaves the token listed too.

How long a Ctrl+C can take to act while attached, at most: during the mint, until the
account store answers or 30 seconds (the terminal says "Stopping as soon as the sign-in has
finished ..." at once); during the connection, 10 seconds (the connection's own limit,
handshake included); during the wait for the chat, a quarter of a second, or one second when
a new chat was already asked for (its answer names it, so the start removes it again; a
service that answers later than that leaves that empty chat behind, named boundary); on the
way out, the 10 seconds above, which also hold the connection's close (at most 2 seconds of
them). The service refuses a sign-in at the handshake (HTTP 403), which the terminal reports
in one sentence.

Named boundary, Windows: there is no SIGHUP, and a console window that is closed ends the
process without a handler, so the token stays listed until it expires.

**The chat.** `--session <id>` opens that chat (its newest `REPLAY_CAP` messages under the
start banner, as in-process; the terminal says "Opening chat <id> ..." while it waits. The
service says at once when it cannot open the chat; one that was not restarted after an update may
say nothing, and the terminal gives up after 10 seconds); a chat that cannot be opened is one of
the reasons above. Without
`--session` the service creates a new chat. The chat the service opens on its own at connect
(`autoLoad`) is never the one shown. A new chat the terminal created and nobody wrote in is
removed when the terminal leaves it or quits, by the service's own rule (it removes only an
untouched chat). One chat switch at a time: a second switch while one is open is refused with
a note, and so is a message typed then, which goes back into the input box (or, when the
person typed into the box again meanwhile, is said not to have been sent). A switch the
service does not answer ends after 10 seconds with a note. The service's answers name no
request, but it handles one connection's frames in order, so each answer is matched to the
switch it belongs to: a chat loaded by its id, a new chat by being empty and in none of the
lists known when it was asked for. A late answer to a switch whose wait ran out is therefore
never taken for a later new chat (an empty chat opened late was once taken for one, and marked
for removal as untouched).

A confirmation belongs to its chat: when another chat opens, the window closes without an answer
and a line names the chat the question waits in. It comes back when that chat is opened again, as
long as its turn waits (up to 5 minutes, then the call is cancelled).

The chat on screen is always the one the service sends this terminal: a chat opened, a new chat
and a message each move the service, and every `history_update` says where it is. When nothing
newer was asked for and no message was sent since, a chat that opened late is shown with a note
saying its title. After a message it is not shown any more, because the message took the service
back to the chat it was written in; a new chat that opened that late is removed again if it is
untouched. Once the service sent another chat than the one on screen and no switch is open, the
terminal asks for the chat on screen again, once and without a note: that brings the service
back when the switch after a late answer opened nothing, and shows which waiting messages were
dropped while the service was on the other chat. Named boundaries: when the
chat on screen can no longer be loaded (deleted elsewhere, unreadable), that request opens
nothing and the service may stay on the other chat until the next switch or message; a message
still goes to the chat on screen and takes the service there. A refusal names no chat, so one
that comes after its wait ran out is said of the next load; that chat still opens when its
answer comes. An unused empty chat can stay in the list.

A message goes only to the chat on screen:
when the terminal has moved to another chat the screen does not show yet (a late answer), the
message is not sent and comes back. One rename at a time, reported once the service's chat
list shows the new name. A chat that cannot be opened ends its wait at once, with a note that says
why and that the current chat stays. A refusal (`access_denied`, and for a chat load also
`not_found` and `failed`) names the client type it answers (`command`): it goes to the oldest request of that kind still unanswered (a chat load, a
rename, a delete, a message, a stop), so a refused message ends that message's turn while a
load still waits, and a refused confirmation answer says so. A service started before that
field (one not restarted after an update) sends no `command`; its refusal goes to the oldest
chat load, rename, delete or stop still unanswered, and to a message only when none of those
waits. A load whose wait ran out drops out of that count: the service answers a load at once,
also with a refusal, so a load it never answered was a chat that an older service could not load.
Named boundary:
a service slower than the 10-second wait that then refuses that load gives the refusal to the
next request.

**The folder.** The agent works in the folder the terminal was started in, as in process:
relative paths, commands, the coder (also in a process of its own), the project's
`VAF.md` and the folder "always" trusts. The service runs in a folder of its own, so the terminal
sends the folder with every message (`workFolder`) and the service binds it for that turn
(`vaf/core/work_folder.py`). Any existing folder the account may write in counts, the home
directory included; the coder and the project tools still say themselves what may be a project.
A folder that cannot be used is said once at the start, in the transcript, with what to do (give
full paths, or start the terminal in another folder). One that is gone when a message's turn
starts is said there too. The agent is told either way, so it asks for full paths instead of
reading a relative one in the service's folder. A command started in the background keeps the
folder: the turn that reports its end goes on there, after the folder was judged again.

`@path` gives the agent the file's text, as in process. The terminal reads the file, in its own
folder, and sends the text beside the message (`atFiles`), so the chat, its goal, the memory
search and the suggestions keep the line as it was typed (`vaf/core/at_files.py`, the one home of the
expansion for every terminal lane). Files that would make a message of more than 16 million
characters are not sent, and the message comes back into the input box.

Named boundaries: a turn VAF starts itself (the summary of a sub-agent, a timer, a draft that was
sent) and an answer regenerated in the browser do not work in the terminal's folder, only with
the chat's own project, and a regenerated answer has no `@path` files. A relative path for
`write_file`, `download_file`, `analyze_image` or a transfer lands in the chat's workspace, as
in process. A service started before this (updated, not restarted) takes neither field: the
file's text then goes into the message itself, no folder is sent, and the terminal says once
that the agent works in the service's folder until `vaf restart`.

**What works.** Typed messages (with their folder and `@path` files, above), the streamed reply
with the reasoning block, one bubble per generation round, the tool cards, the confirmation
gate with the same choices (it names the folder "always" would trust, which for a question of
a browser's turn is not this terminal's; its answer names the question's chat and id, and a
question that is no longer open says so), the narration lines, the context gauge, the sessions panel and
`/session` (list, open, new, rename, delete; the chat on screen cannot be deleted),
standalone messages and wake cards. A round's text arrives whole in every frame; the app is
fed what it adds, and a frame that does not extend what was shown feeds nothing, so text
already on screen is never taken back. When the turn ends, the part of its final text that
goes past what was shown is added (a stream of reasoning only, a round whose last frame did
not extend what was shown); a final text that differs from what was shown, rather than
extending it, is not fed again. The engine's retraction before a retry removes nothing here:
the retry's text starts a bubble of its own below. A second message while a turn runs is
queued by the service, as in the browser. After a turn that used tools the avatar shows its ring for
a moment, as in process, unless the turn was stopped or failed. Named boundary: no frame tells of a
stop pressed elsewhere, so the ring also follows such a reply when the stop hit no running tool.

**The gauge.** Its figures belong to the chat on screen. When another chat or a new one opens, the
bar is empty until the service sends that chat's own (`context_status`), at the latest with the
chat's next reply.

`/context` draws the same figures as a line in the chat, with the messages, the files touched, the
errors and the goal the agent noted. They are always those of the chat on screen; before the first
ones it says "No figures for this chat yet. They come once the agent has read it." A service from before it sent the
goal and the counts gets the line without them.

**`/restore`** gives the agent the whole stored chat of the chat on screen again, after its context was
shortened or, in a terminal that runs its own agent, after `/clear`. It says "The agent has the whole
stored chat again. What does not fit its context is shortened again." Nothing in the stored chat
changes, and it reads this chat only. A chat keeps what you typed, not the text of the files you
named with `@`, so that text does not come back; the chat of a terminal that runs its own agent holds
no tool results either (the service stores them, or a short note of them once the context was full).
When attached, the goal the agent noted and its summary of older messages are read from the stored
chat too. While a reply is being written it is refused when attached; a
terminal that runs its own agent does it after the reply. Given while another chat is opening, it
says "Another chat opened before the restore went out; nothing was changed." With a service that does not know the
request it says "The running VAF service is too old for this. Restart VAF.", and with one that does
not answer within ten seconds, or a connection lost meanwhile, "The VAF service did not answer. Try
`restore` again." An answer that comes after that is not taken for the next request's.

**A chat whose reply is being written.** Opening it shows the question and what the agent has done so
far, its text and its tool cards, and the rest follows below; a reply that has written nothing yet
shows as running too, and esc stops it. A turn of a timer or a messenger has no question on record.
Messages that wait behind the reply come after what it has done so far, with a line that says they are
answered later. When a stop, from here or elsewhere, drops one of them, the terminal says that once
too ("Which turn is whose" below). The service sends all this as one `live_replay` behind the chat,
and the terminal draws each part of it only when it is not on the screen yet. An answer the
chat stores shows once, also after a lost connection; named boundary: a message of VAF's own (the
summary of a sub-agent) can then show twice, or be missing until the chat is opened again, and when it
runs behind a question whose reply was empty, the bar says "thinking" until the next message runs. Of a long reply it
draws the newest 40 steps and says how many it left out, and it says so when a part is missing
because the service's record holds 64 KB of a text. The views of a sub-agent and of a workflow,
which the replay can also hold, have no place in the terminal. Named boundary: a turn nobody asked
for in this chat (a timer's, a messenger's, a sub-agent's summary) shows as running with its first
word or step, because before that the service does not tell it from work that ends without a word
(a stopped sub-agent's result is taken in without a summary).

**Jobs of the service.** While the service sets up vLLM or migrates the memory database
(`maintenance_progress`), the terminal shows one notice at the start and one at the end, also when
the job began before the terminal connected (`get_maintenance_status`). A job that ended while the
terminal was not connected is said to be no longer running, not how it went: the service does not
tell that afterwards.

**Provider, model and settings.** The picker (`c`, `/model`, AI Provider and API Model in
Settings) works as in process, and the running service uses the choice from the next message on.
The terminal makes the switch itself with the one switch of every terminal
(`provider_switch.switch_provider`: the key check, then the write) and then sends the written
values to the service as `save_config`, never a key: the service reads the key from the shared
store when its agents reload. A typed key is checked before it is stored, which the terminal says,
so the service never works with a key the provider rejected; a reply that starts during that check
stops the switch before anything but the key is written. The confirmation
comes after the service's answer. When the service refuses it, or does not answer within 10
seconds, the terminal says that the choice is saved and that `vaf restart` applies it. While a
reply is being written in the chat on screen, or in another chat this terminal sent a message in,
a switch is refused with a sentence, and so is a second switch while one runs.

A switch to `local` keeps the engine in use, and the service loads the model, not the terminal.
When the model is not on this machine (`backend.missing_local_model`), the terminal asks first,
because the service then downloads several GB; "no" changes nothing. That download gives one line
at its start and one at its end; the browser shows its progress and can cancel it.

**The local engine, its model and GPU memory** are switched from the same rows as in process: the
picker, and Engine and Select Active Model in Settings. What those menus show is the service's, so
it is asked for in the background and the menu says "loading ..." until it is there; an answer for
a menu that was left is dropped, and when there is none the row says why. The terminal asks the
route the web interface uses, `/api/system/local-engine`
([VLLM_ENGINE.md](../llm/VLLM_ENGINE.md)), and sends the token only as the cookie, to this
machine's own address and after the same look at who listens there as before the connection
(`ws_client.service_request`). The switch is a job of the service. The transcript names its steps
and its end, and the job goes on when the terminal quits. When the service is restarted or stays
away for a minute meanwhile, the terminal says that it cannot tell how the switch ended. A pick in
the picker or an engine row also moves an API provider's chat to this machine, once the switch is
done.

Another local model file is the `model` setting, which the service saves. Its engine and its agents
follow a saved model as they do when it is changed in the browser: the model loads right away or
with the next message.

Both switches apply to everyone who uses this VAF, which a line above the rows says, in the model
picker too, and they cut off every reply the local model is writing when they stop its server (after
a download, if there is one). One in a chat this terminal follows refuses the switch,
as for a provider. For any other, of whatever chat or account, automations, thinking runs and
sub-agents on the local model included, the service tells
only how many there are (`running_replies`), and the terminal asks: "2 replies are being written
with the local model. They may be cut off. Switch anyway?". Only `y` switches; Enter answers no
here. An engine switch asks this also when the main chat runs on an API; another model file does not
then, because the running engine stays as it is. When the service cannot count them, the terminal
says so and asks too. A service from before that number is switched without the question.

Named boundaries of that question: a terminal with an agent of its own is not counted, nor is a
browser agent's separate model; a sub-agent that crashed counts until its missing heartbeat is
noticed; a reply that starts between the question and the switch is cut off; and the browser does
not ask. When an installation took so long that a reply is being written in this terminal at its
end, the engine is switched and the provider stays; pick the engine again. With the local network
off, every program on this machine counts as the local admin for this route, as for all others. With
it on, a valid sign-in of a user account is refused, and a program on this machine without a valid
sign-in still counts as the owner ("Localhost Bypass" in
[NETWORK_FEATURES.md](../setup/NETWORK_FEATURES.md)).

**One question before a switch,** in both kinds of terminal: what has to be downloaded first, with
its size where VAF knows it (vLLM itself, a vLLM model that is not on this machine yet), and, when
attached, the replies that would be cut off. A "no" is answered with "Nothing was switched.". The
state behind it is read in the background, so a pick or a provider change made meanwhile replaces
the earlier pick, whose answer then does nothing (`new_pick` in `screens.py`), and a question waits
until another open one is answered. A state without its parts, as a service of another version may
send, is "could not read the local engine's state; try again", in the menus and at a pick.

Settings writes the configuration file the service shares, and the service reads most keys at
every use. Three it keeps a copy of: server persistence, the context limit and the input
language (`SERVICE_HELD_KEYS` in `screens.py`). Those the service writes itself, so they apply at
once; the row and the toast change after its answer, and a change it did not take is said. A new
context limit restarts the local engine, so it waits for the end of a reply like a switch does.
The Web UI switch needs a restart of VAF, as in process.

Named boundaries: a reply that a browser started in a chat that is not on screen is not seen; it
goes on with the provider it began with when the service has one chat worker (the default). A
browser whose Settings were open during the switch shows the old values until they are opened
again. The service's answers name no request, so one it never sent would leave every later
switch and setting "not confirmed" until the terminal is started again; the service has no such
path.

**What the terminal does itself.** Some commands never need the agent, so the attached
terminal runs them in its own process, with the same code as in process (`LocalCommands`,
`vaf/cli/tui_app/local_commands.py`), on this machine's own microphone, folder, containers and
stores:

- Voice input (`l`, `listen`) records and transcribes here; the text is then sent like a
  typed message, or lands in the input box with "review before send" on. While the terminal is
  not connected, the text goes into the input box like a typed message that cannot be sent.
  The microphone is checked at the start, between the password door and the sign-in (once more by
  the agent's own start when the sign-in then fails), while
  the terminal is still plain (only with speech input on). A machine that cannot record, also
  in process, says what is missing before it records: a package with the install command, or
  the microphone. Quitting ends a running recording.
- `repair` checks and repairs the Docker services, also while the terminal is not connected.
- `undo` rolls back the last snapshot of the folder the terminal was started in, which its
  question and its result name: the service's folder is another one. While a reply is being
  written it says so instead, before its question and again when it runs, since the reply may be
  writing there. That counts the chat on screen and every chat this terminal sent a message in, so
  a reply that `clear` left behind too, which is named with its chat. Named boundary: a reply
  started elsewhere in a chat that is not on screen, a sub-agent that works on after its reply has
  ended, and a reply that starts while the files are being rolled back, are not seen. When the
  connection ended while a reply was being written, or its chat was deleted meanwhile (the chat
  list no longer has it) and is no longer on screen, nothing is waited for and the question says
  that the reply may still be writing there. After a reconnect that is said no longer, except when
  the same process answers and the reply was in a chat not on screen, or in one that is gone and
  was replaced by a new chat: then until its end comes, or until that chat is opened and nothing
  runs in it. A chat that was deleted tells neither: its
  warning stays until VAF is restarted, whatever becomes of another reply or of the connection.
  A deleted chat that is still on screen is waited for; open another one to get `undo` back.
  Once the start folder itself was deleted, `undo` says so instead of asking. In a git project the
  note names the commit git went back to, or says that git could not restore everything, with
  git's reason. In a folder without git it says how many files it wrote, and what it does not
  restore it names, up to five files with the reason: "Restored 2 files. Left alone: `a.json` (a
  link).". A stored snapshot whose list is damaged or names something VAF never writes restores
  nothing, and the note says that instead.
- `export <file>` writes the chat that is on screen when the command is given, as the service
  stored it; the note names the whole path. An exchange is stored when its turn ends, so the
  note adds "The reply being written is not in it yet." while one runs, also when it was seen running
  as the command was given and its chat is no longer on screen when the file is written, and a new chat says
  "Nothing to export yet: no message of this chat is stored.". `undo` and `export` run one at a
  time; one that has to wait says so.
- The sub-agent tasks line reads the queue the service writes, for the chat on screen only.
  Reading changes nothing in it: the service delivers the results.

What these report on the way (a microphone that does not open, for example) is narration of
this process, so `run_tui` adds the bridge as listener of the event port here too. The
service's narration arrives as `new_log` frames from another process, and no line shows twice.

`tools` and Settings, "Show All Tools" ask the service for its list (`get_tools`) and show it
with the rows, groups and audiences of the in-process list (`describe_entries` in
`vaf/cli/tool_catalog.py`); a service that does not answer within 10 seconds is said.
`clear` opens a new chat, because an empty context is what a new chat has. Its question and its
note say so, and that the chat before stays in the sessions panel (one nobody wrote in is
removed, as always when it is left). A reply still running goes on in the old chat, which the
note says too. While the terminal is not connected it says that instead of asking. Until the service
has opened the new chat nothing on screen changes, so a switch it does not answer leaves
everything as it was.

**Stopping the reply.** esc on the main screen and `/interrupt` send the service's
`stop_generation` for the chat on screen, and only while a turn runs there: one this terminal
sent, or one it sees streaming there from a browser. With nothing running, `/interrupt` says
"Nothing is running in this chat." and esc says nothing; neither sends anything. The service
stops only a turn that runs, so such a stop would not reach the next message, but it drops
everything queued for the chat, a browser's messages included. A stop goes only to the chat
the screen shows: when the terminal has already moved to another chat the screen does not
show yet, nothing is sent and `/interrupt` says so. While the stop is under way the top bar
says "stopping" instead of "working", also when the same chat is opened again; no note is
drawn inside the reply, because a note seals the bubble on screen and the rest of the round
would open a second one. The service's answer (`generation_stopped`) is an acknowledgement,
not the turn's end: a stop is over once every message this terminal had sent when it was
pressed has ended and no turn of the chat is seen running. A message sent after the stop
reaches the service after the stop was handled, so the service keeps it and it stays counted.
The stopped round's last text (with the stop notice) and its turn end still arrive in the same
bubble; only what the round adds is shown, so nothing appears twice. "Stopped." is said then,
below the closed bubble, with "Your messages sent after it were dropped too." when messages of
this terminal waiting behind the stopped turn went with it, or "Waiting messages were dropped too;
send them again if needed." when a browser's message that the screen calls waiting did, and "Its
sub-agents keep running." when a sub-agent runs (no scope is sent, as with the web Stop). Until
then the chat counts as stopping: a second press sends nothing (`/interrupt` says "Already stopping
the reply." when no reply is open), since a second stop would drop a message sent after the first.
Opening another chat ends what the bar showed for the one left: it shows the chat now on screen.
esc keeps every meaning it already has: it closes the completion menu, a modal screen and the
focused sessions panel, and clears a text selection, and none of those presses stops the reply.

The app with its own agent (`vaf run --local`, or `vaf run` when no service runs) stops a reply with
the same keys and says the same (`AgentBridge.stop_turn`). There the terminal calls the engine's
public `vaf.stop_session` itself, for the reply the agent's lane is writing: a typed message, the
turn of a timer or a finished background command, or the summary of sub-agent results. The reply
ends with "[Generation stopped by user]", also when the stop came before the model wrote anything.
The chat keeps the answer to a typed message or a timer with that ending; it keeps no summary,
stopped or not. A stop during a summary that runs in front of a typed message ends that message too,
before a model is asked.

Messages still waiting when esc is pressed are dropped; the chat does not keep them, the up arrow
brings them back. When no reply is being written and messages only wait behind a command, they are
dropped too, the command goes on, and a note says both that they will not run and how to get them
back. Commands waiting behind the reply (`session`, `context`) still run, and sub-agents go on. A
timer or a background result of this chat that was waiting for its turn is dropped as well, and the
note says so. With nothing running, `/interrupt` says "Nothing is running in this chat." and esc
says nothing. Until the reply has ended a second press changes nothing: esc is silent, and
`/interrupt` says "Already stopping the reply." when no bubble is open.

The next message starts only after the call that stops the reply has returned. The terminal waits
ten seconds for it, and ten more when the call could only be made during that wait. A call that has
not been made by then is not made any more, so a late one never reaches the next reply. What a call
does in memory comes first (it stops the reply, drops the waiting timers and answers an open
question); the sub-agent file, whose lock can keep it waiting, comes last. So a call that hangs on
that file for longer takes nothing of this from the next reply. Named boundary: if it hangs after
it has looked for sub-agents and found none, it can still end one the next reply has started
meanwhile. If its thread gets no processor for ten seconds in front of one of the steps in memory, it
does that step to the next reply, because `vaf.stop_session` names a chat and not a reply. When the call cannot be made at all, the terminal says so, the messages
it would have dropped still run and esc can be pressed again. Named boundaries: a workflow that goes
on after its sub-agent has finished cannot be stopped, here or in the service
(`WorkflowEngine.resume_workflow` asks for no stop), and a local model that is still reading the
prompt stops at its first output.

**Which turn is whose.** The terminal names each message it sends, and the service answers
with the turn the message became (`chat_queued`). "Busy" (the top bar's "working" and the note
"queued, runs after the current turn") means that a message of this terminal has not ended; in a
terminal with its own agent, that a reply is being written or a message waits before it, not that
the terminal starts or polls. Behind a switch, which can take minutes, that terminal says "queued,
runs after the switch". It
ends with its own turn: with that turn's `message_complete`, or with `turn_left_queue`, which
the service sends for every turn that leaves its queue, also one that was dropped before it ran
or that left without an answer. The end of a browser's turn or of a sub-agent's summary ends
none of this terminal's messages. When a Stop pressed elsewhere drops a waiting message, the
bar goes back to "ready" without an esc and the terminal says once "Waiting messages were
dropped by a stop elsewhere; send them again if needed.", below the closed bubble. The same is said
when it drops a browser's message that the screen calls waiting. When such a message is gone after
a lost connection, the terminal says "The messages waiting in this chat will not be answered any
more; send them again if needed.". The service stores a message only with its answer, so a dropped
one is gone from the chat once it is opened again. The state of a turn is read from the frames'
types and ids and from what the terminal sent itself, never from the reply's text, so a reply that
quotes a stop notice changes nothing.

**When the connection ends.** A restart, an update, a lost connection and a laptop that slept look
alike: the terminal connects again by itself, at once, then every second, after a minute every five
seconds, for as long as it takes. A connection that ends within a minute after its chat opened goes
on with that wait. Meanwhile the top bar reads "connecting", the screen stays, and the person can
type; a message sent then goes back into the input box, which is said once per wait, and other
commands that need the service answer "Not connected to the VAF service; this terminal is connecting
again.". Local commands and quitting work in every phase.

| When | What the terminal says |
|---|---|
| It is back within ten seconds | nothing; the top bar goes back to "ready" or "working" |
| After ten seconds | The connection to the VAF service ended. This terminal connects again by itself. You can type; send once it is back. |
| VAF is back and cannot read the chat | VAF is back, but it could not open chat "...". ... This terminal goes on trying. For another chat, quit and run `vaf run`. (Once, in place of the two lines about a VAF that is away) |
| After a minute | VAF is not back yet. ... (`vaf start` starts a VAF that was stopped, and `vaf run --local --session <id>` goes on without it) |
| Connected, after one of these | Connected again. |
| The sign-in was ended, its password changed or its account deactivated | This terminal was signed out. `restart` signs it in again and opens this chat. |
| Its 12 hours are over | This terminal's sign-in lasts 12 hours and is over. `restart` signs it in again and opens this chat. |
| The service speaks another protocol version | VAF was updated and no longer works with this older terminal. `restart` starts the new one and opens this chat. |
| The service greets in a way this terminal does not know | VAF answered in a way this terminal does not understand. `restart` starts it anew and opens this chat. |
| It answers for another account than on the first connection | VAF answered for another account, so this terminal stopped before it sent anything. `restart` signs it in again. |
| VAF was updated and still works with it | VAF was updated. `restart` runs the new version in this terminal too; this chat stays. (once) |

The five ends that name `restart` are final: the top bar reads "disconnected" and nothing is tried
any more. Every try finds the service anew and looks at who listens, as at the start ("Whose port"
above), and sends the token of the start, never a new one: the service judges it again, so a sign-in
that was ended stays ended. Named boundary: one that was ended while VAF was stopped is accepted
when the account store does not answer as VAF starts, until the connection ends. The terminal itself
stops using it a minute before its 12 hours are over, because with the local network on the service
takes an expired token from this machine for the machine's own window.

The chat on screen is then opened again, and the service's answer decides about what was open:

| Found | Shown |
|---|---|
| Nothing new | the screen stays |
| A message of this terminal waits or runs | the reply goes on where the screen stopped; what it did meanwhile comes with the chat |
| The reply was finished meanwhile | the chat is drawn anew from the stored one, so it is there once and whole |
| Others wrote in the chat meanwhile | their exchanges, below; a reply that still runs goes on in a new bubble under them |
| A reply is neither stored nor running (the service stores a message with its answer) | its bubble closes with what was shown, and a line names it: the up arrow brings the message back, and part of it may have been done already when a tool had run. It is never sent again by itself: the agent may have acted on it already |
| The chat is gone | a new one on an empty screen, which is said when there was something on it |

A confirmation's window closes with the connection and comes again when the service still waits for
it. A chat switch in progress ends with its note, a rename is decided by the first chat list of the
new connection, and a delete, a stop and a tool list are no longer waited for. For a message in a
chat that is not on screen the terminal says that it may have been cut off.

After an update the open terminal is the old program over new files, so everything a reconnect and
`restart` need is loaded before the app starts (`_load_for_later`).

Named boundaries: a message still in the old connection when it is judged as cut off may yet run.
The terminal compares the text of a message the service had not answered; one longer than the
service's live record keeps (64 KB), or one that repeats the chat's last question word for word, can
count as cut off although it was answered. What a browser wrote within a second of the last frame
shows when the chat is opened again. A chat whose file is there but cannot be loaded (`failed`) may be
readable again later, so the terminal goes on trying; one that is gone (`not_found`) is replaced by a
new chat. An update that keeps the version number is not noticed.

**Named boundaries:** `halt` has nothing to stop here and says so before anything else ("Nothing
speaks in this terminal while it is attached to the VAF service.", `ServiceBridge.command_refusal`).

`repair` does not see a backup or a
repair started in the browser: the lock that keeps two container jobs apart is per process
(`vaf/core/container_jobs.py`), as for `vaf repair`. From
a service started before refusals named their request, a message refused while a chat load,
a rename, a delete or a stop also waits is taken for that request's refusal (the oldest of
them). A turn a browser starts
in the same chat streams here without the person's message above it until the chat is opened
again. A service started before it answered messages (`chat_queued`) names no turn: until the
first such answer the terminal takes each `message_complete` of the chat for the end of its
oldest message, so there a browser's turn that ends first ends it early. With more than 20
messages waiting in one chat, opening another chat and coming back counts an older one as
ended until its turn shows something (the service keeps the last 20 waiting messages of a
chat). The prompt interfaces (`modern`, `classic`) do not attach: they run an agent of
their own beside the service. Without a terminal on stdin only `--attach` attaches.
The web server is the service's alone: no terminal has one, attached or not.

**What an attached terminal cannot do**, and where it is done instead. `vaf run --local` does most
of it in the terminal:

| Not while attached | Instead |
|---|---|
| Work in the terminal's folder in a turn VAF starts itself (a timer, a sub-agent's summary) | send a message |
| Spoken interim lines while the agent thinks (off by default) | `vaf run --local` |

`/clear` opens a new chat, `/restart` starts only the terminal again (its question says so) and keeps
the chat, and a reply goes on after the terminal quits, which the last lines say when one runs.

**The sub-agent queue at a terminal start.** Both in-process boots (`boot_bridge` and the
prompt interface) sweep the sub-agent queue of other chats' entries
(`cleanup_other_sessions`) only while no VAF service runs
(`_cleanup_stale_subagent_tasks` in `vaf/cli/cmd/run.py`). The queue is shared with the
service, and with the service running those entries are the web chats' live work. Before,
a `vaf run` while the tray ran timed out the web chats' running sub-agent tasks and deleted
their undelivered results. Named boundary: nothing holds the service back between that
answer and the sweep, so a service that starts within those milliseconds and queues work at
once can still lose it.

## Keys and commands

Enter sends, Ctrl+J inserts a newline. Commands come from one shared registry
(`vaf/cli/commands.py`) that every terminal lane reads, so the completer, the
palette, the help screen and the dispatcher can no longer disagree: `help`,
`settings`, `model`, `theme <name>`, `history`, `sessions`, `session <id>`
(plus `session list` and `session current` - the latter prints the FULL id,
which `vaf run --session <id>` needs and the panel can only truncate),
`tools`, `context`, `clear`, `undo`, `restore`, `export <file>` (markdown, or
json by extension; no argument is a usage line, never a surprise file),
`room <id>` (an agent room as a group chat; bare it lists the rooms this
machine has joined), `listen`, `halt`, `interrupt` (stop the reply being written; esc does
the same, see "Stopping the reply" above), `restart`, `repair` (check the Docker
services and put a broken one back, on its own thread so a container engine
that takes minutes never holds the agent lane), `exit` - each with its classic aliases (`s`,
`c`, `t`, `h`, `l`, `?`, `q`, `stop`/`quiet`/`stfu`, `reload`/`r`). They work
typed alone or with a slash, and arguments keep their case, so
`session AbC123` and `theme dark` do what they say.

A word from that list is never sent to the model, and an unknown `/command` is
reported inline with the closest match rather than becoming a message. A
sentence that merely starts with a command word (`clear the table for dinner`)
stays a message: only commands that declare arguments match with any.

Agent rooms also stand at the TOP of the sessions panel, marked and with an unread
count. The order is decided ONCE, in `SessionManager.list_ui`, which both this panel and
the web sidebar consume - that function exists because the two surfaces diverged before,
so a renderer that sorted for itself would repeat the mistake it was written to end.

Picking a room there posts `SessionsPanel.RoomSelected`, never `Selected`. That
distinction is load-bearing rather than tidy: `Selected` means "load this session", and a
room loaded as a session would open something whose save rewrites an entire message list
- the lost update the room store avoids by being write-once files. The row's id is not
one a session loader accepts either, and the loader raises rather than returning empty if
somebody passes one anyway.

`room` paints a READ-ONLY view into the transcript and does not switch to
anything: a room has many writers and no single history to load, so the live
conversation stays where it was. Its bubbles are `PeerMessage`, which takes the
speaker as data because a room has N of them. `UserMessage` and `AgentMessage`
are deliberately NOT rebuilt on top of it - almost every session is two speakers,
and sharing a base would risk that path to save a dozen lines.

Destructive commands (`clear`, `undo`, `restart`, `repair`) ask first, in a modal that
does not block (`ConfirmScreen`); so do deleting a chat (the question says for how many days `vaf session restore` brings it back, or that it is gone for good), installing vLLM, a download that a
switch to `local` or to another vLLM model starts, and a switch that cuts off other replies.
Enter means yes in this window, with one exception: before a switch that cuts off other people's
replies it means no, and the row of keys says so (`enter_yes`). The window takes a key by the rule
of the confirmation window (above, both are a `QuestionScreen`): only once it stood there for about
a second without one. All of these questions but the delete follow an Enter, so a second Enter or
a held one would answer a question nobody has read; and the download question opens a moment
after the pick, when a person may be typing a message. The pause is the same for a question the
person has just asked for: by default a held key repeats for the first time after up to 0.66 s,
so there is nothing to gain below it. "no" waits too, or a typed "n" would take the question
away unseen. In a terminal with its own agent, `clear` mid-turn also DISCARDS the reply still
being written:
its remaining chunks would otherwise mount a fresh bubble into the emptied
transcript, with no visible question above it and a history
`clear_conversation` deletes moments later. The bubble is simply never
mounted (the streaming path is untouched: `feed()` buffers, the flush is a
no-op while unmounted, no interval is armed), and a note says the reply was
discarded. Messages that still wait are answered before the agent's reset runs on
its lane, and the note says that their replies will be discarded; with neither,
no reply is spoken of. Replies are shown again once that reset has run, so also
when esc dropped the waiting messages in between. `halt` runs on
its own thread rather than the agent lane -
the lane is exactly what is busy producing the speech being stopped. Beyond
the explicit command, EVERY submitted input silences running speech before it
is parsed - the classic loop's unconditional barge-in: TTS is asynchronous
and routinely outlives the turn that produced it. That stop is quiet; only
`halt` narrates. `restart` execs only after the app has released the screen.

Ctrl+P (palette), Ctrl+S (sessions), F1 (help) and Ctrl+Q (quit) reach the same
places. Every overlay walks with arrow keys, activates with enter or space, and
closes with esc. On the main screen, esc stops the reply being written (see
"Stopping the reply"); an open completion menu, a focused sessions panel and a
text selection take esc first.

The help overlay is 76 columns wide and narrows with the terminal. Below 60 columns
each command's description moves under its key, indented, because a narrower
description column wraps long descriptions into thin strips and, narrower still, splits
words. Stacking costs rows, so in that form the box drops its title spacing and the six
Keys rows stay beside their keys down to 40 columns: on a 24-row terminal the command
list keeps 11 to 13 lines between 40 and 59 columns, and at least 5 down to 22.

The prompt carries the affordances the classic one had, from the same code:

- **History** on the arrow keys, from `~/.vaf/history` - the SAME file the
  classic lane writes, read through the same parser, so the history does not
  split in two depending on how VAF was started. Up and down only walk it at
  the first and last line, so a multi-line draft still moves its cursor; the
  half-typed draft is put back when you walk past the newest entry.
- **An inline suggestion** from the learned corpus, accepted with Tab or Right.
- **A completion menu** for `/commands` (from the command registry, so it can
  only offer words that route) and `@paths` (folders first, with sizes). While
  it is open, Enter ACCEPTS rather than sends - press it again to send. Esc
  closes the menu and keeps the draft. A candidate that would add nothing is
  not offered, or the menu would swallow the Enter meant to submit.

`@path/to/file` still gives the agent the file's text, as in the classic lane; the chat keeps the
line as typed.

Ctrl+S opens the sessions panel: arrows walk it, enter loads the highlighted
session (through the complete context swap, so tool calls and images survive),
`n` creates a fresh one and switches to it, `r` renames the highlighted row
(a small input modal on top of the panel), `d` deletes it after a confirm -
the session you are IN is refused honestly, switch away first. `/session new`
and `/session rename <name>` do the same from the prompt. The panel shows the
engine's ONE surface list (`SessionManager.list_ui`) - the same filter the
web sidebar uses, so channel and thinking sessions stay in their dashboards
on both surfaces. Renames go through the engine primitive, which writes the
file and nothing else; the file is the name's source of truth, and the app
adopts the on-disk name before its exit save, so a rename made in the web
while the app was open survives the app closing. Esc closes the panel. A
session nobody put anything into is discarded rather than kept - on leaving
it and on quitting - so starting the app and closing it again does not grow
the list. The criterion is the framework's one definition,
`vaf.core.session.is_untouched`: no user or assistant message, no stored
sidebar document, no file in the chat's workspace. The husk sweep
(`SessionManager.cleanup_empty`) and the web delete dialog ask exactly the
same question. It used to be "no message with role `user`", which discarded a
chat holding an automation result or a proactive question simply because
nobody had answered it yet. Reading the list happens off the UI thread. On
the way out, the plain terminal gets the session id and both ways back into
it - the classic lane printed the same thing, minus its blocking "save?"
question, since the app saves unconditionally.

The settings overlay is the `vaf settings` main menu as a stacked arrow menu.
What it can change is decided by where a key is READ, not by how it looks:

- **Written straight to the config** - boolean toggles, the TTS engine, the
  input language, the sub-agent timeout duration, the auto-open tab cap,
  auto-start of the local server. Every one of these is read live at its
  consumption site, so writing it IS the whole job.
- **Written as a PAIR** - the sub-agent provider. It used to be in the list
  above, and that sentence was the defect: `subagent_provider` names the choice
  while `subagent_use_separate_provider` gates it, so writing the name alone is
  silently inert. Both halves go through `config.set_subagent_provider()`, the
  row's marker follows `config.subagent_provider_override()` rather than the
  stored name, and a provider with no API key is refused here exactly as the
  inquirer menu refuses it.
- **Applied to the running agent** - the provider, the API model and the local
  engine, from ONE picker: `c` (or `/model`) and the Settings rows "AI Provider" and
  "API Model" open it. Its rows are `local · llama.cpp` and `local · vLLM` (the GGUF
  and the vLLM model in use), then the API providers, then the current API provider's
  models; the marker sits on the local engine in use or on the API provider, and a name
  longer than the value column ends in an ellipsis. Opened from "API Model", the cursor
  starts on the model in use. Under the `api` inference profile the two local rows are one
  line that says so and how to get a local model back (`vaf profile local`).
  Opening it probes nothing; the vLLM verdict is read when vLLM is picked. The Settings
  rows schedule the picker on the app (`call_later`) instead of pushing it from the
  settings screen they close: Textual hands a pushed screen's answer to the screen that
  was active at the push, and a closed one drops it, which is how a pick there used to
  vanish without a word while `c` worked.
  An API pick goes through the bridge to `vaf.core.provider_switch.switch_provider`,
  the one switch the terminal app, `vaf settings` and `vaf models config provider`
  share: key gate, the write, then the engine's own `reload_all_api_backends`, which
  re-reads the config, rebuilds the backend under a lock and re-attaches the event sink.
  The app never calls `init_chat()` afterwards - that would reset the history to the
  system message and wipe the conversation behind the transcript. When a switch has to
  wait is said below ("When a switch is refused"), and if the running agent kept its
  backend anyway the app says so instead of claiming success. A switch to `local` from an API provider leaves the
  agent with no backend, so the bridge then loads the local model on its lane
  (`reload_local_model`, which keeps the conversation) and says so: with llama.cpp and no
  GGUF set the load first downloads the default model, and the note says that; a load
  that fails names the server's log. When something already serves, it says which engine
  is in use instead. The top bar and the start banner read `local · <GGUF>` under
  llama.cpp and `local · vLLM · <model or automatic>` under vLLM; a long name ends in an
  ellipsis, so the session name stays in the top bar at 80 columns.
  A local engine row runs the chat on that engine: the provider alone moves when the
  engine is already the one in use; another engine is switched first (asking before a
  vLLM install, refused under `api` and where vLLM cannot run), and the provider moves
  to `local` only once that switch is done (`apply_engine(..., make_local=True)`).
  The switch is also refused when the target provider has no API key, and the refusal
  lives in the switch rather than in the overlay because every route reaches it. The
  overlay asks for the key instead of only refusing: picking a provider with no key
  opens a masked field, and `k` on a provider row opens it for one that already has a
  key, which is the only way a wrong or expired key can be replaced. The field's three
  answers are distinct on purpose - a typed key, empty for "keep the stored one", escape
  for "change nothing". A typed key is checked with one real request ("Checking the API key
  ...") before it is stored and the provider moves. A key the provider rejects changes
  nothing: the one stored before stays, and so does the provider; the field is closed by
  then, so the key is typed again. One whose request the provider refuses for a reason
  of its own (a region, a limit) is stored while the provider stays put, and so is one with which
  no request could be made (a proxy address the client cannot use); the note then does not
  blame the key. The check asks for the model the switch leads to. A check that failed for
  another reason (no connection, a rate limit, no credit, an unknown model) says nothing against
  the key: it is stored, the provider moves, and a note says what happened. The check
  runs on the agent lane, never on the UI thread, and the key value never reaches a
  note, an event or the transcript. The Settings main row reads "AI Provider: LOCAL ·
  llama.cpp" (or "· vLLM") on the local provider.
  The "Engine" row opens both engines; with an API provider it starts with the note
  "The main chat runs on <provider>. Picking an engine moves it to this machine.", the
  stored engine reads "selected" rather than "in use", and an engine pick there follows
  the same rule as the picker's local rows. Every settings menu opens with the cursor on
  its first row that can be picked, not on a leading note. The vLLM install question says
  that the main chat then runs on this machine when it moves the chat. With the local
  provider, picking the engine in use again is the switch itself, the re-pick that
  clears a remembered start failure. The vLLM model and GPU memory rows switch the
  engine and leave the chat where it is.
- **Still pointing at `vaf settings`** - the model download (a long
  cancellable network operation mid-app needs a background-work concept the
  TUI does not have yet). The local model LEFT this list: the "Select Active
  Model" submenu lists the selectable `models/*.gguf` (vision projectors are
  filtered out by `backend.is_selectable_model` - they are `.gguf` files too,
  and llama-server dies on one with `unsupported model architecture: 'clip'`)
  with the active file marked, and a pick
  swaps the running agent live through the engine's `reload_local_model` -
  model-aware server swap, parser identity recomputed, conversation kept. The
  swap runs on the agent lane (the new weights block while they load) and
  is refused while a reply is being written; with a cloud provider only the config moves,
  as in the classic menu. (The context limit and the microphone left earlier:
  writing `n_ctx` is what the classic menu does and the row says when it
  applies; the microphone submenu enumerates real devices once per entry
  behind an fd-2 guard. The Automations submenu carries the classic table -
  enabled mark, schedule, next run - one activation flips enabled, and the
  storage folder opens from its own row; reads are cached per entry like the
  microphone list. "Show All Tools" pushes the existing tool catalog on top
  of the settings modal.)

**When a switch is refused,** in a terminal with its own agent. A switch of the provider, the
model or the engine runs on the agent's lane, the one thread that also writes the replies, so it
can never land inside a turn. It is refused, and `/model` does not open the picker, when it would
come later than the person expects (`AgentBridge.command_refusal`):

- a reply is being written, or a sent message waits for its turn: "A reply is being written; switch
  once it has ended (esc stops it).", the sentence of the attached terminal. Over Settings the toast
  leaves out the hint, because esc closes the menu there;
- the terminal is still starting, until the lane has read the session list and the context figures:
  "This terminal is still starting; try again in a moment.";
- another switch waits or runs: "A provider switch is still running." or "A switch of the local
  engine or model is still running.".

Everything else the lane does refuses nothing, the switch comes right after it: the polls for
sub-agent results (every 2.5 seconds) and fired timers (every second), and short commands. The
bridge's `busy` means a reply that runs or a message that waits, in both kinds of terminal; the
lane's own `_busy` is true for all of the above. Named boundary: when a poll finds a sub-agent's
result, it writes a summary or goes on with the paused workflow, and when it finds a fired timer, it
runs that timer's whole turn. A switch given in the moment before waits for that, and a `/clear`
given in it also hides what that poll goes on to write.

## Named boundaries (this round)

- While a reply streams, each 100 ms flush of the reply still lays the screen
  out once, because a growing reply must be laid out, and that pass grows with
  the transcript (measured about 46 ms per reflow at about 1,300 widgets). The
  live transcript has no widget cap; only a replay is capped (`REPLAY_CAP`).
  The idle app does not pay this cost (see "Idle cost" above).
- No terminal has a web server. The heartbeat runs on every interactive lane with
  an agent of its own: it is the only signal the tray has that such a CLI session is
  alive, and without it the tray unloads the local model mid-session.
- A session switch clears the transcript and repaints the loaded conversation (newest
  `REPLAY_CAP` messages, an honest note names what was trimmed and points at
  `/export`), and a resumed session boots with its conversation under the
  start banner instead of an empty screen. Replayed bubbles carry the
  persisted timestamp's HH:MM, not "now", and replayed agent messages are
  STATIC - complete content at construction, no flush ticker, because
  feed/done against a just-scheduled mount races on_mount and would leave
  the 100 ms interval running forever (the avatar-leak class). What still
  blocks the `__CMD__` session commands is only their producer wiring.
- The prompt interface (`tui_mode: modern`, or the fallback when the full-screen
  app cannot load) runs what is typed at it and reads nothing from the task queue,
  so it does not declare itself a wake runner (`task_queue.declare_wake_runner`).
  What would need one is refused there instead of promising a turn that never
  comes: a timer (`set_timer`) and a background start (`host_bash`,
  `sandbox_exec` and `python_sandbox` with `background=true`,
  `processes.background_refusal`). The full-screen app and VAF as a service run
  those turns. Guard: `tests/test_prompt_lane_input.py`.
- The in-process TaskQueue of the full-screen app is consumed once a second, and a fired timer
  or a finished background command arrives as an amber wake card (labelled by its
  wake kind) followed by a real turn. Two producers exist in this process: the
  timer scheduler and the background-command watcher (`vaf/core/processes.py`). The `__CMD__` session commands
  are deliberately not handled - all four of their producers live in the web
  server, which runs in the service's process, so no such task can reach this
  one. That branch lands when a producer for it does.
  A task belonging to a DIFFERENT session is dropped with a note rather than
  swapping the transcript underneath the reader, and it is gone rather than
  deferred: the scheduler removed it from its in-memory store before firing.
- A timer turn whose tool needs a confirmation pushes that screen over whatever
  you are doing. On that screen esc refuses the tool and the turn goes on; a second esc, with
  the screen gone, stops the turn (see "Stopping the reply").
  In the previous prompt interface (`tui_mode` modern) and in `vaf run --classic`,
  `interrupt` can only arrive while nothing runs and says so (never as a
  message to the model), and Ctrl+C during a reply does not stop it either:
  the agent's own SIGINT handler (`Agent.shutdown`) tears the agent down and
  then returns while the turn goes on, or ends the process when it stops a local
  model server. Quitting while an unattended turn runs gives the finalizer a five
  second budget to save the session, which was previously only reachable right
  after you had submitted something yourself.
- Typing while a timer turn is running is allowed and your draft survives; the
  message is queued and a note says so. Pressing enter mid-turn seals the live
  reply and the remainder opens a new bubble below your message - the split is
  explained by that note rather than removed, because removing it would mean
  buffering a live stream around every user mount in this lane.
- The classic lane's speech preloads (Piper check + voice model, the STT
  microphone check with an honest "pyaudio is not installed", the langid
  warmup) run in the BOOT phase now, where the terminal is still plain and
  their output is readable.
- Voice input works: `l` opens the recording overlay, whose meter renders the
  REAL capture state - the framework's `listen()` grew an `on_state` callback
  (data instead of painting; its raw-stdout meter would shred the alternate
  screen) and a cooperative `should_stop`, which is how escape cancels the
  CAPTURE rather than closing a view over a live microphone. The capture runs
  on its own thread ("listening works any time"), and the transcript takes the
  SAME send path a typed message does, so the turn shows your words before the
  answer. With `ux_voice_review` on (Settings, Voice, "review before send")
  the transcript lands in the input box instead: read what the transcription
  heard, fix it, enter sends. The classic lane paints the same meter from
  `on_state` (`vaf.cli.tui.listen_meter`); `listen()` itself paints nothing,
  and the meter writes plain text, never the markup tags it once printed
  literally to a raw fd.
- Boot (model load, warmup) runs in the plain terminal BEFORE the app takes
  the screen: llama.cpp writes C-level stderr that would corrupt app mode.
  The git preflight runs there too, for the same reason - an install prompt
  only works while the terminal is still plain. Boot also starts the Docker
  service stack in the background (same engine primitive as the tray,
  `vaf/core/service_stack.py`) - the tray stops the stack when it quits, so
  a terminal-only session used to run against a dead memory database.
  Without Docker or the compose file the start is skipped honestly.
- A turn that fails writes its traceback to the dated crash log
  (`crash_YYYY-MM-DD.log`, see [DEBUGGING.md](../DEBUGGING.md)); only the path
  appears in the transcript, because a printed traceback would land under the
  alternate screen.
