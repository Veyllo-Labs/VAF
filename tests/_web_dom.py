# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Run the web's real React components in node, on a small document of our own.

web/ installs no DOM for tests, and static markup cannot show what a render costs: how often a
component rendered, whether a node survived, whether the layout was read. The shim below is the
part of the DOM react-dom uses to mount, update and dispatch; it lays nothing out.

``run_dom(scenario, payload)`` runs the body of an async function and returns what it returns.
In it: ``React``, ``h``, ``act``, ``load(file, stubs)`` (a file under web/, transpiled with the
app's TypeScript; its ``@/`` imports are loaded the same way unless stubbed), ``mount(element)``
(gives ``render`` and ``host``), ``find(node, tag)``, ``type(node, text)``, ``key(node, key)``,
``counters`` (``rects``: reads of the layout) and ``input``, the payload.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"

_PRELUDE = r"""
const path = require('path'), fs = require('fs');
const W = process.argv[1];
const req = require('module').createRequire(path.join(W, 'package.json'));
const ts = req('typescript');
const counters = {rects: 0, created: 0};
class Node {
  constructor(type, name) { this.nodeType = type; this.nodeName = name; this.childNodes = []; this.parentNode = null; }
  get ownerDocument() { return document; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get nextSibling() { const s = this.parentNode ? this.parentNode.childNodes : []; return s[s.indexOf(this) + 1] || null; }
  removeChild(c) { this.childNodes.splice(this.childNodes.indexOf(c), 1); c.parentNode = null; return c; }
  insertBefore(c, before) {
    if (c.parentNode) c.parentNode.removeChild(c);
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    this.childNodes.splice(at, 0, c); c.parentNode = this; return c;
  }
  appendChild(c) { return this.insertBefore(c, null); }
  get textContent() { return this.nodeType === 3 ? this.nodeValue : this.childNodes.map((c) => c.textContent).join(''); }
  set textContent(t) { this.childNodes = []; if (t !== '') this.appendChild(document.createTextNode(String(t))); }
}
class Element extends Node {
  constructor(name) {
    super(1, name.toUpperCase()); this.tagName = this.nodeName; this.attributes = {}; this.style = {};
    this.listeners = []; this.namespaceURI = 'http://www.w3.org/1999/xhtml'; this.scrollHeight = 20; this.scrollTop = 0;
    this.offsetTop = 0; this.offsetHeight = 36; counters.created += 1;
    this.style.setProperty = (k, v) => { this.style[k] = v; };
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  setAttributeNS(_ns, k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener(type, fn, options) { this.listeners.push([type, fn, options === true || !!(options && options.capture)]); }
  removeEventListener() {}
  closest() { return this.parentNode; }
  focus() { document.activeElement = this; }
  getBoundingClientRect() { counters.rects += 1; return {left: 0, top: 0, width: 100, height: 20}; }
}
class HTMLTextAreaElement extends Element {
  get value() { return this._value || ''; }
  set value(v) { this._value = String(v); }
}
const make = (name) => (String(name).toLowerCase() === 'textarea' ? new HTMLTextAreaElement(name) : new Element(name));
const document = Object.assign(new Node(9, '#document'), {
  oninput: null, activeElement: null, listeners: [],
  createElement: make, createElementNS: (_ns, name) => make(name),
  createTextNode: (t) => Object.assign(new Node(3, '#text'), {nodeValue: String(t), get data() { return this.nodeValue; }}),
  addEventListener() {}, removeEventListener() {},
});
document.body = make('body');
document.documentElement = make('html');
document.defaultView = null;
global.document = document;
global.window = Object.assign(global.window || {}, {document, event: undefined, HTMLIFrameElement: class {},
  addEventListener() {}, removeEventListener() {},
  matchMedia: () => ({matches: false, addEventListener() {}, removeEventListener() {}})});
global.Node = Node; global.HTMLElement = Element;
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = req('react'), h = React.createElement, act = React.act;
const opts = {compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  target: ts.ScriptTarget.ES2020, esModuleInterop: true}};
const modules = {};
function load(file, stubs = {}) {
  if (modules[file]) return modules[file].exports;
  const found = [file, file + '.ts', file + '.tsx'].map((f) => path.join(W, f)).find((f) => fs.existsSync(f) && fs.statSync(f).isFile());
  if (!found) throw new Error('no web file ' + file);
  const js = ts.transpileModule(fs.readFileSync(found, 'utf8'), {...opts, fileName: found}).outputText;
  const m = modules[file] = {exports: {}};
  new Function('require', 'module', 'exports', js)((id) => (id in stubs ? stubs[id]
    : id.startsWith('@/') ? load(id.slice(2), stubs) : req(id)), m, m.exports);
  return m.exports;
}
async function mount(element) {
  const host = make('div');
  const root = req('react-dom/client').createRoot(host);
  const render = (el) => act(async () => { root.render(el); });
  await render(element);
  return {host, render};
}
const find = (node, tag) => {
  if (node.tagName === tag.toUpperCase()) return node;
  for (const c of node.childNodes) { const got = find(c, tag); if (got) return got; }
  return null;
};
async function dispatch(node, type, fields) {
  let top = node; while (top.parentNode) top = top.parentNode;
  const event = {type, target: node, currentTarget: null, bubbles: true, defaultPrevented: false, timeStamp: 1,
    preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...fields};
  await act(async () => { for (const [t, fn] of top.listeners.filter((l) => l[2])) if (t === type) fn(event);
    for (const [t, fn] of top.listeners.filter((l) => !l[2])) if (t === type) fn(event); });
  return event;
}
// As the browser does it: the field holds the new text already, then says so.
const type = (node, text) => {
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(node, text);
  return dispatch(node, 'input', {});
};
const key = (node, name, fields) => dispatch(node, 'keydown', {key: name, charCode: 0, keyCode: 0, ...fields});
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
"""


def run_dom(scenario, payload=None, packages=()):
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    for pkg in ("typescript", "react", "react-dom", "zustand", *packages):
        if not (WEB / "node_modules" / pkg).is_dir():
            pytest.skip(f"web/node_modules/{pkg} is not installed")
    script = (_PRELUDE + "(async () => {\n" + scenario
              + "\n})().then((out) => { process.stdout.write(JSON.stringify(out)); process.exit(0); })"
                ".catch((e) => { console.error(e); process.exit(1); });")
    out = subprocess.run(["node", "-e", script, str(WEB)], input=json.dumps(payload), capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)
