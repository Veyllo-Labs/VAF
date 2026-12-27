// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
"use strict";
// A small chat page for VAF, without a build step. docs/BUILD_YOUR_OWN_UI.md explains it.
//
// Two habits make this file easy to read and to check:
//   - it sends only through send("type", {fields});
//   - every message it handles is one method of `on`, and `f` is that message.
// Everything the server sends enters the page as text (textContent), never as HTML.

const PROTOCOL = 1;             // the version of the messages this page was written for
const LOAD_TIMEOUT = 15000;     // VAF answers at once; an older VAF, or a broken line, with nothing

const $ = (id) => document.getElementById(id);
const el = (tag, cls = "", text = "") => {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
};

let socket = null, ready = false, stopped = false, tries = 0, retryTimer = 0;
let account;                    // whose chats these are; another account means a fresh page
let chats = [];                 // the rows of the chat list
let current = null;             // the chat on screen
let asked = null;               // the chat we wait for: an id, "new", or "first" (the server's pick)
let askedTimer = 0;
const unread = new Set();

// What the chat on screen shows and does.
let blocks = new Map();         // "turn|round" -> a text block of the agent
let cards = new Map();          // "turn|tool id" -> the card of a tool that runs
let seen = [new Set(), new Set()];  // what came live and what a replay brought: one may repeat the other
let replaying = false;
let running = new Set();        // the turns that are not over
let ended = new Set();
let busyOnLoad = false;         // the chat was busy when it was loaded
let lastTurn = null, place = 0, stopping = false, question = null, answered = false;
let unsent = [];                // messages the server has not confirmed yet, oldest first
const accepted = new Map();     // turn -> {chat, text}: confirmed messages whose turn is not over
let givenBack = "";             // what stands in the text box because it came back, in lines

/* ---------- 1. sign in, 2. connect, 8. reconnect ---------- */

async function connect() {
  clearTimeout(retryTimer);
  if (socket || stopped) return;
  let me;
  try { me = await fetch("/api/auth/me", { cache: "no-store" }); } catch { return retry(); }
  if (me.status === 401) return location.assign("/login");      // VAF's sign-in, which comes back here
  if (!me.ok) return retry();
  if (socket) return;                                           // another try was faster
  const mine = new WebSocket(location.origin.replace(/^http/, "ws") + "/ws");
  socket = mine;
  mine.onmessage = (event) => { if (socket === mine) receive(JSON.parse(event.data)); };
  mine.onclose = () => { if (socket === mine) lost(); };
  setTimeout(() => { if (socket === mine && !ready) mine.close(); }, LOAD_TIMEOUT);
}

function lost() {
  socket = null; ready = false;
  forgetAsked();
  closeGate();
  // A message without its chat_queued may or may not have arrived: the person decides.
  if (unsent.length) {
    note("The connection broke while a message was sent. Your message is back in the text box. Check the chat before you send it again.");
    backInTheBox(unsent);
    unsent = [];
  }
  if (!stopped) retry();
}

function retry() {
  const wait = Math.min(30, 2 ** tries);                        // 1 s, 2 s, 4 s ... 30 s
  tries += 1;
  banner("No connection to VAF. Trying again soon.", "Try now", connect);
  clearTimeout(retryTimer);
  retryTimer = setTimeout(connect, wait * 1000);
  refresh();
}

function send(type, fields = {}) {
  if (!ready) return false;
  socket.send(JSON.stringify({ type, ...fields }));
  return true;
}

function receive(frame) {
  if (!ready && frame.type !== "auth_state") return;
  // The messages of a chat that is not on screen are not for this view.
  if (frame.sessionId && frame.sessionId !== current && !anyChat.has(frame.type)) return;
  if (Object.hasOwn(on, frame.type)) on[frame.type](frame);     // a type we do not know is ignored
  refresh();
}
const anyChat = new Set(["history_update", "chat_queued", "message_complete", "session_unread"]);

