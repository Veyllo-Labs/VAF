// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
//
// Stands in for @whiskeysockets/baileys in tests/test_whatsapp_bridge_node.py: the shipped
// wa-bridge.js runs beside it unchanged. The socket never opens a connection. It replays the
// steps of scenario.json, waits for every listener, and reports on stdout as {"type":"fake"}.
// With "real" (the path of the installed package's index.js) the key files, their cache and the
// Signal repository are the real package's; only the socket is still this one. With "buffer" (the
// same path) the history sync is read and the events are sent by the real package's code.
// With "built" (the same path) a sent message is built by the real package, and only its upload is
// not one. With "socket" (the same path again) the socket is the real one too, connected to a server on
// this machine that answers its first frame with an empty handshake.
//
// With "silent" no send is ever answered, and the bridge's wait of 30 seconds for one ends at once.
//
// It delivers no field the real 7.3.1 does not: FIELDS holds what its code puts into each event
// (lib/Utils/event-buffer.js, history.js, sync-action-utils.js, lib/Socket/chats.js), and a step
// with another field ends the run.
import { EventEmitter } from "node:events";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const scenario = JSON.parse(fs.readFileSync(path.join(here, "scenario.json"), "utf-8"));
const real = scenario.real ? await import(pathToFileURL(scenario.real)) : null;
const buffer = scenario.buffer ? await import(pathToFileURL(scenario.buffer)) : null;
const socket = scenario.socket ? await import(pathToFileURL(scenario.socket)) : null;
const built = scenario.built ? await import(pathToFileURL(scenario.built)) : null;
const report = (what) => fs.writeSync(1, JSON.stringify({ type: "fake", ...what }) + "\n");

if (scenario.silent) {
  const timer = globalThis.setTimeout;
  globalThis.setTimeout = (call, ms, ...rest) => timer(call, ms === 30000 ? 1 : ms, ...rest);
}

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

export const useMultiFileAuthState = (real ?? socket)?.useMultiFileAuthState ?? plainKeyFiles;
export const makeCacheableSignalKeyStore = (real ?? socket)?.makeCacheableSignalKeyStore ?? ((keys) => keys);
export const fetchLatestBaileysVersion = async () => ({ version: [2, 3000, 0] });
export const DisconnectReason = { loggedOut: 401 };
export const Browsers = { ubuntu: (name) => ["Ubuntu", name, "0"] };
export const isJidGroup = (jid) => !!jid?.endsWith("@g.us");
export const downloadContentFromMessage = async () => { throw new Error("no media in this scenario"); };
export const toBuffer = async () => Buffer.alloc(0);

const quiet = { trace() {}, debug() {}, info() {}, warn() {}, error() {}, fatal() {}, child: () => quiet, level: "silent" };

function repositoryOf(auth, logger = quiet) {
  const keys = real.addTransactionCapability(auth.keys, logger, { maxCommitRetries: 1, delayBetweenTriesMs: 1 });
  return real.DEFAULT_CONNECTION_CONFIG.makeSignalRepository({ creds: auth.creds, keys }, logger, async () => undefined);
}

/** What lib/Utils/logger.d.ts asks for. */
function checkLogger(logger) {
  if (typeof logger?.level !== "string") throw new Error("Baileys 7.3.1 needs a logger with a level");
  for (const name of ["child", "trace", "debug", "info", "warn", "error"]) {
    if (typeof logger[name] !== "function") throw new Error(`Baileys 7.3.1 needs a logger with ${name}()`);
  }
}

// The server the real socket talks to: listening before the bridge asks for a socket.
let answering = null;
if (socket) {
  const { WebSocketServer } = createRequire(scenario.socket)("ws");
  answering = new WebSocketServer({ host: "127.0.0.1", port: 0 });
  answering.on("connection", (client) => client.once("message", () => client.send(Buffer.from([0, 0, 0]))));
  await new Promise((done) => answering.once("listening", done));
}

