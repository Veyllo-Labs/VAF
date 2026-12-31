# Mobile UI - Conventions & Patterns

How the VAF web UI behaves on phones, and the rules to follow when adding or
changing UI so mobile keeps working without ever touching the desktop view.

## Core principle: desktop stays, mobile is layered on top

The desktop (and the QtWebEngine tray app, which is `pointer: fine`) layout is
the source of truth and must render **byte-for-byte unchanged**. Every mobile
adaptation is *additive* and gated so it only applies on small/touch viewports:

- Tailwind responsive variant `max-md:` (matches `< 768px`). This is the primary
  tool - append `max-md:*` utilities; never remove or change the base classes.
- The runtime hook `useIsMobile()` (`web/hooks/useIsMobile.ts`, SSR-safe, breakpoint
  768px) - for cases that need a JS branch (e.g. rendering different DOM, not just
  different styles). It returns `false` during SSR/first paint, then updates.
- `md:hidden` / `hidden max-md:flex` to show an element on exactly one of the two.

Rule of thumb: if a change is not behind `max-md:` / `isMobile` / a `md:` toggle,
it changes desktop - that is a regression, not a feature.

Breakpoints in use: `md` = 768px is the mobile cutoff almost everywhere. A few
older screens (e.g. the Memory full page, some dashboards) split at `lg` = 1024px;
match whatever the file already uses.

## The held-send card

What the agent prepared and nobody has sent (`web/components/outbox/HeldSendCard.tsx`). It is
not a banner: it sits under the turn that wrote it, so on a phone it follows that turn's answer,
which the actions timeline drops below the avatar row at full width; the card's rail offset
(`pl-[26px]`, which lines it up with the tool windows on a desktop) is `max-md:pl-0` for the
same reason. A draft with no turn on screen takes the chat's last row (`UnplacedDrafts`), which
brings the bot-row wrapper along itself: `w-full max-w-[85%] max-md:max-w-full`, the message
column's own rule, with the avatar gutter hidden on a phone (`max-md:hidden`), so the card uses
the full width there too. The card's insides stack by construction (a column of short rows),
the text field grows with the text instead of scrolling, and the buttons wrap
(`flex-wrap`) when the "take the change back" link joins them on a narrow screen.

## The screenshot strip

The row of check pictures under a turn (`web/components/chat/ShotStrip.tsx`, see Working
screenshots in [WEB_UI.md](WEB_UI.md)). On a phone it is a native touch swipe:
`overflow-x-auto` with `overscroll-x-contain` and no scroll snapping, so a sideways swipe at the row's end does not
pull the page or trigger the browser's back gesture, and no `touch-action` is set, so a
vertical swipe on the row still scrolls the chat. The arrow buttons are a desktop affordance
(`max-md:hidden`); the soft edge alone shows that the row goes on. The thumbnails are
`max-md:h-[60px] max-md:w-[96px]` instead of 112x70: at 390px three full ones filled the row
exactly and the fourth did not show at all, so nothing said there was more. The strip follows
the answer, which the actions timeline drops below the avatar row at full width. A chat
without check pictures renders exactly as before on every width.

## The workspace window and the document editors

On a touch device (`pointer: coarse`) the workspace window's buttons (Back, Refresh, Upload,
Close, the entries of the long-press menu, Cancel and Delete in the confirmation) and every
control of the two document toolbars (`NativeDocxEditor.tsx`, `DocumentEditor.tsx`) are 44 px
high through `.touch-target`; a select or a text field uses `.touch-height`, which keeps its own
width. An icon alone in such a button carries `[&>svg]:mx-auto`, because the icon is a block and
would stay at the left edge of the wider button.

At 44 px the format tools would take four rows of a phone. Below `md` they are one row that scrolls
sideways (`TOOLBAR_TOOLS`), and Save, Print and PDF stay in view in the row under it. From `md`
up the same element is `display: contents`, so the desktop toolbar is laid out as before.