const on = {
  auth_state(f) {
    if (!f.authenticated) return socket.close();                // the next try asks /api/auth/me again
    if (f.protocolVersion !== PROTOCOL) {
      stopped = true;
      socket.close();
      return banner(`This page was made for version ${PROTOCOL} of VAF's messages, and VAF speaks version ${f.protocolVersion}. The page needs an update.`,
        "Load again", () => location.reload());
    }
    if (account !== undefined && account !== f.accountId) return location.reload();
    account = f.accountId;
    ready = true; tries = 0;
    banner("");
    if (current) open(current); else waitFor("first");          // back after a break: our chat again
  },

  /* ---------- 3. chats ---------- */

  session_list(f) {
    chats = f.sessions.filter((row) => row.kind === "chat");    // the other rows are rooms
    drawChats();
  },

  history_update(f) {
    if (f.autoLoad && asked !== "first") return;                // the server's pick, and we have ours
    // A new chat comes without `live`; with it, this answers an older request for another chat.
    const wanted = asked === "new" ? f.live === undefined && f.sessionId !== current : f.sessionId === (asked || current);
    if (!f.autoLoad && !wanted) return;
    forgetAsked();
    current = f.sessionId;
    clearChat();
    busyOnLoad = !!f.isActive;
    place = f.chatWait ? f.chatWait.position : 0;
    for (const m of f.messages) {
      if (m.role === "user") {
        const entry = m.kind ? note(m.content) : say("you", m.content);
        entry.dataset.turn = m.turnId || "";
        for (const image of m.images || []) picture(entry, image);
      } else if (m.role === "assistant" && m.content.trim()) {
        const entry = say("agent", m.content);
        if (m.turnId && m.round != null) blocks.set(`${m.turnId}|${m.round}`, entry);
        for (const file of m.files || []) link(file.path, file.name);
      } else if (m.role === "tool") {
        const state = { completed: "done", error: "failed", running: "running" }[m.toolStatus] || "outcome unknown";
        showCard(card(m.toolName), refused(m.content) ? "refused" : state, null, m.content);
      }
    }
    // Dropped while this chat was not on screen: nothing runs, and the list does not name it.
    for (const [turn, message] of f.isActive || f.live === undefined ? [] : accepted) {
      if (message.chat !== current) continue;
      accepted.delete(turn);
      if (f.messages.some((m) => m.turnId === turn)) continue;
      note("A message of yours never ran, or VAF ended in the middle of it. It is back in the text box.");
      backInTheBox([message]);
    }
    if (!f.messages.length) note("Nothing here yet. Write the first message.").classList.add("first");
    drawChats();
    $("log").scrollTop = $("log").scrollHeight;
  },

  live_replay(f) {                                              // what the running turn did so far
    replaying = true; f.events.forEach(receive); replaying = false;
  },

  session_unread(f) { markUnread(f.sessionId); },

  /* ---------- 4. send, stream, end ---------- */

  chat_queued(f) {
    const index = unsent.findIndex((message) => message.id === f.client_id);
    if (index < 0) return;
    const [message] = unsent.splice(index, 1);
    message.entry.dataset.turn = f.turnId;
    accepted.set(f.turnId, { chat: f.sessionId, text: message.text });
    if (f.sessionId === current) runs(f.turnId);
  },

  chat_wait(f) { place = f.position; },                         // the place in line, 0 when it is our turn

  agent_message_update(f) {
    if (f.role !== "assistant" || !f.content.trim()) return;
    runs(f.turnId);
    lastTurn = f.turnId;
    // `content` is the whole text so far. With `round`: of that round, which has its own block.
    // Without: of the turn, so it replaces the turn's last block.
    const last = [...blocks.keys()].filter((name) => name.startsWith(`${f.turnId}|`)).pop();
    const key = f.round == null && last ? last : `${f.turnId}|${f.round ?? "all"}`;
    if (blocks.has(key)) write(blocks.get(key), f.content);
    else blocks.set(key, say("agent", f.content));
  },

  agent_message_append(f) {                                     // a message of its own: a reminder, a result
    if (f.role === "user") note(f.content); else say("agent", f.content);
  },

  clear_last_assistant(f) {                                     // the agent takes an empty try back
    const key = `${lastTurn}|${f.round}`;
    if (blocks.has(key)) blocks.get(key).remove();
    blocks.delete(key);
  },

  message_complete(f) {                                         // the end of a turn; it can come twice
    accepted.delete(f.turnId);
    if (f.sessionId !== current) return markUnread(f.sessionId);
    const shown = [...blocks.keys()].some((key) => key.startsWith(`${f.turnId}|`));
    if (f.turnId && !shown && f.content.trim() && !ended.has(f.turnId)) blocks.set(`${f.turnId}|all`, say("agent", f.content));
    answered = !stopping;
    over(f.turnId);
    send("get_sessions");                                       // the list is not sent again by itself
  },

  turn_left_queue(f) {                                          // the end too, when no message_complete came
    if (f.dropped) said(f.turnId)?.append(el("p", "quiet", "Not answered: it was taken out of the line."));
    over(f.turnId);                                             // now ask about a message the chat did not name
    if (!asked && [...accepted].some(([turn, message]) => message.chat === current && !said(turn))) open(current);
  },

  file_created(f) { if (once(`${f.turnId}|${f.filePath}`)) link(f.filePath, f.title); },

  /* ---------- 5. tools ---------- */

  tool_update(f) {
    if (!once([f.turnId, f.toolId, f.subType, f.timestamp].join("|"))) return;
    runs(f.turnId);
    const key = `${f.turnId}|${f.toolId}`;                      // an id counts within its turn only
    if (f.subType === "start") {
      if (!cards.has(key)) cards.set(key, card(f.name));
      return showCard(cards.get(key), "running", f.data, null);
    }
    const state = f.aborted ? "outcome unknown" : refused(f.data) ? "refused" : f.subType === "error" ? "failed" : "done";
    showCard(cards.get(key) || card(f.name), state, null, f.data);
    cards.delete(key);                                          // the next call may use the id again
  },

  /* ---------- 6. permission ---------- */

  gate_required(f) {
    question = f.gate_id;
    $("gate-title").textContent = `May the agent use ${f.tool}?`;
    $("gate-reason").textContent = f.reason || "";
    $("gate-args").textContent = f.args_preview || "";
    $("gate-args").hidden = !f.args_preview;
    const notes = [];
    if (f.args_preview_truncated) notes.push("The text above is cut. The real call is longer.");
    if (f.args_preview_redacted) notes.push("Passwords and keys in it are hidden.");
    if (f.args_preview_neutralized) notes.push("Invisible characters in it are written out.");
    const standing = f.offer_standing === true;                 // missing means no lasting permission
    if (standing) notes.push(f.cwd && f.always_trusts_folder !== false
      ? `"Always" allows this tool in every chat and trusts the folder ${f.cwd}.`
      : '"Always" allows this tool in every chat.');
    $("gate-note").textContent = notes.join(" ");
    const answers = [["allow_once", "Only this time"], ["allow_chat", "In this chat"], ["allow_always", "Always"], ["cancel", "No"]];
    $("gate-buttons").replaceChildren(...answers
      .filter(([decision]) => standing || decision === "allow_once" || decision === "cancel")
      .map(([decision, label]) => button(label, () => send("gate_response", { decision, gate_id: f.gate_id, sessionId: current }))));
    keepingTheEnd(() => { $("gate").hidden = false; });
    if (!$("text").value) $("gate").focus();                    // the question, not a button: Enter must not answer
  },
  gate_decision(f) { if (f.gate_id === question) closeGate(); },
  gate_expired(f) {
    if (f.gate_id !== question) return;
    closeGate();
    note("That question was no longer open. Your answer changed nothing.");
  },

  /* ---------- 7. stop ---------- */

  generation_stopped(f) {                                       // "heard you", not the end: that is message_complete
    if (f.subagentsKept) note("The reply stops. A helper the agent started keeps working.");
  },

  error(f) {
    if (f.command === "load_session" || f.command === "new_session") return notOpened(f.message);
    if (f.command === "chat" && unsent.length) {
      const message = unsent.shift();                           // answers come in order: the oldest one
      message.entry.remove();
      backInTheBox([message]);
    }
    note(`VAF refused: ${f.message}`);
  },
};

