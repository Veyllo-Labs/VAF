# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The Settings window opens and closes again.

The chat page keeps web/components/SettingsModal.tsx mounted and changes `isOpen`. A hook behind its
`if (!isOpen) return null` runs on some renders only, and React then throws the page away. The real
component runs in node on the small document of tests/_web_dom.py; what it is made of (the sections,
the icons) is left empty. Skipped without node and web/node_modules."""
from _web_dom import run_dom

_PAGE = r"""
global.fetch = async () => { throw new TypeError('Failed to fetch'); };
global.localStorage = {getItem: () => null, setItem() {}, removeItem() {}};
document.location = {origin: '', protocol: 'http:', hostname: 'localhost', search: ''};
window.location = document.location;
window.requestAnimationFrame = global.requestAnimationFrame = () => 0;
window.cancelAnimationFrame = global.cancelAnimationFrame = () => {};
Element.prototype.querySelectorAll = () => [];
Element.prototype.querySelector = () => null;
Element.prototype.scrollIntoView = () => {};
Element.prototype.contains = () => false;
Object.defineProperty(Element.prototype, 'classList', {get() { return {contains: () => false, add() {}, remove() {}, toggle() {}}; }});
const t = (key) => key;
t.has = () => false; t.raw = () => []; t.rich = (key) => key;
const nothing = () => null;
// What a hook of theirs answers: a list and its setters, or an object of functions.
const parts = [[], nothing, nothing];
const answer = new Proxy(nothing, {get: (_, n) => (n === Symbol.iterator ? () => parts.values() : nothing)});
const empty = (part) => new Proxy({}, {get: (_, n) => (n === '__esModule' ? true : n === 'default' ? nothing : part(n))});
const intl = {useTranslations: () => t, useLocale: () => 'en'};
const stubs = new Proxy({}, {
  has: (_, id) => /^(next-intl|lucide-react|reactflow|next\/.*|@\/components\/.*|\.\/.*|.*\.css)$/.test(id),
  get: (_, id) => (id === 'next-intl' ? intl : empty((n) => (/^use[A-Z]/.test(String(n)) ? () => answer : nothing)))});
const Settings = load('components/SettingsModal.tsx', stubs).default;
const said = [], real = console.error;
console.error = (...all) => said.push(all.map(String).join(' '));
// The page hands over the same lists every time; a new one per render would set off the effects again.
const lists = Object.fromEntries(['availableModels', 'tools', 'customToolUsers', 'workflows', 'skills', 'mcpServers', 'automations',
  'automationNotes', 'automationTodos'].map((name) => [name, []]));
const same = {...lists, trustedSources: {categories: []}, config: {}, apiModels: {}, onClose: nothing, onSave: nothing, onFetchApiModels: nothing,
  currentUser: {id: '1', username: 'alice', role: 'admin'}, initialTab: 'about'};
const shown = (isOpen) => h(Settings, {...same, isOpen});
const seen = [];
try {
  const {host, render} = await mount(shown(false));
  seen.push(host.textContent.length);
  for (const open of [true, false, true]) { await render(shown(open)); seen.push(host.textContent.length); }
} finally { console.error = real; }
return {seen, hooks: said.filter((s) => /hook/i.test(s))};
"""


def test_settings_open_close_and_open_again():
    """MUTATION: a `useRef` behind the early return - red."""
    got = run_dom(_PAGE, {})
    closed, opened, closed_again, opened_again = got["seen"]
    assert closed == closed_again == 0 and opened > 0 and opened_again > 0
    assert got["hooks"] == []
