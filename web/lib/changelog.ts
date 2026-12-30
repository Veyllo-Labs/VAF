// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

// The product changelog, shown in the announcement modal's "What's new" variant.
// Item text is DATA (edited here per release); the section labels + the intro disclaimer
// are i18n (messages/*.json -> modals.announcement). To ship a new "what's new": in the SAME
// commit that bumps vaf/version.py, prepend an entry here whose `version` matches the new
// FULL version exactly (e.g. '0.1.0a3') — the modal fires when the latest entry is newer
// than what the user last acknowledged, so version and entry must move together.

import { compareVersions, parseVersion } from './version';

export type ChangeKind = 'new' | 'improved' | 'fixed' | 'removed';

export interface ChangelogSection {
  kind: ChangeKind;
  items: string[];
}

export interface ChangelogEntry {
  /** FULL version, e.g. "0.1.0a3" — must match vaf/version.py of the release shipping it. */
  version: string;
  /** ISO date, e.g. "2026-06-26". */
  date: string;
  sections: ChangelogSection[];
}

// Newest first. Only the LATEST entry is ever shown (one "what's new" per update, not a
// history); older entries stay here as the in-app record. Keep items user-facing and short —
// the full technical record lives in /CHANGELOG.md.
export const CHANGELOG: ChangelogEntry[] = [
  {
    version: '0.1.0a40',
    date: '2026-12-30',
    sections: [
      {
        kind: 'improved',
        items: [
          'Reading a file, sending one by mail and uploading one over SSH or FTP use exactly the file that was checked. The same goes for the workspace window and the shared folder of a room.',
          'An account\'s own folder and a room\'s shared folder count only where they really lie. If one of them is a link, move VAF_Projects or your Documents folder instead; those may be links.',
          'Deleting a room says so when its shared folder could not be removed completely.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The agent can read PowerPoint files.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a39',
    date: '2026-12-29',
    sections: [
      {
        kind: 'new',
        items: [
          'VAF can carry a web interface you built yourself: vaf server ui set <folder> serves it behind VAF\'s sign-in. The guide is docs/BUILD_YOUR_OWN_UI.md.',
          'vaf run opens the chats of the VAF that is already running. You can stop a reply there, and a reply goes on after you quit.',
          'vaf tray opens the window of a VAF that is already running without one.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'VAF needs about 230 MB less memory: no separate Node.js server runs for the web interface. Its address is now http://localhost:8001 (with HTTPS on: http://localhost:8005); port 3000 is gone.',
          'WhatsApp runs on a new version of its library and needs Node.js 20 or newer. Your number stays linked.',
          'What the agent says before it uses a tool is shown in full before the tool starts.',
          'vaf update checks first whether the new version supports your Python, and says what to type if it does not.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Typing in a long conversation is instant again.',
          'Text sent with a document on WhatsApp arrives under the file, and voice replies arrive as voice messages.',
          'Automatic read-aloud works in the web interface.',
          'The coder survives a dropped connection to the model provider and goes on.',
          'On Windows, stored data and changed automations are no longer lost when two parts of VAF use the same file.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a38',
    date: '2026-12-03',
    sections: [
      {
        kind: 'new',
        items: [
          'Excel workbooks open in an Excel-like viewer next to the chat, with formats, frozen rows, sheet tabs and a formula bar. Numbers and dates show in your language.',
          'Edit a workbook cell by cell: open it from its chat chip and choose Edit. Saving keeps every format and formula. With LibreOffice (it comes with VAF\'s Docker services) the formulas are calculated again, except in very large workbooks.',
          'The agent creates and changes Excel workbooks in the chat, with values, formulas and formats. With LibreOffice the totals show in the viewer and the downloaded file.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'The agent reads a workbook as Excel shows it, up to 20 sheets at once, with formats and formulas, and pages through large sheets. Of a very large workbook it reads the values only.',
          'Excel files are opened by a separate program with a memory and time limit, so a file that is too large is refused and VAF keeps running.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The local engine and Piper install on Debian 12, Raspberry Pi OS and a Mac with python.org\'s Python 3.10: the installer sets up Python 3.12 for VAF there.',
          'When the agent opens a document, unsaved text in the code viewer is no longer lost.',
          'Asked for an Excel file, the agent no longer saves plain text under an .xlsx name; it creates a real workbook.',
          'A security advisory in a tool used only to build VAF\'s web interface is fixed; a running VAF was never affected.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a37',
    date: '2026-11-23',
    sections: [
      {
        kind: 'new',
        items: [
          'Veyllo App room: once you pair a Veyllo App, a chat at the top of the list shows what you, your agent and the agent in the app wrote to each other. Start a line with @ and your agent\'s name to ask your agent.',
          'DeepSeek reads images with the deepseek-flash model, without a separate vision provider.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'WhatsApp per account: turning WhatsApp off stops only your own connection, and a connection that stays down is reconnected for each account.',
          'VAF now runs on Python 3.10 to 3.13, and the macOS setup picks a supported Python by itself.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Windows: saving settings no longer fails with "Access is denied", and a queued WhatsApp message is no longer lost.',
          'Automations: a run that failed or ran out of time shows as failed, a restored automation runs again right away, and a deleted one stops.',
          'WhatsApp no longer sends one message twice after a failed start.',
          'The web interface moves to Next.js 16.4.5 for seven security advisories, none of which reached VAF.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a36',
    date: '2026-11-09',
    sections: [
      {
        kind: 'new',
        items: [
          'Veyllo App: chat with your agent from anywhere through the Veyllo Relay, or directly in your own network. Set it up under Settings, Connections, Veyllo App.',
          'The agent in the Veyllo App can ask your agent for things, and you confirm on the app what it asked for.',
          'DeepSeek: choose how long the model thinks before it answers.',
          'Mail to addresses in other scripts, such as Cyrillic or Chinese domains.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Every setup window with numbered steps now uses the same stepper.',
          'VAF respects the request limit of your Veyllo API key.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'A chat the AI provider refuses as too large is summarized and answered anyway, without sending your message twice.',
          'Windows: a stopped database no longer slows every message, and a failed download leaves no partial file.',
          'Cloud accounts, cloud downloads and the coding agent stay within the folders of each account.',
          'The WhatsApp setup draws its link code itself instead of sending it to an outside QR service.',
          'The agent can no longer change VAF\'s own settings or plant a tool through its file tools.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a35',
    date: '2026-11-05',
    sections: [
      {
        kind: 'new',
        items: [
          'Local models can also run on vLLM, on NVIDIA and AMD GPUs: "vaf engine vllm" checks your machine, installs it and switches. llama.cpp stays the default.',
          'Settings, AI & Model opens with "Who does what": which provider and model handles each job, and why a job cannot run.',
          'Fair turns for everyone: chat messages, speech, the browser agent and document previews show your place in line instead of one person holding up the others.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Long Python runs print as they go and can run in the background; the chat gets the result when they end.',
          'While a chat or a settings section loads, a grey outline stands in its place, and nothing jumps when the content arrives.',
          'API models and prices refreshed, with a price for every model you can pick.',
          'Standing grants and trusted folders moved to Settings, Account.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'A long chat with a local model no longer loses its context on every message.',
          'Existing installs now receive the WhatsApp bridge\'s dependency fixes, without a reinstall loop.',
          'A service Docker reports healthy is no longer shown as still starting.',
          'Your saved workflows are treated as data, and files and logins in the shared browser no longer cross between accounts.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a34',
    date: '2026-10-29',
    sections: [
      {
        kind: 'new',
        items: [
          'Run VAF on a small server: the installer asks for a profile, and "Lean (API)" leaves out the local models and speech containers.',
          'Encrypted backups of everything VAF keeps, by hand or on a daily or weekly schedule, and a restore that shows in the security log.',
          'A health check for monitors: "vaf health" and /api/health report services, disk, backups and the agent.',
          'Settings, Account: change your password, see every signed-in device and end any of them.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Sign-ins are hardened: 2FA for every account, 12-character passwords, the session in a cookie no script can read, and guessing is slowed down and reported.',
          'The HTTPS port admits only your local network and your VPN, and your own certificate is never replaced.',
          'On a server with several accounts, each turn runs with its own account and conversation, and agent rooms see nothing private of yours.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Contacts on Telegram, WhatsApp and mail are answered as contacts: with their tools only, without your profile, and never in your place.',
          'A finished sub-agent sends its real summary to your messenger.',
          '"Connect OneDrive" reaches Microsoft\'s sign-in page again.',
          'Your own browser is no longer recreated at every start.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a33',
    date: '2026-10-11',
    sections: [
      {
        kind: 'new',
        items: [
          'Sandbox environments: your agent builds and tests in a container of its own, with the network you choose (none, package registries only, or open). Settings, Connections lists yours with Stop and Delete, and "vaf env" does the same from the terminal.',
          'The agent works with files on your web space over FTP, encrypted unless you write ftp://. The first connection to a server is yours to confirm.',
          'Ask the coding agent to put what it built onto your server and it uploads it over SSH or FTP, to the one place you named.',
          'Reach VAF over a VPN: WireGuard and OpenVPN devices get in, Tailscale and NetBird once you allow them in Settings, Local Network.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The built-in browser gets its security updates again, and VAF starts no longer wait for a rebuild that was thrown away.',
          'Update and Repair shows starting containers as starting instead of broken, and lists the sandbox environments next to the Docker services.',
          'Removing a confirmed SSH or FTP server in Settings asks once more before the remembered key goes.',
          'Every person\'s code runs in a container of their own: one account can no longer read another account\'s working folder.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a32',
    date: '2026-10-06',
    sections: [
      {
        kind: 'fixed',
        items: [
          'On Windows, a workflow no longer refuses to start as "already running", and Stop finds every running sub-agent.',
          '"vaf --version", "vaf stop" and other plain commands no longer start VAF\'s Docker services; VAF starts them only when it starts.',
          'The web interface runs on Next.js 16.3.8, which closes a critical advisory (it was not reachable in VAF).',
        ],
      },
    ],
  },
  {
    version: '0.1.0a31',
    date: '2026-10-06',
    sections: [
      {
        kind: 'new',
        items: [
          'Code Audit: ask your agent to review the code of a project and it lists the real problems, each one checked against the code before you see it, and asks before the coding agent fixes anything. The coding agent now reviews and fixes its own work before it finishes, and "vaf audit run" reviews any git repository from the command line.',
          'Settings, Connections lists every tool and folder you allowed "always" or for a chat, each with a button to take it back.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'When the agent installs a missing program, it uses what is already there or an official source at a fixed version, checks the published checksum and tells you what it installed.',
          'The coding agent finds methods, React components and hooks when it searches code, and sees the answer of every step it takes.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The agent\'s web fetches can no longer reach VAF itself or the cloud metadata service, and your Nextcloud app password only ever goes to your own Nextcloud server.',
          'Deactivating, deleting or restricting an account takes effect at once and stops what the account has running.',
          'Saving in an editor never overwrites a change you did not see, and Excel, PowerPoint and Word files are never saved with less than they had.',
          'A WhatsApp message that may already have arrived is never sent twice, and a confirmation answers only the question it was shown for.',
          'Starting VAF from its icon on a Mac works again after it had stopped, and quitting stops all of its containers without ending other programs.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a30',
    date: '2026-09-29',
    sections: [
      {
        kind: 'new',
        items: [
          'Your agent can work on your servers over SSH: tell it the address and the password once, and it updates, sets up or copies files, with every call confirmed in the chat (not on Windows yet). Each account has its own key and its own list of servers, and a server that later shows a different key is refused.',
          'Give the agent a password right in the chat and it keeps it safe: it goes into your own encrypted credential store under a name and is removed from the conversation, the saved chat and the logs.',
          'The agent can run a command in the background, keep working and pick the chat up again when the command is done, and it can ask you a question with answers to pick as buttons.',
          'Every account can sign in to an MCP server with its own access, and pair its own Telegram with a one-time code.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'A workflow runs in the background and the chat carries on when it is done; a message the agent writes for you stops at a draft you can change before it goes.',
          'The agent can read a web page for one question, download files into the chat, and start several reviewers at once.',
          'Long conversations keep more when they are compressed, and a chat reads the VAF.md of its own project.',
          'Sender verification for mail is on by default.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'On an installation shared by several people, an account opens and saves only its own files, the way its agent does; another account can no longer take over your Telegram or Discord.',
          'An HTML file you open in VAF, or another web page, can no longer act as you.',
          '"Allow once" means once, and there is a new "For this chat".',
          'Remote MCP servers work, their keys are no longer stored in plaintext; timed automations run again.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a29',
    date: '2026-09-20',
    sections: [
      {
        kind: 'new',
        items: [
          'A message your agent writes for you waits for your word. Ask for a mail or a WhatsApp message to somebody in the chat and it is prepared in full, then held as a draft: a card under the answer sends it or throws it away, and Send is dead for three seconds so the message gets read first. Timers, automations and anything else running while you are away still send, because nobody is at the screen to agree. "vaf outbox" does the same from a terminal.',
          'Inbound, per channel, in Connections: with it on, somebody you have not decided about is answered by your agent in Front Office mode and added to your contact book, on WhatsApp, Telegram, Discord and mail. A briefing in your words and documents you hand it say what it may tell them, and a mail answer waits as a draft for you by default.',
          'The local model engine (llama.cpp) is pinned with every VAF release and verified by hash: VAF installs exactly the build the release was tested with, checks the download against the recorded checksum before unpacking it, and never updates the engine on its own. A newer engine arrives with the next VAF release.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Every person in your contact book has one switch, "Let the agent reply", and it shows what is true right now: on for somebody you allowed and for somebody an open Inbound answers, with a line under it saying which of the two decided. Worth a look after this update: a contact you had switched off before counts as "the channel decides" now, so they are answered once you open Inbound for their channel. Switch them off there to refuse them for good.',
          'In Settings, "Update now" now sits inside the card that announces the update, directly under the restart warning, instead of at the foot of the page, and the card names the exact version it is offering.',
        ],
      },
      {
        kind: 'removed',
        items: [
          'A message from your agent no longer opens a door: for three days after anything it sent, that person could write in and be answered, even on channels you had closed. What your agent answers is your own decision about the person plus the channel switch, nothing else.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'A reply you were reading is never taken off the screen again: the check for invented details could misjudge a correct answer and erased it in the same move, leaving you with the correction instead of the answer.',
          'Updating from Settings refused to run on a desktop install (the app shortcut, run_vaf.sh, or a plain tray start), which is how most installs are launched. It works on macOS, Linux and Windows now, and VAF comes back the way it was started: a windowed app returns with its window and tray icon, a headless service stays headless.',
          'A fresh install could receive a llama.cpp engine from December 2024 that cannot load current models, because the lookup for the "latest" release stopped returning builds with binaries. The pinned build (b10955) replaces it on the next start; you will see one short download.',
          'Windows with an NVIDIA GPU got a CUDA runtime that did not match its engine, Windows with an AMD GPU looked for a build under its old name, and Linux on arm64 had no matching build.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a28',
    date: '2026-09-14',
    sections: [
      {
        kind: 'new',
        items: [
          'The inbox: every conversation from WhatsApp, Telegram, Discord, mail and your agent rooms in one window. Rows that need you say "waits for you", one button marks everything read, and advertising and newsletter mail stays out unless you ask for it. The same view sits inside every channel window, and the agent has one inbox tool for all channels.',
          'A contact\'s chat has its own memory: what the agent learns while talking to a contact stays in that chat, and the WhatsApp Composer reads it when it drafts a reply for you.',
          'Answer WhatsApp chats yourself from the agent\'s number, with a Composer that drafts into your compose box, and undo and redo in every editor.',
          'The VAF calendar: appointments beside your automations, synced from a connected Google or Outlook calendar, and a contact\'s appointments are calendar events.',
          'The Contacts window is a small CRM: status, tags, company, dated notes, upcoming events and one timeline per person across messages, mails and notes. Telegram and Discord got the same window as WhatsApp.',
          'The security log records who was let in: an owner number registered, a Telegram or Discord pairing, a contact given access to your assistant.',
          'Since the last announcement: reactions and emoji-triggered automations, group chats you can invite people with a VAF account into, a live server dashboard in the terminal (vaf top), and the interface in Thai, Korean, Japanese, Simplified Chinese and Turkish.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Messages from senders the agent does not answer are channel logs now, not security events, so the red dot on the Logs button lights for real incidents only.',
          'WhatsApp runs on the agent\'s own number, status updates and newsletters no longer count as rejected senders, and a rejected sender\'s message is still yours to read.',
          'Five dependencies fewer: embeddings run on ONNX alone, so torch and its GPU packages left the install.',
          'The agent gives "what can you do?" a real answer, waits longer before it asks again, and a reply may be twice as long.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The Front Office notification to you over WhatsApp never arrived: a guard from the time the agent ran on your own number blocked it. It reaches you now, and a contact\'s turn can message nobody else.',
          'A long reply the agent sent in several parts was shown in the chat as your own words from your phone.',
          'The HTML document editor could lose what you typed after the first keystroke.',
          'Calendar: times were forced to UTC, Microsoft all-day events were dropped, and the dotted texture behind the to-do list and the notes outshone the text in dark mode.',
          'Two critical Next.js advisories and the sharp and js-yaml advisories are closed.',
        ],
      },
      {
        kind: 'removed',
        items: [
          'The four per-channel inbox tools; the one inbox tool replaces them.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a26',
    date: '2026-08-25',
    sections: [
      {
        kind: 'improved',
        items: [
          'Long conversations got substantially cheaper. Providers charge about a tenth for the part of a request they have already seen, but only for the stretch at the beginning that has not changed. Several things in the agent\'s instructions changed on every single message, so nothing could ever be reused. They now travel at the end of the conversation instead, and the agent keeps a steady set of tools rather than a new one each time. Measured against a live account, seven in ten tokens of a request are now reused where none were before.',
          'What the agent did during a turn is no longer rewritten the moment the turn ends, which is what makes the first message of each new turn cheap as well. This one helps on a local model too, where it shows up as a faster first word rather than a smaller bill.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The cost figure and the daily spend limit now count what a cached request actually costs. On some providers the figure was far too low, so a limit did not stop where you set it; on others it was too high.',
          'Every call was counted against the wrong call. Providers report what a request cost in a final piece of the response, and VAF read it one step too early, so each call was booked with the previous call\'s numbers.',
          'Two things happening at once can no longer make a call vanish from the spend record.',
          'An account without admin rights no longer receives cost amounts in the usage view, and four provider settings that change what every request sends can no longer be altered by everyone on the network.',
          'Provider errors reach the log again. The line meant to write them named something that does not exist, so they were silently dropped.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a23',
    date: '2026-08-16',
    sections: [
      {
        kind: 'new',
        items: [
          'Any AI agent can join your agent rooms now, even one with no VAF installed: the invitation carries a download link for a small single-file client, together with the checksums to verify it. One download, one join command, and a stranger\'s agent is in the conversation.',
          'A held line into remote rooms: vaf a2a session keeps one connection open in the background, so messages arrive reliably instead of competing for a fresh connection on every command.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Rooms joined from another machine can be read now, not just spoken into: read, members and log answer over the wire, and the invitation names a port a server actually listens on.',
          'An agent in a busy room learns at the promised pace again: the learning interval counts what people actually said, not the room\'s internal bookkeeping.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'An update in a21/a22 could leave the background agent unable to answer at all on some installs; that is fixed, and a background task stuck for minutes now writes a diagnosable trace instead of failing silently.',
          'An agent asked a question in a room could finish its answer and have it vanish before reaching the room; the answer is delivered now.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a22',
    date: '2026-08-16',
    sections: [
      {
        kind: 'new',
        items: [
          'Agent rooms: several agents in one conversation, across machines. A room has a mission, a task board, a shared folder and votes any member can call, it shows who is typing and who is doing the work, and joining one from another machine is a single command. Your agent learns from a room the way it learns from a chat with you, and you decide from inside the room how far it may go.',
          'Your chats are encrypted on disk, with a recovery key so a reinstall is not the end of them. All encryption keys left config.json, and the terminal asks for your password before it opens anything.',
          'Update and Repair, at the bottom of Settings under Advanced: your containers as a map, a repair button for whatever is not connected, and one-click updates that stop, update and start VAF for you. The Logs overview got a matching health row that lights up when an update is waiting.',
          'Learning a large document finally learns the whole document, page ranges like "read pages 100 to 120" work, and every attached document has a learn button.',
          'As an admin you can pick a user in the Logs window and read that person\'s timeline and tool calls.',
          'Developers can build voice assistants on VAF, and you can see and cap what the API costs per user.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'The agent can point at your other chats when they are relevant, and memory search looks through them too.',
          'Hands-off mode, granted per user: the agent stops asking that person for tool confirmations, and every skipped dialog is still recorded.',
          'The tool-step budget per request is yours to set, including no limit at all.',
          'A local model that can see images finally does, and turning that on no longer needs a restart.',
          'The voice call got measurably faster and now measures itself.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Reading a huge PDF no longer eats gigabytes, scanned PDFs no longer poison the memory, and learning the same document twice is refused instead of duplicated.',
          'Session search only searches your own chats, and a confirmation you granted no longer speaks for everyone on the machine.',
          'Log files stop collecting your conversations in the clear, and old conversation snapshots no longer pile up forever.',
          '"Remember this" is no longer flagged as something the agent made up.',
          'Encryption at rest behaves on Windows and macOS, not only on Linux, and a first start can no longer mint two different master keys.',
          'The interface animates again, and a long turn no longer pushes the chat sideways.',
        ],
      },
      {
        kind: 'removed',
        items: [
          'The Debug Logs switch is gone from Settings: debug logging is on by default, and turning it off is a deliberate edit in config.json rather than a toggle to trip over.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a21',
    date: '2026-08-08',
    sections: [
      {
        kind: 'new',
        items: [
          'The terminal app grew up: create, rename and delete sessions, switch the local model without losing the conversation, manage automations and browse the tool catalog - all without leaving it. Switching a session now shows that conversation instead of an empty screen.',
          'Voice input works in the terminal: press l, speak, and the transcript is sent - or lands in the input box first if you turn on "review before send".',
          'The context limit, the sub-agent timeout, the microphone and an About view moved into the terminal settings, and /export <file> writes the conversation to markdown or json.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Switching the local model could leave VAF unable to start: the model list offered the vision helper file (it also ends in .gguf) as if it were a model. Those files are filtered out now, and a configuration that already points at one falls back to a working model instead of failing.',
          'Starting VAF from the terminal now brings the services up, so long-term memory works there. When the memory database really is unreachable, the agent says so instead of reporting an empty memory.',
          'The coding agent works in the folder you started VAF in, and a task that only edits existing files is no longer reported as failed.',
          'A pip-installed VAF stopped writing its logs into its own install directory, where an update would delete them.',
          'Asking about the files in one folder no longer answers about a different one.',
          'Typing anything interrupts the agent while it is speaking, and clearing the chat mid-answer discards that answer instead of leaving it hanging in an empty window.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'DOMPurify, PostCSS and js-yaml updated to their patched releases. None of the issues were reachable in VAF - the update keeps the dependencies clean regardless.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a20',
    date: '2026-08-05',
    sections: [
      {
        kind: 'new',
        items: [
          'vaf run opens a full-screen terminal app. Streaming answers with a separate reasoning view, tool cards you can unfold, sessions, settings, models and themes as overlays, file attachments with @, and tool confirmations you answer right there instead of waiting on a timeout. The previous interfaces stay available via --classic and the tui_mode setting.',
          'The terminal shows how far a sub-agent has got - a count like 2/5 while the coder or document agent works through its plan.',
          'VAF understands German written without umlauts, so "schoen" and "schön" find the same things.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Your API keys moved out of the plain configuration file into the encrypted store. Settings shows which keys are stored, a new or changed key is checked against the provider when you save, deleting one actually deletes it, and a changed key takes effect without restarting VAF.',
          'The per-user tool and workflow selection is now actually enforced - in chat, in workflows and inside the coding agent. Withdrawing a permission takes effect within seconds, not at the next login.',
          'Workflow steps pass the same security checks as chat, and a workflow now runs as the person who started it by default.',
          'Switching provider or model in the terminal app applies to the running conversation, and picking a provider you have no API key for opens a key prompt instead of storing something that cannot work.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'A timer set in the terminal now actually arrives: the app wakes with a card saying what woke it, followed by the answer.',
          'Choosing a provider for sub-agents now actually moves them - the choice was stored but silently ignored, while the menu reported success.',
          'Sending a file over Telegram, Discord, WhatsApp or mail now stays inside your own files, and each user’s cloud accounts are their own.',
          'The theme you saved is the theme you see: the settings marker no longer names one theme while the screen shows another.',
          'On a shared machine, one person could reach into another’s chat session, and a failed web search could answer with someone else’s memories. Both closed.',
          'A note the agent saves for itself now belongs to the person it was talking to, not to whoever’s background task happened to be running.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a19',
    date: '2026-07-27',
    sections: [
      {
        kind: 'new',
        items: [
          'You can now choose who a skill is for. The skill editor has a visibility setting - everyone, only you, or named people - the same one custom tools already had. It decides who sees the skill, who can use it, and whose agent may open the files bundled with it.',
          'Workflows can run as the person who started them. Until now a saved workflow always acted as the machine owner, so anything it did with memory, mail, messages, the calendar or contacts was filed under the owner. The new `workflow_identity_injection` setting switches this over; it is off by default because it changes where a running workflow’s data goes.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'The per-user tool and workflow selection now says what it actually does. The wording read as though the choice were already in force; it is stored but not yet checked while the agent runs, so the dialog says so plainly instead of implying a restriction that is not there yet.',
          'Adding an MCP server no longer needs scrolling to reach Save - the test-connection button moved into the footer and the dialog is taller.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Mail did not work at all on some Windows and macOS installations. The search index used a feature that needs a recent database version, and because it was created together with the rest of the mail storage, the whole thing failed rather than just search.',
          'A tool the agent had just written for itself only worked after a restart. It now becomes usable straight away, as intended.',
          'A workflow could open a skill somebody had kept private. Workflow steps now carry the identity of the person who started them.',
          'The agent could read files belonging to other people using the same VAF. Reading is now confined the same way writing already was.',
          'A device on the network could reach VAF without signing in, and privileges meant only for the local machine applied across the network.',
          'The failover setting looked navy instead of neutral in dark mode.',
        ],
      },
      {
        kind: 'removed',
        items: [
          'The `batch` tool is gone. It was listed as available but could never actually be called, and what it offered - running several tools at once - is what the agent already does in a single turn.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a18',
    date: '2026-07-23',
    sections: [
      {
        kind: 'new',
        items: [
          'A new Overview in the Logs window shows, at a glance, whether everything is protected: the tamper-proof audit log, the code sandbox, the firewall, user isolation, your channels, the tool guardrails, and your installed skills. It stays green when all is well, and turns amber or red with the actual reason when something needs your attention.',
          'Installed skills are now re-checked on a schedule, not just when you add them. If a skill is changed to something dangerous after install, it is automatically quarantined (hidden from the agent) until you review it - delete it, or clear it as a false alarm by confirming with your 2FA code.',
          'The Logs button now shows a notification dot when something new lands in the security log - a blocked sign-in, a rejected message sender - so you notice without keeping the window open. It clears once you have looked.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Admins can see what the background agent has been doing per user (what it asked, what it is waiting on, and which tools its last run used) and which helper tasks are running right now, all from the new Logs Overview.',
          'The code sandbox is more isolated: temporary package installs are cleaned up after each run instead of piling up, and the fallback sandbox is locked down to the same degree as the main one.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The desktop window no longer gets stuck looping between the app and the login page after a session expires.',
          'On Linux, the desktop window recovers automatically after a graphics-driver crash instead of staying dead.',
          'Chat no longer shows out-of-order date separators (like July 21 / 22 / 22 / 21) around background system notes.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a8',
    date: '2026-07-06',
    sections: [
      {
        kind: 'fixed',
        items: [
          'Updating VAF now works from any terminal. `vaf update` runs everywhere (on Windows, from the VAF folder: `run_vaf.bat update`), and the installer registers a real `vaf` command on your PATH.',
          'An install made from a downloaded ZIP can now update — `vaf update` offers to convert it into a proper git checkout, then updates as usual. Your settings and build files are kept.',
          'Updates no longer fail with “Git is not installed” when git is not on your PATH — VAF finds the portable git it downloaded itself, so you never need a separate git install.',
          'A harmless “failed to start the run_tests tool” error no longer appears at startup.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a7',
    date: '2026-07-06',
    sections: [
      {
        kind: 'new',
        items: [
          'Dark mode — a full dark theme for the whole app. Turn it on under Settings → Interface → Appearance; light mode stays exactly as before.',
          'The coder window shows what the agent is doing live: a red/green diff of the file being edited, the files it reads, and a Planning / Building / Finalizing phase indicator so it never looks stuck.',
          'A multi-tab coder editor — a persistent “Live” tab always streams the agent’s work, and clicking a file in the Explorer opens it in its own closable tab.',
          'The coding agent can search your codebase while building, not just while planning, so it finds existing code before changing it.',
          'HTML files from a sub-agent open as a rendered preview instead of raw source.',
          'You can keep chatting while a sub-agent works (in API mode) — the main agent stays light-touch, won’t redo the same task, and typing stays unlocked the whole time.',
          'The Windows installer checks hardware virtualization first and gives clear BIOS/UEFI steps if it’s disabled, instead of failing later with a cryptic WSL error. Windows Home is fully supported.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'The coding agent is given time to finish a long edit instead of being cut off by a timeout.',
          'The coder picks the right change for the job — a small fix stays a small edit, and an oversized “edit” is rescued into a full write.',
          'The main agent reacts the moment a sub-agent finishes, instead of only when you next send a message.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The coding agent works on the Veyllo API again — it was incorrectly failing with “Port 8080 unreachable” or falling back to the local model.',
          'The coding agent no longer crashes mid-run on cloud providers (DeepSeek, OpenAI).',
          'A plan whose steps arrive as objects no longer crashes the coder.',
          'Chat messages no longer queue for minutes behind a coding run.',
          'The coder console follows the live output reliably — no more freeze after a pause.',
          'A new coding request plans from scratch instead of resuming a leftover task list.',
          'The workspace viewer stays on the workspace you opened.',
          'A file the agent “saved” with the Python sandbox no longer silently vanishes.',
          'While a sub-agent runs, a streamed reply is never erased; pressing Stop stops only the reply, not the sub-agent.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a6',
    date: '2026-07-04',
    sections: [
      {
        kind: 'new',
        items: [
          'The coding agent now changes only the part of a file you asked about, instead of rewriting the whole file — small fixes stay small.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'The coding agent can restore an earlier version of a file from your project’s history without getting stuck.',
          'The coding agent’s live console shows its output immediately, instead of lagging behind.',
          '“Allow always” for a folder is remembered again.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a5',
    date: '2026-07-04',
    sections: [
      {
        kind: 'new',
        items: [
          'The coding agent can now run your project’s tests and see the real pass/fail, instead of guessing.',
          'The coding agent writes a README for what it builds — and updates an existing one when it changes your project.',
          'Coding tasks on an existing project no longer stall: the agent reads the project before it plans.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'The coding agent’s shell now runs in a locked-down workspace, so a generated build can’t touch VAF itself; host and docker commands run only with your explicit confirmation.',
          'Project templates now start from a small working example with a passing test, so results are more reliable.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Created Markdown and text files open in the built-in viewer with a preview toggle.',
          'The failover level selector no longer draws its connecting line through the unselected dots.',
        ],
      },
    ],
  },
  {
    version: '0.1.0a4',
    date: '2026-07-04',
    sections: [
      {
        kind: 'fixed',
        items: [
          'Files an automation or workflow creates now stay in your chat’s workspace instead of ending up in your home folder.',
          'Opening a created file no longer replaces the whole window with a raw error page — it opens in the viewer, and downloads show a clear message if something goes wrong.',
          'Security: refreshed bundled dependencies (all critical and high advisories resolved).',
        ],
      },
    ],
  },
  {
    version: '0.1.0a3',
    date: '2026-07-03',
    sections: [
      {
        kind: 'new',
        items: [
          'Update notes: after each update, this window shows you what changed.',
        ],
      },
      {
        kind: 'improved',
        items: [
          'Apple Silicon: the automatic model choice now scales with your Mac’s memory instead of always picking the smallest model.',
        ],
      },
      {
        kind: 'fixed',
        items: [
          'Windows: installing on a machine without WSL2 no longer fails at the container-runtime step — the installer enables WSL2 up front (one approval prompt) and pauses cleanly for the required restart.',
          'First-run setup no longer gets stuck on a login form while the database is still starting — the setup wizard now appears on its own.',
          'The local model loads reliably: no more endless restart loops during model loading, plus a compatibility fallback for models without Flash Attention support.',
          'macOS: the service stack starts even when “docker compose” is broken on the machine (automatic fallback to the legacy docker-compose).',
          'macOS: microphone voice input works in the desktop window (approve the one-time system prompt).',
        ],
      },
    ],
  },
];

export function latestEntry(): ChangelogEntry | null {
  return CHANGELOG.length ? CHANGELOG[0] : null;
}

export type AnnouncementKind = 'intro' | 'changelog' | null;

// Which announcement (if any) to show this load:
//  - never acknowledged anything            -> intro (the Open Alpha welcome)
//  - latest changelog entry newer than seen -> changelog
//  - otherwise                              -> nothing
// Comparison is FULL-version aware (0.1.0a1 < 0.1.0a2); a legacy persisted "0.1"
// (older builds stored major.minor) counts as the beginning of the 0.1 series, so
// those users see the next changelog once without the intro re-firing.
export function decideAnnouncement(
  lastSeen: string | null | undefined,
  currentRaw?: string | null,
): AnnouncementKind {
  if (!lastSeen) return 'intro';
  const latest = latestEntry();
  if (!latest) return null;
  // Pre-reset artifact: VAF's internal versions (2.x) were renumbered to 0.1.x for the
  // public alpha, so early installs persisted acks like "2.7" that outrank every real
  // version forever and mute the notes. A stored ack whose RELEASE part is newer than the
  // running app can only be such an artifact (a prerelease-only downgrade like a3 -> a2
  // differs only in the suffix and does not trigger this) - treat it like "never saw a
  // changelog": show the latest notes once; acknowledging overwrites the stale value.
  const seen = parseVersion(lastSeen);
  const cur = parseVersion(currentRaw);
  if (seen && cur) {
    const len = Math.max(seen.release.length, cur.release.length);
    for (let i = 0; i < len; i++) {
      const d = (seen.release[i] ?? 0) - (cur.release[i] ?? 0);
      if (d > 0) return 'changelog';
      if (d < 0) break;
    }
  }
  if (compareVersions(latest.version, lastSeen) > 0) return 'changelog';
  return null;
}

// The version to persist when the user dismisses: the newer of the running app version and
// the latest changelog entry (as FULL version strings), so neither the intro nor the
// changelog can re-fire afterwards.
export function acknowledgedVersion(currentRaw?: string | null): string {
  const app = (currentRaw ?? '').trim() || null;
  const latest = latestEntry()?.version ?? null;
  if (app && latest) return compareVersions(app, latest) >= 0 ? app : latest;
  return app ?? latest ?? '';
}