/* ---------- the chat on screen ---------- */

function open(id) {
  if (!send("load_session", { id })) return;
  waitFor(id);
}
function waitFor(id) {
  forgetAsked();
  asked = id;
  askedTimer = setTimeout(() => { notOpened("VAF did not answer."); refresh(); }, LOAD_TIMEOUT);
}
function forgetAsked() { clearTimeout(askedTimer); asked = null; }
function notOpened(why) {
  if (asked === current) current = null;                        // it was ours, and it is gone
  forgetAsked();
  note(`The chat could not be opened. ${why} Choose another one.`);
}
function backInTheBox(messages) {                               // in their order, before what is being written now
  const written = $("text").value ? $("text").value + "\n" : "";
  if (!written.startsWith(givenBack)) givenBack = "";
  const draft = written.slice(givenBack.length);
  givenBack += messages.map((message) => message.text + "\n").join("");
  $("text").value = (givenBack + draft).slice(0, -1);
}
function clearChat() {
  $("log").replaceChildren();
  blocks = new Map(); cards = new Map(); seen = [new Set(), new Set()]; running = new Set(); ended = new Set();
  lastTurn = null; place = 0; stopping = false; answered = false;
  unread.delete(current);
  closeGate();
}
function said(turn) { return $("log").querySelector(`[data-turn="${CSS.escape(turn)}"]`); }
function runs(turn) {
  if (!turn || ended.has(turn)) return;
  running.add(turn); answered = false;
}
function over(turn) {
  for (const [key, node] of cards) {                            // a tool that never told its end
    if (key.startsWith(`${turn}|`) && cards.delete(key)) showCard(node, "outcome unknown");
  }
  busyOnLoad = false; stopping = false; place = 0;
  if (turn) { ended.add(turn); running.delete(turn); accepted.delete(turn); return; }
  // Without a turn VAF spoke by itself, about a helper's result: its next words are a new message.
  for (const key of blocks.keys()) if (key.startsWith("null|")) blocks.delete(key);
}
function once(key) {
  if (seen[replaying ? 0 : 1].has(key)) return false;
  seen[replaying ? 1 : 0].add(key);
  return true;
}
function refused(result) { return (result || "").startsWith("[CANCELLED]"); }
function closeGate() {
  const inside = $("gate").contains(document.activeElement);
  question = null; $("gate").hidden = true;
  if (inside && matchMedia("(pointer: fine)").matches) $("text").focus();
}
function markUnread(id) { unread.add(id); drawChats(); }