Two things stay smaller. The buttons a workspace tile shows on hover are invisible until then, and
a larger invisible Delete beside a file name would be pressed by mistake; the long-press menu holds
what a folder's do. The parts of the folder path share one line and shrink with it; Back does the same step.
Below `md` the item count beside the path is hidden, so the path has its room.

## The document viewer's preview place

While an Office document waits for its preview, the viewer's header (`DocumentViewer.tsx`)
shows "Waiting for the preview: place 2, about 1 s" in place of the index label.
The header is `h-12`, and an ancestor clips with `overflow-hidden`, so a status row that wraps
loses the title above it: measured at 390 px, the wrapped row cut off "Document Viewer", and
with a long file name also the name itself. With a notice the row is therefore `flex-nowrap`,
the notice truncates (`min-w-0 truncate`, full text in its `title`), and below `md` the
separator, the "Attachments" chip and the file name are `max-md:hidden`, which leaves the dot
and the notice. Without a notice the row keeps its old classes, so the desktop is unchanged;
the same wrap still clips the title of the plain "Ready" row at 390 px, as it did before.

A document shown as text (no page, or the page could not be loaded) lies on a sheet with 25 mm of
margin; below `md` it is `max-md:p-4`, because the desktop margin left 100 px for the text at
390 px and the button of the notice above it stood out of its box. That button is a `.touch-target`.

The page's passing toast (`downloadToast` in `page.tsx`: model download, speech busy, the
preview busy notice) is `fixed left-1/2 -translate-x-1/2` with no width, so a fixed box at
`left: 50%` only had the right half of a phone as room: the 70-character preview notice
measured 195 px by 126 px at 390 px. Below `md` it is `max-md:w-[calc(100vw-2rem)]
max-md:max-w-none`; the desktop toast is unchanged.

## The Veyllo App window

The pairing window (`web/components/connections/VeylloAppSetupWizard.tsx`) sits in the shared
setup-window frame, `web/components/connections/SetupWizardShell.tsx`: on a desktop the Discord
window's `max-w-2xl` panel (672 px) with the numbered steps under its header, capped at the
screen's height less 2rem (`max-h-[calc(100dvh-2rem)]`) with the body scrolling between the header
and the footer; below `md` the full-screen sheet of the pattern below, with the header, the steps
and the footer fixed (`shrink-0`) and only the body scrolling (`max-md:flex-1 max-md:min-h-0`).
The footer holds Back on the left and the step's action on the right (Next, Show QR code, New
code, Done); on the code step the 2FA field stands before Show QR code, and below `md` above it,
both as wide as the space beside Back. The QR code is `w-64 h-64`, 256 px, which leaves room on a 390 px screen after the
sheet's padding; the Veyllo Relay / Local switch is a two-column grid over the full width, and the
confirmation's fingerprint drops from `text-2xl` to `max-md:text-xl` so its four groups stay on
one line. The confirmation's Yes and No stack (`max-md:flex-col`), the code field takes the full
width like the token field under Account, and the two cards of the first step stack
(`grid-cols-2 max-md:grid-cols-1`).

## The agent window on a narrow screen

Below `lg` (1024 px) the dock (coder, research, browser, the viewers) does not sit beside the
chat: a pill above the composer ("Open", `lg:hidden`) opens it as a full-screen sheet
(`max-lg:fixed max-lg:inset-0 max-lg:z-[70]`, `subAgentSheetOpen` in `page.tsx`). Its back
chevron (its label is the translated `common.back`, `top-2 left-2`) sits exactly over the header's Menu
button, so the sheet must be easy to leave. Two ways close it, and both close only the sheet:
the window keeps its state and the pill opens the same window again.

