# A chat page of your own for VAF

A web interface in three plain files, without a build step or a package. VAF serves it in place of
its own and keeps the sign-in, the chats and the files.

![The page: a chat list, a question, the card of a tool with its input and result, and the answer](../../docs/assets/own-web-ui.png)

It shows the chat list, streams the agent's text, draws a card per tool call, asks before a tool that
needs a yes, stops a reply, links the files the agent made, and comes back to its chat after a lost
connection. It works on a phone and in light and dark. It has no settings, rooms or voice.

## Run it

You need a VAF that runs and answers in its own web interface
([how to get there](../../docs/BUILD_YOUR_OWN_UI.md#ten-minute-start)). In the folder VAF was cloned into:

```bash
cp -r examples/own_web_ui ~/my-interface   # a copy of your own to change
vaf server ui set ~/my-interface           # VAF serves it from the next page load on
vaf server ui show                         # the address to open
```

`vaf server ui reset` goes back to VAF's own interface. Neither needs a restart. The pip package does
not contain this example: take it from the repository.

Without a model, a key or a running VAF: `vaf server ui try ~/my-interface` serves the page on a test
server that answers from a script and prints what to write to see each case.

## What each file holds

| File | Holds | Start here to |
|---|---|---|
| `index.html` | the parts of the page | move or rename something |
| `style.css` | the look, light and dark | change the colours: they are the variables at the top |
| `app.js` | the conversation with VAF | show a message differently: each one is a method of `on` |

This README is not part of the page. Everything in the folder can be loaded by whoever reaches VAF, so
keep nothing private in it.

## The smallest page

This is a whole interface. Save it as `index.html` in an empty folder and `set` that folder. One answer
can have several pieces of text, for example before and after a tool runs: `round` numbers them.

```html
<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>The smallest page</title>
<p id="state" role="status">Connecting</p>
<div id="log" style="white-space: pre-wrap"></div>
<form><input id="text" aria-label="Message" autocomplete="off"> <button disabled>Send</button></form>
<script>
const $ = (selector) => document.querySelector(selector);
const show = (text) => $("#log").appendChild(Object.assign(document.createElement("p"), { textContent: text }));
const state = (text, ready) => { $("#state").textContent = text; $("button").disabled = !ready; };
const lost = () => state("Not connected. Load the page again.");
let socket, chat, round, blocks = {};                      // one paragraph per turn and round

async function connect() {
  const me = await fetch("/api/auth/me");
  if (me.status === 401) return location.assign("/login");  // VAF's sign-in page, which comes back here
  socket = new WebSocket(location.origin.replace(/^http/, "ws") + "/ws");
  socket.onmessage = (event) => receive(JSON.parse(event.data));
  socket.onclose = lost;
}
function receive(f) {
  if (f.type === "auth_state") {
    if (f.protocolVersion !== 1) socket.onclose = () => state("This page needs an update.");
    if (f.protocolVersion !== 1 || !f.authenticated) socket.close();
  } else if (f.type === "history_update" && f.autoLoad) {   // the newest chat
    chat = f.sessionId; state("Ready", true);
  } else if (f.type === "agent_message_update" && f.sessionId === chat && f.turnId) {
    round = f.round ?? round;                               // no number: the last piece once more
    const block = blocks[`${f.turnId} ${round}`] ??= show("");
    block.textContent = "Agent: " + f.content;              // the whole piece so far: replace, never append
  } else if (f.type === "error") show("VAF refused: " + f.message);
}
$("form").onsubmit = (event) => {
  event.preventDefault();
  const content = $("#text").value;
  if (!content.trim()) return;
  socket.send(JSON.stringify({ type: "chat", content, sessionId: chat, client_id: crypto.randomUUID() }));
  show("You: " + content);
  $("#text").value = "";
};
connect().catch(lost);
</script>
```

It writes into your newest chat and shows the answer while it is written, with the reasoning as raw
`<think>` text. It leaves out the older messages, the tools, the permission question (a turn that asks
waits five minutes, then the answer is no), Stop, what VAF says by itself, and connecting again. A turn
that ends without text shows nothing, and text the agent takes back stays. The three files here have
all of that.

## Read on

- [Build your own web interface](../../docs/BUILD_YOUR_OWN_UI.md): every message and rule, on one page.
- [How an interface connects](../../docs/ARCHITECTURE.md#how-an-interface-connects): the ways without a browser.
- Licence: [LICENSING.md](../../LICENSING.md).