// Whoever reads at the end stays at the end; whoever scrolled up is left alone.
function keepingTheEnd(change) {
  const log = $("log"), atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
  change();
  if (atEnd) log.scrollTop = log.scrollHeight;
}
function add(node) {
  keepingTheEnd(() => $("log").append(node));
  return node;
}
function note(text) { return add(el("p", "note quiet", text)); }
function say(who, text) {
  const entry = add(el("article", `entry ${who}`));
  entry.append(el("strong", "", who === "you" ? "You" : "Agent"), el("div", "body"));
  write(entry, text);
  return entry;
}
function write(entry, text) {
  // Reasoning comes inside the text, between <think> tags; the last one may still be open.
  const thoughts = [];
  const answer = text.replace(/<think>([\s\S]*?)(<\/think>|$)/g, (_all, thought) => { thoughts.push(thought.trim()); return ""; });
  const body = entry.querySelector(".body"), box = el("details", "quiet");
  box.open = !!body.querySelector("details[open]");
  box.append(el("summary", "", "Reasoning"), el("div", "words", thoughts.join("\n\n")));
  keepingTheEnd(() => body.replaceChildren(...(thoughts.length ? [box] : []), el("div", "words", answer.trim())));
}
function card(name) {
  const node = add(el("details", "card"));
  const head = el("summary");
  head.append(el("code", "", name || "tool"), " ", el("span", "state"));
  node.append(head, el("pre", "input"), el("pre", "output"));
  return node;
}
function showCard(node, state, input, output) {
  node.querySelector(".state").textContent = state;
  node.dataset.state = state;
  for (const [name, text] of [["input", input], ["output", output]]) {
    if (text != null) node.querySelector(`.${name}`).textContent = text;
    node.querySelector(`.${name}`).hidden = !node.querySelector(`.${name}`).textContent;
  }
}
function link(path, name) {
  const anchor = el("a", "", name);
  anchor.href = `/api/file?path=${encodeURIComponent(path)}`;
  anchor.download = name;
  add(el("p", "file", "File: ")).append(anchor);
}
function picture(entry, image) {
  const node = el("img");
  node.src = image.url;
  node.alt = image.name;
  entry.append(node);
}
function button(label, action) {
  const node = el("button", "", label);
  node.type = "button";
  node.onclick = action;
  return node;
}

