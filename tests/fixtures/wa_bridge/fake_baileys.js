// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
//
// Stands in for @whiskeysockets/baileys in tests/test_whatsapp_bridge_node.py: the shipped
// wa-bridge.js runs beside it unchanged. The socket never opens a connection. It replays the
// steps of scenario.json, waits for every listener, and reports on stdout as {"type":"fake"}.
// With "real" (the path of the installed package's index.js) the key files, their cache and the
// Signal repository are the real package's; only the socket is still this one.
import { EventEmitter } from "node:events";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const scenario = JSON.parse(fs.readFileSync(path.join(here, "scenario.json"), "utf-8"));
const real = scenario.real ? await import(pathToFileURL(scenario.real)) : null;
const report = (what) => fs.writeSync(1, JSON.stringify({ type: "fake", ...what }) + "\n");

// One JSON file per key, as the real one names them.
async function plainKeyFiles(folder) {
  const file = (type, id) => path.join(folder, `${type}-${id}.json`);
  const read = (p) => (fs.existsSync(p) ? JSON.parse(fs.readFileSync(p, "utf-8")) : undefined);
  fs.mkdirSync(folder, { recursive: true });
  return {
    state: {
      creds: read(path.join(folder, "creds.json")) || {},
      keys: {
        get: async (type, ids) => Object.fromEntries(ids.map((id) => [id, read(file(type, id))])),
        set: async (data) => {
          for (const [type, rows] of Object.entries(data)) {
            for (const [id, value] of Object.entries(rows)) {
              if (value) fs.writeFileSync(file(type, id), JSON.stringify(value));
              else fs.rmSync(file(type, id), { force: true });
            }
          }
        },
        listIds: async () => ["passed through"],
      },
    },
    saveCreds: async () => {},
  };
}

export const useMultiFileAuthState = real ? real.useMultiFileAuthState : plainKeyFiles;
export const makeCacheableSignalKeyStore = real ? real.makeCacheableSignalKeyStore : (keys) => keys;
export const fetchLatestBaileysVersion = async () => ({ version: [2, 3000, 0] });
export const DisconnectReason = { loggedOut: 401 };
export const Browsers = { ubuntu: (name) => ["Ubuntu", name, "0"] };
export const isJidGroup = (jid) => !!jid?.endsWith("@g.us");
export const downloadContentFromMessage = async () => { throw new Error("no media in this scenario"); };
export const toBuffer = async () => Buffer.alloc(0);

const quiet = { trace() {}, debug() {}, info() {}, warn() {}, error() {}, fatal() {}, child: () => quiet, level: "silent" };

function repositoryOf(auth) {
  const keys = real.addTransactionCapability(auth.keys, quiet, { maxCommitRetries: 1, delayBetweenTriesMs: 1 });
  return real.DEFAULT_CONNECTION_CONFIG.makeSignalRepository({ creds: auth.creds, keys }, quiet, async () => undefined);
}

async function play(step, sock, config) {
  if (step.emit) {
    for (const listener of sock.ev.listeners(step.emit)) await listener(step.data);
  } else if (step.user) {
    sock.user = step.user;
  } else if (step.set) {
    await config.auth.keys.set(step.set);
  } else if (step.get) {
    report({ got: await config.auth.keys.get(...step.get) });
  } else if (step.config) {
    report({
      history: [0, 1, 2, 3, 4].map((syncType) => config.shouldSyncHistoryMessage({ syncType })),
      full: config.syncFullHistory, methods: Object.keys(config.auth.keys).sort(),
    });
  } else if (step.decrypt) {
    const { jid, type, ciphertext } = step.decrypt;
    let text = null;
    try {
      const plain = await sock.signalRepository.decryptMessage({ jid, type, ciphertext: Buffer.from(ciphertext, "base64") });
      text = Buffer.from(plain).toString("utf-8");
    } catch (err) {
      report({ from: jid, error: String(err?.message ?? err) });
      return;
    }
    report({ from: jid, text });
  } else if (step.encrypt) {
    // The answer goes to the other side's own login, which reads it with its own keys.
    const { jid, text, peer, sender } = step.encrypt;
    const message = await sock.signalRepository.encryptMessage({ jid, data: Buffer.from(text) });
    const { state } = await real.useMultiFileAuthState(peer);
    const plain = await repositoryOf(state).decryptMessage({ jid: sender, ...message });
    report({ to: jid, read: Buffer.from(plain).toString("utf-8") });
  }
}

export function makeWASocket(config) {
  const lidStore = scenario.lidStore || {};
  const sock = {
    ev: new EventEmitter(),
    user: scenario.user,
    authState: config.auth,
    signalRepository: real ? repositoryOf(config.auth) : { lidMapping: { getPNForLID: async (jid) => lidStore[jid] ?? null } },
    sendMessage: async (jid, content) => {
      report({ sent: jid, text: content.text });
      return { key: { id: "3EB0FAKE" } };
    },
  };
  setImmediate(async () => {
    try {
      for (const step of scenario.steps || []) await play(step, sock, config);
    } catch (err) {
      report({ failed: String(err?.stack ?? err) });
    }
    report({ done: true });
  });
  return sock;
}