const HISTORY = ["chats", "messages", "contacts", "pastParticipants", "syncType", "progress", "isLatest", "chunkOrder", "peerDataRequestSessionId"];
const FIELDS = {
  "messaging-history.set": HISTORY,
  "contacts.upsert": ["id", "name", "username", "lid", "phoneNumber", "notify"],
  "contacts.update": ["id", "name", "username", "notify", "verifiedName", "imgUrl"],
  "lid-mapping.update": ["lid", "pn"],
};

function check(name, data) {
  const unknown = [data].flat().flatMap((row) => Object.keys(row)).filter((field) => FIELDS[name] && !FIELDS[name].includes(field));
  if (unknown.length) throw new Error(`Baileys 7.3.1 sends no ${unknown} in ${name}`);
}

async function deliver(sock, name, data) {
  if (!buffer) {
    for (const listener of sock.ev.listeners(name)) await listener(data);
    return;
  }
  sock.ev.buffer();
  sock.ev.emit(name, data);
  sock.ev.flush();
  await Promise.all(sock.running.splice(0));
}

/** The real event buffer; what its listeners return is kept, so a step can wait for them. */
function realEvents(sock) {
  const ev = buffer.makeEventBuffer(quiet);
  const on = ev.on;
  ev.on = (name, listener) => on(name, (data) => {
    report({ event: name, fields: Object.keys(data) });
    sock.running.push(listener(data));
  });
  return ev;
}

async function play(step, sock, config) {
  if (step.emit) {
    check(step.emit, step.data);
    await deliver(sock, step.emit, step.data);
  } else if (step.sync) {
    // A history sync as process-message.js handles it: its pairs go into the library's store, then
    // the event goes out, and the event buffer passes on only the fields it knows. With "buffer"
    // the step is the decoded message from the phone, else what the library reads out of one.
    const read = buffer ? buffer.processHistoryMessage(step.sync, quiet)
      : { chats: [], contacts: [], messages: [], lidPnMappings: [], ...step.sync };
    if (real) await sock.signalRepository.lidMapping.storeLIDPNMappings(read.lidPnMappings);
    else for (const { lid, pn } of read.lidPnMappings) lidStore[userOf(lid)] = pn;
    if (!buffer) delete read.lidPnMappings;
    await deliver(sock, "messaging-history.set", read);
  } else if (step.pair) {
    // What messages-recv.js does with the two addresses of an incoming message.
    await sock.signalRepository.lidMapping.storeLIDPNMappings([step.pair]);
    await sock.signalRepository.migrateSession(step.pair.pn, step.pair.lid);
  } else if (step.wait) {
    await new Promise((done) => setTimeout(done, step.wait));
  } else if (step.log) {
    config.logger[step.log[0]](...step.log.slice(1));
  } else if (step.closed) {
    await deliver(sock, "connection.update", { connection: "close", lastDisconnect: { error: new Error(step.closed) } });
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

const userOf = (jid) => String(jid).split("@")[0].split(":")[0];
const lidStore = Object.fromEntries(Object.entries(scenario.lidStore || {}).map(([lid, pn]) => [userOf(lid), pn]));

export function makeWASocket(config) {
  checkLogger(config.logger);
  if (socket) {
    const sock = socket.makeWASocket({ ...config, waWebSocketUrl: `ws://127.0.0.1:${answering.address().port}` });
    sock.ev.on("connection.update", ({ connection }) => connection === "close" && setImmediate(() => report({ done: true })));
    return sock;
  }
  const sock = {
    running: [],
    user: scenario.user,
    authState: config.auth,
    signalRepository: real ? repositoryOf(config.auth, config.logger) : { lidMapping: { getPNForLID: async (jid) => lidStore[userOf(jid)] ?? null } },
    // The message is what the content alone makes, as in lib/Socket/messages-send.js: a send option
    // the library does not read changes nothing here either.
    sendMessage: async (jid, content) => {
      if (scenario.silent) return new Promise(() => {});
      if (!built) report({ sent: jid, text: content.text });
      else {
        const upload = async () => ({ mediaUrl: "https://example.com/file", directPath: "/file" });
        report({ sent: jid, message: await built.generateWAMessageContent(content, { upload, logger: quiet }) });
      }
      return { key: { id: "3EB0FAKE" } };
    },
  };
  sock.ev = buffer ? realEvents(sock) : new EventEmitter();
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