/* ---------- the rest of the page ---------- */

function drawChats() {
  $("chats").replaceChildren(...chats.map((row) => {
    const pick = button(row.title + (unread.has(row.id) ? " (new)" : ""), () => { menu(false); if (row.id !== current || asked) open(row.id); });
    if (row.id === current) pick.setAttribute("aria-current", "true");
    const item = el("li");
    item.append(pick);
    return item;
  }));
  const shown = chats.find((row) => row.id === current);
  $("title").textContent = $("title").title = shown ? shown.title : "My VAF";
}
function refresh() {
  const busy = ready && (busyOnLoad || running.size > 0);
  $("stop").hidden = !busy;
  $("stop").disabled = stopping;
  $("send").disabled = !ready || !current || !!asked;
  $("new").disabled = !ready;
  const words = !ready ? "Not connected" : asked ? "Opening the chat" : !current ? "Choose a chat" : question ? "The agent waits for your answer"
    : stopping ? "Stopping" : place > 0 ? `Waiting in line, place ${place}` : busy ? "The agent is working" : answered ? "The answer is there" : "Ready";
  if ($("status").textContent !== words) $("status").textContent = words;
}
function banner(text, label = "", action = null) {
  keepingTheEnd(() => { $("banner").hidden = !text; });
  if ($("banner-text").textContent !== text) $("banner-text").textContent = text;     // announced once
  $("banner-button").textContent = label;
  $("banner-button").onclick = action;
}
function menu(show) {
  document.body.classList.toggle("menu", show);
  $("menu").setAttribute("aria-expanded", String(show));
  document.querySelector("main").inert = show;                  // it is behind the list on a phone
}
matchMedia("(max-width: 700px)").onchange = () => menu(false);
// crypto.randomUUID needs HTTPS or localhost, and VAF is reached in no other way.
$("composer").onsubmit = (event) => {
  event.preventDefault();
  const text = $("text").value, id = crypto.randomUUID();
  if (!text.trim() || !current || asked) return;
  if (!send("chat", { content: text, sessionId: current, client_id: id })) return;
  $("text").value = "";
  unsent.push({ id, text, entry: say("you", text) });
  $("log").scrollTop = $("log").scrollHeight;
};
$("text").onkeydown = (event) => {                              // on a touch keyboard Enter stays a new line
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && matchMedia("(pointer: fine)").matches) { event.preventDefault(); $("composer").requestSubmit(); }
};
// On a low screen an open question hides the text box, so the link leads to the question.
$("skip").onclick = (event) => { if (question) { event.preventDefault(); $("gate").focus(); } };
$("stop").onclick = () => { stopping = send("stop_generation", { sessionId: current }); refresh(); };
$("new").onclick = () => { menu(false); if (send("new_session")) waitFor("new"); refresh(); };
$("menu").onclick = () => menu(!document.body.classList.contains("menu"));
$("signout").onclick = async () => {
  const answer = await fetch("/api/auth/logout", { method: "POST" }).catch(() => null);
  if (answer && answer.ok) return location.assign("/login");
  note("The sign-out did not work. You are still signed in. Try again.");
};
addEventListener("keydown", (event) => { if (event.key === "Escape") menu(false); });
addEventListener("online", connect);

refresh();
connect();