- The back chevron.
- Escape, through the shared Escape ladder (`useEscapeLayer` at level 70, the sheet's z-index).
  The layer is gated on `useIsMobile('not all and (min-width: 1024px)')`, word for word the
  query Tailwind 3 writes for the sheet's `max-lg:` classes, so the two agree at every width,
  a fractional zoomed one included (a `max-width` cut below 1024 px would leave a sliver with
  the sheet and no layer, and the `width < 1024px` range form needs Safari 16.4 or newer).
  From `lg` up nothing is registered and the desktop dock's Escape
  behaviour is untouched (the code viewer in the dock still closes on Escape there). Before,
  nothing but the chevron closed the sheet: after Escape the chevron stayed over the Menu
  button and took its tap (measured at 390 px, light and dark).

Inside the sheet the ladder answers before the code viewer's and the agent window's own
Escape listeners, so below `lg` Escape on a sheet showing the code viewer closes the sheet,
not the viewer: it is the chevron's action, it closes nothing the person was working in, and
one rule holds for the whole sheet. The same holds for the window's idle context menu, which
closes on the next tap anywhere, for the name field of a new folder in the coder's file
tree, which keeps its draft and is cancelled with its own button, and for the code editor's
own popups (find, suggestions), which the ladder's capture-phase listener reaches first: they
stay open, and the editor's own close buttons or a click elsewhere end them. Without a keyboard,
on a phone, none of this arises.

## The spreadsheet viewer

The workbook viewer (`web/components/SpreadsheetViewer.tsx`, see section 7b of
[WEB_UI.md](WEB_UI.md)) lives in the dock, so below `lg` it is the full-screen sheet above.
Its dark header carries `max-lg:pl-12`, so the sheet's back chevron at `top-2 left-2` sits
beside the file name instead of over it. **Full screen** is `max-lg:hidden`: the sheet already
is the whole screen. The **Download** label is `max-md:hidden`, which leaves the icon (its
`title` names the file), so the name keeps its room at 390 px. Close, Download and Add to chat carry `.touch-target` (44 px on a
touch screen only), and the tab strip is `max-md:h-11`. The grid and the sheet tabs
scroll with the finger (`overflow-auto`, `overscroll-contain`, so a swipe at the grid's edge
does not pull the page); the row numbers and column letters stay put while it scrolls, as on
a desktop. Inside the Document Viewer the embedded variant has no header of its own, only a
toolbar line, which wraps nothing at 390 px. The chat's green workbook chip is the same on
every width. Every mobile difference is `max-md:`, `max-lg:` or touch-only
(`.touch-target` sits under `pointer: coarse`), so the desktop is unchanged.

The grid fills its box with empty rows and columns below and right of a short sheet, as on a
desktop, so on a phone more empty grid shows under a small table than before. Inside the
Document Viewer a workbook card has no page width cap any more and is as tall as the panel
measures; a 390 px screen was always narrower than that cap (896 px), so nothing else changes
there. The room kept free beside a workbook card for the open document list starts at `lg`:
on a phone the list lies over the card as before. The line about calculated values under the grid wraps like the other notes.

The Spreadsheet Editor (section 7c of [WEB_UI.md](WEB_UI.md)) is the same grid. A tap on the
selected cell edits it, because a double tap is unreliable on a touch screen; the formula bar
is an input and takes the on-screen keyboard as well. The **Edit** and **Save** labels and the
**Unsaved changes** text are `max-md:hidden` (the icons, the dot and their `title`s stay; the
unsaved state is still read to a screen reader), and so is the `XLSX` badge while editing, so
the file name keeps a few characters beside eight touch targets at 390 px. Undo and Redo are
icons on every width, and every button carries `.touch-target`. The dismiss button of the
notice after a save sits on its first line in a box of the line's height, and its 44 px tap
area is laid over the row, centred on that box, so the one-line notice stays one line tall.
The desktop is unchanged.

## The Word editor

The sheet in `NativeDocxEditor.tsx` is 210 mm wide (794 px), so on a phone only its left part
showed. Under `useIsMobile()` the pages are scaled to the width of the scroll area (a
`ResizeObserver` follows a turned phone), about 0.47 at 390 px, and the padding around them is
`max-md:p-2`. Text is small at that size, so a `md:hidden` toolbar button switches to the
original size (the desktop's view, with sideways scrolling) and back to the whole page.

The scale is CSS `zoom` on the preview element, not a transform: `zoom` shrinks the layout box
too, so no empty space is left to scroll. It is on that element only. Print and PDF take the
element's content, and the page breaks are measured in a host outside it, so neither is scaled.
Off a phone no `zoom` is set at all.

## The code viewer and the custom tool editor

The Code Viewer (`web/components/CodeViewer.tsx`, section 7 of [WEB_UI.md](WEB_UI.md)) lives in
the dock, so below `lg` it is the full-screen sheet above, like the spreadsheet viewer. Its
header is one row: language badge, file name, LIVE, Saved, the Markdown Source/Preview toggle,
Undo, Redo, Save, Download, Reload and Close. At 390 px that row left the file name 31 px for a
`.py` file and nothing at all for a Markdown file in preview or a file with LIVE on, and the
sheet's back chevron covered the badge. Now:

- The header carries `max-lg:pl-12`, the spreadsheet viewer's rule, so the chevron sits beside
  the first header item instead of over it.
- The language badge is `max-md:hidden`: the extension in the name and the path in the footer
  say the same.
- The **Source**/**Preview**, **Save** and **Download** labels are each in a
  `<span className="max-md:hidden">`. The icons stay. Each of the three buttons carries the
  word the desktop shows as its `aria-label`, so its accessible name is the same on every
  width: a `title` alone shows no tooltip on a touch screen. The titles (`Save (Ctrl+S)`,
  `Download file`, the toggle's two, all from the `fileViewer` and `spreadsheet` catalogues) stay as the hover hint.
- **LIVE** and **Saved** keep their words: a pulsing dot alone does not say what it means.
  Undo, Redo, Reload and Close stay as they are, because a phone without a keyboard needs them.
- On a touch screen every button in the header is 44 px high. The Markdown toggle, Save, Download
  and Close are 44 px wide as well (`.touch-target`); Undo, Redo and Reload carry `.touch-height`
  and stay 22 px wide, because with all of them at 44 px the name would keep under 10 px with
  LIVE on. Below `md` the header's gap is `max-md:gap-1`, which gives the name 28 px more. In the
  HTML viewer Download and Close are 44 px wide too, the
  Preview and Source halves are wider by their words, and Download is the icon alone below `md`.

Measured in headless Chromium with touch at 390x844 and LIVE on, the file name has 73 px
(`demo.py` is whole) and 77 px for a Markdown file in preview, and the header does not overflow. Below `md`
the save state is shown by the Save icon's opacity (dimmed while nothing is unsaved) and the
footer's "Unsaved changes".

The custom tool editor (`web/components/settings/CustomToolEditor.tsx`, Settings, Tools) is
already a full-screen sheet below `md`. Its Visibility column (`w-64`) used to stay beside the
code and left Monaco 134 px. It now follows the two-pane pattern below: the body row is
`max-md:flex-col max-md:overflow-y-auto`, the code column `max-md:min-h-min` (both explained
in the paragraph on a phone held sideways below), and the Visibility panel goes under the
code with `max-md:w-full max-md:max-h-[38vh] max-md:border-l-0 max-md:border-t` (it scrolls
inside its 38vh). Measured at 390x844, Monaco is then 390 x 498 px with Visibility closed (the
default), 390 x 380 px with it open and 390 x 468 px in create mode. The header is compact
(`max-md:px-4 max-md:gap-3`, the title `max-md:min-w-0 max-md:truncate`, the close X
`max-md:shrink-0`), so a 40-character tool name truncates and the X stays on the screen; the
heading's `title` holds the whole name.

The footer is one 56 px row on a desktop, with the server's error beside Cancel and the save
button. At 390 px the translated labels ("Create Custom Tool", "Änderungen speichern") left the
error a 66 px column: five lines in 56 px, with "No BaseTool subclass found in the code." cut
off at the screen's edge. Below `md` the footer now wraps (`max-md:h-auto max-md:min-h-14
max-md:flex-wrap max-md:gap-y-2 max-md:py-2 max-md:px-4`), the error column takes a row of its
own (`max-md:mr-0 max-md:basis-full`) and the buttons stay on the right (`max-md:ml-auto`).
Measured at 390 px in English, German and Thai, the error is one line 358 px wide and the
footer 77 px. Without an error the column is gone (`max-md:empty:hidden`, kept behind its prefix
so an empty column still holds the buttons to the right on a desktop) and the footer stays
56 px.

A phone held sideways is below `md` too, and short: at 568x320 the body between the header and
the footer is 200 px, and the rows above the code (Bundle, Undo/Redo, the name field in create
mode) plus the Visibility panel took all of it, leaving the editor 0 px. So the code keeps a
floor of 10rem (`max-md:min-h-[10rem]` on the editor's box), the code column's floor is its
min-content (`max-md:min-h-min`) and the stacked body scrolls (`max-md:overflow-y-auto`) to the
panel. The editor's box also carries `max-md:[contain:size]`: without it the editor's last pixel
height counts as the column's min-content, and after a rotation the column never gives it back
(measured: 390x667 turned to 667x390 kept 321 px of code). Measured at 568x320 and 667x375,
the editor is 160 px tall and takes typing in edit mode, with Visibility open and in create
mode; on a portrait phone nothing changes, because the column is taller than its floor there.

Every class is `max-md:` or `max-lg:`, so the desktop is unchanged.

## The skill and workflow editors

The two editors (`web/components/settings/SkillsEditor.tsx`, `WorkflowCreator.tsx`) are the
full-screen sheet on a phone. Their footer is a fixed `h-16` row: on the left the note on a
shipped skill or the delete confirmation, on the right Cancel and the save button. In the
interface language that row did not fit at 390 px: the shipped-skill note wrapped to 109 px
(English) and 157 px (German) inside the 64 px footer, so its second half was cut off at the
screen's edge and the Japanese and Korean buttons beside it broke after every character, and
the German delete confirmation pushed the save button off the screen (459 px of content in
390). Below `md` the footer now grows and wraps (`max-md:h-auto max-md:min-h-16
max-md:flex-wrap max-md:gap-y-2 max-md:py-2`): the left column takes a row of its own
(`max-md:w-full`) and hides when it is empty (`max-md:empty:hidden`, behind the prefix: an
empty left column has to keep its place on a desktop, or the buttons of the create mode move
to the left), and the buttons stay on the right (`max-md:ml-auto`). The workflow editor's
header put the German Import and Export labels next to the title, which pushed Close out of
the card (3 px at 390, 33 px at 360). Their labels are in a `<span className="max-md:sr-only">`:
a phone shows the icons, a screen reader still reads the label, and each button keeps its
`title`. Every class is `max-md:`, so the desktop is unchanged (pinned in
`tests/test_skill_workflow_editors_i18n_web.py`).

## Reusable patterns (copy the class strings)

### Full-screen sheet (modals / dialogs with real content)

A content modal (form, editor, list, viewer) fills the viewport on a phone instead
of floating as a centered card.

- Overlay (`fixed inset-0 ... flex items-center justify-center p-4`): append `max-md:p-0`
- Shell (`... max-w-* [max-h-[90vh]] rounded-2xl border ... flex flex-col overflow-hidden`):
  append `max-md:max-w-none max-md:h-[100dvh] max-md:max-h-none max-md:rounded-none max-md:border-0`
  (add `max-md:mx-0` if it has an `mx-*`; `max-md:max-h-none` neutralises a `max-h-[Nvh]` cap)
- Header / footer bars: append `max-md:p-4 max-md:shrink-0`
- Scrolling body: append `max-md:flex-1 max-md:overflow-y-auto max-md:p-4`
  (if the body lives inside a `<form>`, the form also needs
  `max-md:flex-1 max-md:flex max-md:flex-col max-md:min-h-0`)

Leave **small confirm / alert / loading dialogs** as centered cards - do not make a
"Delete?" two-button dialog full-screen. Only sheet things with substantial content.

### Off-canvas drawer (a left sidebar / section nav)

Used for the chat sidebar and the Logs section nav. Keeps the sidebar's structure
intact; it just slides in over a scrim on mobile.

- Sidebar element:
  `max-md:fixed max-md:inset-y-0 max-md:left-0 max-md:z-50 max-md:w-64 max-md:shadow-2xl max-md:transition-transform max-md:duration-300`
  plus `drawerOpen ? "max-md:translate-x-0" : "max-md:-translate-x-full"`
- A hamburger button (`hidden max-md:inline-flex`) in the header opens it.
- A scrim sibling: `fixed inset-0 z-40 bg-black/40 md:hidden`, click closes.
- Close the drawer on selection (a `useEffect` on the selected value, or in the
  item `onClick`).

### Two-pane (sidebar/list + detail) → stacked column

The connection dashboards: a fixed-width pane next to a `flex-1` pane stack on mobile.

- The two-pane row: append `max-md:flex-col`
- The fixed-width pane (`w-72 shrink-0 border-r ...`):
  append `max-md:w-full max-md:max-h-[38vh] max-md:border-r-0 max-md:border-b max-md:shrink-0`
- The `flex-1` main pane: append `max-md:min-h-0` (and `max-md:shrink-0` if the body
  scrolls as one column)
- For a body that was `flex-1 ... overflow-hidden`, append `max-md:overflow-y-auto`
  so the stacked column scrolls.

### Three-pane (rail + list + preview) → strip, then one pane at a time

The inbox window (`web/components/inbox/InboxWindow.tsx`): a rail, a list and a preview in a
`grid` with fixed rail and list widths.

- The grid: the columns are a class (`grid-cols-[210px_380px_1fr]`), never an inline
  `style={{ gridTemplateColumns }}`, because an inline style outranks the `max-md:` class
  and the phone keeps every column; append `max-md:grid-cols-1 max-md:grid-rows-[auto_1fr]`
- The rail becomes a chip strip that scrolls sideways (a wrapping strip eats half the
  screen): append `max-md:flex-row max-md:flex-nowrap max-md:overflow-x-auto max-md:gap-1
  max-md:p-2 max-md:border-r-0 max-md:border-b`, hide its headings and status lines with
  `max-md:hidden`, and give each button `max-md:mx-0 max-md:px-2 max-md:py-1 max-md:text-xs
  max-md:shrink-0 max-md:whitespace-nowrap`
- The list and the preview take turns: a `mobilePane` state hides the other one with
  `max-md:hidden`; selecting a row switches to the preview, a `md:hidden` back button in
  the preview header (and an Escape rung of its own) switches back
- The desktop markup is untouched: every class above is behind `max-md:` or `md:`.

### Grid stacking

Form-field grids must go single-column on a phone:

- `grid grid-cols-2` (or 3/4) **without** a `sm:/md:/lg:` prefix → append `max-md:grid-cols-1`
  (a 4-stop selector can use `max-md:grid-cols-2`).
- Grids that already carry `sm:/md:/lg:grid-cols-*` already collapse below their
  breakpoint - leave them.
- Two option cards side by side (the local engine's `EngineChoice`, llama.cpp and vLLM, in
  Settings and the first-run wizard) follow the same rule: `grid-cols-2 max-md:grid-cols-1`, so
  each card keeps its one-line description readable on a phone.

### Compact header (app-like)

Big modal headers overflow a 360px row. Make them compact:

- Header bar: append `max-md:px-4 max-md:py-3`
- Left content row: append `min-w-0 max-md:gap-3`
- Icon box (`w-12 h-12 rounded-2xl bg-* shadow-lg`):
  append `shrink-0 max-md:w-10 max-md:h-10 max-md:rounded-xl max-md:shadow-none`
- Icon inside it: append `max-md:w-5 max-md:h-5`
- Title wrapper div: append `min-w-0`; title `<h2>/<h3>`: append `max-md:text-lg truncate`;
  subtitle `<p>`: append `max-md:text-xs truncate`
- Trim noisy actions on mobile: hide button text labels (`<span className="max-md:hidden">`),
  drop non-essential buttons (`max-md:hidden`) so the close `X` always fits, shrink
  wide controls (e.g. a date `<select>` gets `max-md:max-w-[120px]`).
- Worked example, the **Available Tools** header: the centred "Active learning run" pill
  is `max-md:hidden`, because the close `X` needs that width more. The counters row
  underneath is its mobile substitute - it stays visible and carries the same
  learned-state picture, minus the name of the tool currently running - and the row it
  sits in becomes a column (`max-md:flex-col max-md:items-stretch max-md:gap-4`) with
  Total / Learned / Unlearned spread as equal-width cells (`max-md:justify-between` on
  the group, `max-md:flex-1` on each). Desktop stays byte-identical: the pill is
  absolutely positioned, so the two-child `justify-between` bar never re-spaces, and
  every added class is `max-md:`.

### Inline-styled panes (Logs timeline, Overview dashboard)

Some panes are styled entirely with inline `style={{...}}` objects instead of Tailwind
classes (the Logs timeline and the Overview dashboard in
`web/components/NotificationsModal.tsx`). `max-md:` utilities **cannot reach inline
style objects**, so none of the class-string patterns above apply there. Responsive
behavior must come from one of:

- **Fluid CSS in the style object itself**: `flexWrap: 'wrap'`, auto-fit grids with a
  track minimum that fits a ~320px viewport
  (`gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))'`), and `minWidth: 0`
  on flex children so they can actually shrink.
- **An explicit `useIsMobile` branch** that swaps the style object values.

Current example: the Overview pane (`OverviewPane`) uses
`minmax(380px, 1fr)` grid tracks and a `paddingLeft: 160` hero inset - both exceed
narrow phone widths, so a mobile pass is still owed there. Either way, desktop stays
byte-identical: fluid values must resolve to the same layout at desktop widths.

The hero column of that pane is also the worked example of how such a box goes wrong.
It carried `minWidth: 200` next to that `paddingLeft: 160`, and because box-sizing is
border-box an explicit min-width REPLACES `min-width: auto` (which would have been
min-content). Flexbox was therefore allowed to hand the column 40px of text box and the
German headline painted straight over the module list beside it, on ordinary MacBook
widths. The fix is the shape to copy: state the truth in the min-width
(`min(360px, 100%)` = the inset plus the longest word) so the layout wraps before it
crushes, and add `overflowWrap: 'break-word'` as the last resort for a string nobody
measured - not `anywhere`, which takes part in intrinsic sizing and would quietly
disarm the floor again.

## Gotchas that actually bit us (read before debugging mobile)

- **Touch scroll "swallowed" on content.** If swiping on a message/card does nothing
  while the edges scroll, an element is eating the gesture:
  - An absolutely-positioned overlay on top (e.g. the chat composer's gradient).
    Make the overlay `max-md:pointer-events-none` and re-enable its real controls
    with `max-md:[&>*]:pointer-events-auto`.
  - A decorative rail on the screen edge under the thumb (the right-edge prompt-nav
    dots). Hide it on mobile: `max-md:hidden`.
  - `touch-action: pan-y` is **angle-strict** - a slightly diagonal swipe is rejected.
    Prefer the default `touch-action: auto` for the chat scroll container; do not set
    `pan-y` unless you specifically need to stop a child's horizontal pan.
- **`position: fixed` inside a transformed ancestor** is clipped to that ancestor,
  not the viewport. The chat composer wrapper carries a `transform`, so a `fixed`
  scrim/popover inside it only covered the composer box. Fixes: close-on-outside via
  a `document` `pointerdown`/`scroll` listener (transform-proof), or portal the
  element to `document.body`.
- **A `flex-1` child won't scroll without `min-h-0`** (and `min-w-0` for horizontal).
  Add it to the scrolling child *and* its flex ancestors.
- **z-index of the drawer scrim.** The scrim must sit **above** the chat composer
  overlay (which is `z-40`) but **below** the drawer (`z-50`) - use `z-[45]`, else the
  bright input field pokes through the dimmed background.
- **ReactFlow graphs on touch.** Pinch/drag work by default, but a dense graph needs
  a wider zoom range so pinch-out shows the whole thing: set `minZoom={0.05}`
  (`maxZoom={4}`). Do **not** tell users to use the +/- buttons; fingers must work.
- **A button inside a ReactFlow node.** A node that is neither selectable nor draggable gets
  no pointer events, and its children inherit that: the pane takes the click (measured on the
  Repair button under the VAF hub in Update and Repair). Give the button's wrapper
  `pointer-events-auto nodrag nopan`. On a phone a button inside the graph is too small to tap
  once fitView has scaled the graph down, so Update and Repair hides that one (`max-md:hidden`)
  and keeps Repair in the bottom bar (`md:hidden` there), the same button rendered twice.
- **Avoid negative-margin hacks to widen content** (`-ml-11` to pull an answer under
  the avatar clipped the avatar). Restructure instead - e.g. render the element as a
  full-width sibling on mobile via `isMobile`, indented column on desktop.

## Global foundation (`web/app/globals.css`)

Already in place; reuse, don't reinvent:

- `--safe-bottom` / `--safe-*` CSS vars from `env(safe-area-inset-*)`; e.g. the composer
  uses `max-md:pb-[max(1.5rem,calc(var(--safe-bottom)+0.75rem))]` to clear the home bar.
- `@supports (height: 100dvh)` maps `.h-screen`/`.min-h-screen` to `100dvh` so the
  shell tracks the dynamic viewport (browser chrome / keyboard). On desktop `dvh == vh`.
- `@media (pointer: coarse)`: inputs forced to `font-size: 16px` (stops iOS zoom),
  `-webkit-tap-highlight-color: transparent`, `body { overscroll-behavior-y: none }`,
  and an opt-in `.touch-target { min-width/height: 44px }`.
- `web/app/layout.tsx` exports a `viewport` with `viewportFit: "cover"` and
  `interactiveWidget: "resizes-content"`.

## Checklist for a new component / modal

1. Does it open as a modal with real content? Apply the **full-screen sheet** pattern.
   A small confirm/loading dialog stays a centered card.
2. Any two-pane / fixed-width-sidebar layout? **Stack** it (`max-md:flex-col` + the
   pane rules above).
3. Any `grid grid-cols-2+` of form fields without a responsive prefix? Add
   `max-md:grid-cols-1`.
4. Header with icon + title + actions? **Compact** it so the close button always fits.
5. Scrollable body? Confirm the scroll works on touch (no overlay/rail/`touch-action`
   eating it) and the scrolling child has `min-h-0`.
6. Everything new behind `max-md:` / `isMobile` - verify desktop is untouched.
7. A loading placeholder (`web/components/ui/Skeleton.tsx`) whose loaded content is taller on
   a phone by more than 32 px gets a `max-md:` height of its own (measured: Remote access,
   Signed-in devices, Tokens for programs), so the content below does not jump when the data
   lands. Where long fixed text decides the height (the Certificate section), the placeholder
   draws that text for real instead, so it is right in every language and on every width.

## Verify before committing

From `web/`:

- Types: `node node_modules/typescript/bin/tsc --noEmit`. It is clean: test files
  are excluded from the type check in `tsconfig.json`, because web/ has no test
  runner and the one `__tests__` file cannot resolve its imports. Next 16.3 runs
  the tsc CLI instead of its own filtering checker, so what tsc says here is what
  the production build says.
- Build: `node node_modules/next/dist/bin/next build` (must exit 0). `next lint` was
  removed in Next 16 - rely on `tsc`.
- The app serves a prebuilt `.next`; a visible change needs a rebuild **and** an app
  restart to appear. Test on an actual phone against the HTTPS proxy.
