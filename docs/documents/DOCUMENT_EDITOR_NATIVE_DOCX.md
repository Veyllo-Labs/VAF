# Native DOCX Editor

This document explains the native DOCX editor path in the VAF Web UI, how it differs from the legacy HTML editor, and which parts of the system are responsible for loading, editing, exporting, and previewing DOCX files.

## Goal

The native DOCX editor exists to solve a core consistency problem:

- The document shown in the editor should match the saved document as closely as possible.
- DOCX editing must not depend on a lossy `DOCX -> HTML -> DOCX` roundtrip.
- PDF preview/export should come from the same document state as the editor.

## Why The Legacy Path Was Not Enough

The previous editor path for DOCX worked like this:

1. Convert `.docx` to simplified HTML in the backend.
2. Edit that HTML in the browser using `iframe + contentEditable + execCommand`.
3. Save a new `.docx` by parsing the edited HTML.

That approach was inherently lossy. It could not reliably preserve:

- paragraph and character styles
- run-level formatting
- lists and numbering definitions
- tables beyond simple text content
- images and anchors
- section/page settings
- headers and footers
- page breaks
- future OOXML features like footnotes or fields

## Current Architecture

The native editor is now `DOCX-first`.

```mermaid
flowchart TD
    docxFile[DOCXFile] --> importApi[GET_api_file_docx_model]
    importApi --> nativeModel[NativeDocxDocument]
    nativeModel --> nativeEditor[NativeDocxEditor]
    nativeEditor --> nativeModel
    nativeModel --> saveApi[POST_api_file_save_docx_native]
    saveApi --> savedDocx[SavedDOCX]
    nativeModel --> pdfExport[PreviewHTML_to_PDF]
    nativeModel --> agentText[FlattenedPlainTextForAgent]
```

## Main Components

### Backend

- `vaf/core/docx_native_model.py`
  - Canonical native DOCX document model used for import, edit state, and export.
- `vaf/core/docx_import.py`
  - Imports `.docx` into the native model. It bounds neither time nor memory itself, so the
    editor's import runs in the reader's worker process.
