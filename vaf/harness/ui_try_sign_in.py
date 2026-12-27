# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The sign-in page of the test server for interface builders (``vaf/harness/ui_try.py``).

Shown beside a folder without a ``login.html``, where a real VAF lends its own page. That one moves
the browser from 127.0.0.1 to localhost, which is right for VAF and wrong here: a browser keeps one
sign-in per name, so the test server's would take the place of the person's at localhost:8001. This
one stays where it is, needs no build, names the accounts, and uses only the requests
docs/BUILD_YOUR_OWN_UI.md describes. Afterwards it opens ``/`` whatever page was asked for, because
VAF's own does: a page that counted on more would work here and not there.

Named boundary: English only, and its words are here and not in the web interface's catalogues. It is
a tool for people who write a page, like the command that shows it, and no part of the product's.
"""
import json

_PAGE = """<!DOCTYPE html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to the test server</title>
<link rel="icon" href="data:,">
<style>
  :root { color-scheme: light dark; font: 16px/1.5 system-ui, sans-serif; }
  body { max-width: 26rem; margin: 10vh auto; padding: 0 1rem; }
  form, #accounts { display: grid; gap: .75rem; margin: 1.25rem 0; }
  label { display: grid; gap: .25rem; }
  input, button { font: inherit; padding: .5rem .75rem; }
  img { width: 12rem; background: #fff; }
  code { overflow-wrap: anywhere; }
  [hidden] { display: none !important; }
</style>
<h1>Test server</h1>
<p id="intro">Your page on a VAF without a model. Choose an account:</p>
<div id="accounts"></div>
<form id="password">
  <label>Name <input id="name" autocomplete="username"></label>
  <label>Password <input id="secret" type="password" autocomplete="current-password"></label>
  <button>Sign in</button>
</form>
<form id="second" hidden>
  <div id="setup" hidden>
    <p>Add this key to an authenticator app. It is new each time the test server starts.</p>
    <img id="picture" alt="The key as a QR code">
    <p>Or type it in: <code id="key"></code></p>
  </div>
  <label>The six digits the app shows
    <input id="code" inputmode="numeric" autocomplete="one-time-code"></label>
  <button>Go on</button>
</form>
<p id="problem" role="alert"></p>
<script>
"use strict";
const accounts = ACCOUNTS;
const $ = (id) => document.getElementById(id);
let step = "";                  // the token of the second step
const say = (words) => { $("problem").textContent = words; };

async function ask(path, body, token) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = "Bearer " + token;
  const answer = await fetch("/api/auth/" + path,
    { method: "POST", headers, body: body && JSON.stringify(body) });
  return { status: answer.status, said: await answer.json().catch(() => ({})) };
}

async function signIn(username, password) {
  say("");
  const { status, said } = await ask("login", { username, password });
  if (said.user) return location.assign("/");
  if (!said.requires_2fa) {
    return say(status === 429 ? "Too many tries. Wait a moment." : "Wrong name or password.");
  }
  step = said.temp_token;
  if (said.needs_2fa_setup) {
    const key = (await ask("setup-2fa", null, step)).said;
    $("picture").src = "data:image/png;base64," + key.qr_code_base64;
    $("key").textContent = key.secret;
  }
  $("setup").hidden = !said.needs_2fa_setup;
  $("intro").hidden = $("accounts").hidden = $("password").hidden = true;
  $("second").hidden = false;
  $("code").focus();
}

for (const [name, password] of Object.entries(accounts)) {
  const button = document.createElement("button");
  button.textContent = name + (name === "carol" ? " (with a second step)" : "");
  button.onclick = () => signIn(name, password);
  $("accounts").append(button);
}
$("password").onsubmit = (event) => {
  event.preventDefault();
  signIn($("name").value, $("secret").value);
};
$("second").onsubmit = async (event) => {
  event.preventDefault();
  say("");
  const { said } = await ask("verify-2fa", { code: $("code").value.trim(), temp_token: step });
  if (said.ok) return location.assign("/");
  if (said.code === "sign_in_expired") return location.reload();
  say(said.code === "code_spent" ? "These digits were used already. Wait for the next ones."
    : "Wrong digits.");
};
</script>
</html>
"""


def page(accounts: dict) -> str:
    """The page, with a button for each account (name -> password)."""
    return _PAGE.replace("ACCOUNTS", json.dumps(accounts))