- `vaf/core/office_convert.py`
  - Runs that import (`convert(..., want="model")`) in the isolated worker that also reads Excel
    workbooks ([EXCEL_WORKBOOK.md](EXCEL_WORKBOOK.md#isolation-the-worker-process)). Opening a
    file is one request, which returns the finished JSON and what a save would lose
    (`X-VAF-Loss`). A style is looked up once per document, not once per paragraph and run.
- `vaf/core/docx_export.py`
  - Exports the native model back to `.docx`.
- `vaf/harness/web_server.py`
  - Exposes the native editor endpoints:
  - `GET /api/file/docx-model`
  - `POST /api/file/save-docx-native`

### Frontend

- `web/lib/docxNative.ts`
  - TypeScript mirror of the native DOCX model plus helpers for flattening text and applying agent edits.
- `web/components/NativeDocxEditor.tsx`
  - The native DOCX editor UI used when the opened file is `.docx`.
- `web/components/DocumentEditor.tsx`
  - Dispatches to `NativeDocxEditor` for DOCX files and keeps the legacy HTML editor for other formats.
- `web/app/page.tsx`
  - Stores the per-session editor state, including the native DOCX model.

## Source Of Truth

For `.docx` files, the source of truth is no longer `innerHTML`.

It is now a structured `NativeDocxDocument` model with:

- sections
- header/footer content
- paragraphs
- runs
- tables
- images
- page breaks
- warnings for unsupported OOXML blocks

The editor view, DOCX save, and agent-facing text all derive from this same state.

## Current Feature Coverage

The native DOCX editor currently supports these concepts directly:

- paragraph styles
- run-level text with bold/italic/underline
- font family and font size
- bullet and numbered lists
- tables
- images; the export writes `alt_text` as a line below the picture, so the import leaves it empty (the words beside a picture are a paragraph of their own)
- headers and footers
- page breaks
- section properties at import/export level
- DIN A4 page layout with fixed dimensions
- DOM-based pagination with paragraph flow across pages
- inline paragraph editing (click-to-edit directly in the page preview)
- undo and redo over the document model (a bounded snapshot history, see "Undo And Redo")

Unsupported or partially supported OOXML content is not silently discarded in the editor model. Instead, it is represented as a warning or an `unsupported` block so the limitation is visible. It cannot be written back, though: the export writes a placeholder paragraph for an `unsupported` block, and comments and tracked changes have no place in the model at all, whether the change is in the text, a header or a footer. The model holds one header and one footer per section, so those that the first page or the even pages have of their own are not in it either; after a save such a page would show the section's ordinary header and footer. That counts as a loss also where the page's own is empty, such as a cover page without the letterhead (`first_or_even_headers`). The model also takes only the runs that stand directly in a paragraph, and pictures only from the text itself: everything else that shows text or a picture is reported as `content_left_out`. That covers links, content controls, fields (a page number too), text boxes, footnote marks, formulas, tables within tables, and tables, pictures and content controls in a header or footer. The model has no merged cells either: its table is a plain grid, so a cell merged across columns or down rows would come back as one cell for each place, all with the same text, and a row that starts further right would move to the left edge, under other headings (`table_layout`). The check (`_content_left_out` in `vaf/core/office_convert.py`) keeps no list of such elements: whatever is not a run the model takes and has something to show counts, so an element nobody thought of is reported and not lost. So a document holding any of these is never saved over - the first save goes to one copy, `<name> (bearbeitet).docx`, and the editor works on in it (see "A save never overwrites silently" in [WEB_UI.md](../web-ui/WEB_UI.md)). Every save names the revision the model was loaded from (`base_revision`), and a load that fails leaves the editor without a model and with Save locked, never with an empty document that would erase the file.

## Pagination

The editor renders the document as a sequence of fixed-size A4 pages (210 × 297 mm) with a visible gap between pages, similar to desktop office applications.

### DOM-Based Measurement

Page breaking uses actual DOM measurement rather than character-count heuristics. The `splitBlocksIntoPages` function in `NativeDocxEditor.tsx`:

1. Creates a hidden measurement host element matching the page's content width.
2. For each paragraph, renders a preview node off-screen (`createPreviewNode`) and measures its height (`measureRenderedBlockHeight`).
3. When a paragraph exceeds the remaining space on the current page, a binary-search algorithm (`fitParagraphSliceToHeight`) splits the paragraph text at a word boundary that fits.
4. Non-paragraph blocks (tables, images, page breaks) use the same measurement wrapper; a DOM-free estimate (`estimateBlockHeight`) is used only when no document is available (server render).

**Invariant: measurement must mirror render.** The off-screen measurement node and the on-screen render node (`DocxBlockPreview`) take their typography (tag, font family, font size, line height, per-style margins, list marker) from one shared helper, `paragraphVisualStyle`. The measurement wrapper chrome (`measureRenderedBlockHeight`) matches the on-screen block chrome (`InlineEditableBlock`: 2px vertical padding plus a 2px transparent border). The measured node carries the paragraph's real margins, and the wrapper's border stops them collapsing out, so `getBoundingClientRect` includes them - the packer therefore adds no separate inter-block gap. If measurement and render diverge, pages either underfill (dead space, too many pages) or overflow the fixed-height page; any change to a block's visual styling must go through `paragraphVisualStyle` so the two cannot drift.

Each rendered block carries metadata (`originalIndex`, `sliceIndex`, `startOffset`, `endOffset`) so the rest of the editor can map between paginated slices and the original document model.

### Page Margins

Section margins from the DOCX model are respected and clamped to sensible A4 defaults (12–35 mm top/bottom, 10–40 mm left/right) to prevent extreme values from breaking the layout.

## Inline Editing

Paragraph editing happens directly inside the page preview. When the user clicks a paragraph block, it becomes a `<textarea>` in place. There is no separate editing panel.

### Draft State Pattern

To keep typing responsive and prevent expensive re-pagination on every keystroke, `DocxBlockPreview` maintains a local `draftText` state:

- **While the textarea is focused** (`isFocusedRef`), external model changes (parent re-renders, agent edits) do **not** overwrite `draftText`. This prevents a ping-pong loop where the user's in-progress typing fights with the model sync effect.
- **On blur**, `commitDraft` compares `draftText` against the model's run text. If they differ, it calls `onParagraphChange` which updates the document model.
- **After blur**, the sync effect is free to run again (since `isFocusedRef` is `false`), aligning `draftText` with the committed model text.

### Slice-Aware Editing

When a paragraph is split across pages (multiple slices), the user edits the visible slice. `updateSelectedParagraph` reconstructs the full paragraph text by splicing the edited slice back into the original:

```
nextText = fullText.slice(0, startOffset) + editedSliceText + fullText.slice(endOffset)
```

A slice has an id of its own (`<paragraph id>-slice-<n>`), so the selection remembers the id of the document's block, never that of the slice. The box shows the whole text, of a slice, a heading, a header and a footer alike, in the format of the paragraph's first run. On a commit `replaceRunsText` (`web/lib/docxNative.ts`) puts the text back into the paragraph's own runs: a word that stays keeps its run, so a bold word stays bold, also between two changes made in one visit. The old and the new text are compared word by word (character by character in scripts that write no spaces), a changed word from its first to its last differing character; new text takes the format of what it replaces or follows. After more than 1,000 changed words the text counts as one single change. A change in the toolbar applies to every run of a body paragraph; in a header or footer it applies to the first run.

## State Management Between Parent And Child

The editor state flows between `page.tsx` (parent) and `NativeDocxEditor` (child). Two mechanisms prevent feedback loops:

### Echo Suppression (`lastSentModelRef`)

When `NativeDocxEditor` updates its `documentModel` (from user edits or server load), it notifies the parent via `onModelChange`. The parent stores the model and passes it back as `initialModel` on the next render. Without protection this creates a loop.

`lastSentModelRef` tracks the last model reference sent to the parent. When `initialModel` arrives and matches `lastSentModelRef.current`, it is recognized as an echo and ignored. Only genuinely new models (e.g. from agent edits via `replaceTextInNativeDocx`) pass the check and update the editor.

### Focus Guard (`isFocusedRef`)

Inside `DocxBlockPreview`, a `useEffect` syncs `draftText` from `editableRun.text`. While the textarea is focused, this sync is suppressed via `isFocusedRef` so that external re-renders cannot overwrite the user's in-progress typing.

## Undo And Redo

The document is a plain model, not a DOM the browser could undo on its own, so the history is the editor's: `web/lib/editHistory.ts` keeps a bounded list of snapshots (200 steps) next to the model in one state object, and every edit records the model it replaces. Undo and Redo are the first two toolbar buttons; Ctrl+Z, Ctrl+Y and Ctrl+Shift+Z (Cmd on a Mac) do the same while the keyboard is inside the editor. The editor root is focusable so that a click on a page or a block does not leave the keyboard on the document body, out of reach of the shortcut.

What is one step:

- A paragraph edit is one step per commit, that is, per leaving the box. While the box is focused and its draft differs from the committed text, Ctrl+Z and Ctrl+Y are the browser's own over the keystrokes in that box (the box stops the event, so the editor's history does not answer the same press); once the draft equals the committed text, the shortcut falls through to the editor's history. This follows from the draft pattern above: the model does not change per keystroke, so it cannot be undone per keystroke.
- A formatting change, a paragraph style, a font size, an alignment, a list toggle, an added or a deleted block: one step each.
- A field that writes through on every keystroke (a table cell, the image alt text, the font name) coalesces a burst of typing into one step; the burst stays open while keystrokes keep coming within a second of the previous one.
- A model handed in by the parent, which is how an agent edit arrives (`replaceTextInNativeDocx` in `page.tsx`), is a step too, so the agent's rewrite can be taken back like any other change. The first model of a session (the load) has nothing to go back to.

Before a step is applied, a focused field inside the editor is blurred: the paragraph box commits its draft on blur (a clean draft commits nothing), and its draft sync is paused while it is focused, so a step landing in a focused box would not be shown. The selection survives a step when it still names the same block: the selection carries the block's id, and an effect drops it when the block at that index is a different one or gone, or moves it to the block's first slice when the selected slice no longer exists.

The history lives in the editor component and is not part of the per-session state in `page.tsx`, so switching chats reopens the editor without it. The echo suppression above is unaffected: a snapshot restored by undo is one the parent already holds, and it is recognised as an echo when it comes back as `initialModel`.

## Gotenberg's Role

Gotenberg is still important, but it is **not** the editing engine.

Gotenberg remains responsible for:

- high-fidelity Office-to-PDF conversion
- viewer-side Office preview
- future server-side print/preview workflows

Gotenberg is **not** used as the mutable editor state for DOCX editing.

## Agent Integration

The chat system still sends plain text from the open editor to the agent, but for native DOCX files this plain text is now derived from the native document model instead of browser HTML.

This means:

- the agent sees the current text content of the DOCX editor
- the editor remains model-driven internally
- `editor_apply_edit` can update the native document model for DOCX sessions
- marked selections can still be sent to the agent as explicit replacement ranges
- unmarked edits can target exact snippets from the current editor document

The agent does **not** receive the full OOXML structure in normal chat turns.

### Editing Modes For The Main Agent

The main agent now has two editor-write modes:

- `replace_editor_selection`
  - Use when the user has explicitly marked a region in the editor and wants that exact region replaced.
- `replace_editor_text`
  - Use when the user refers to a specific sentence or paragraph in the open editor document without marking it first.
  - The tool searches the current editor document for `old_text` and replaces the matching occurrence.

This allows prompts like:

- "Rewrite the marked section."
- "Please rewrite the paragraph that starts with 'Target sentence...'"

## Legacy Editor Split

The Web UI now has two editor paths:

### Native DOCX editor

Used for:

- `.docx`

Characteristics:

- model-driven
- direct DOCX import/export
- avoids HTML roundtrip for save

### Legacy HTML editor

Used for:

- `.html`
- `.htm`
- text-like formats and existing non-DOCX editor flows

Characteristics:

- `iframe + contentEditable`
- HTML-centric
- still valid for drafts and non-DOCX content

## Limits And Follow-Up Work

The native DOCX editor is a real architectural step, but not yet a full Word clone.

Future expansion areas:

- page position indicator (current page / total pages)
- footnotes and endnotes
- fields and placeholders
- table merges and richer layout semantics
- section breaks and page setup editing in the UI
- richer image positioning
- TOC field support
- stronger roundtrip handling for complex foreign DOCX files

## Practical Rule For Future Changes

When working on the Document Editor:

- If the file is `.docx`, prefer the native DOCX model and native endpoints.
- Do not reintroduce HTML as the primary save format for DOCX.
- Treat Gotenberg as preview/render infrastructure, not as the editor state.
- Keep agent-facing text derived from the native model, not from browser-only markup.
