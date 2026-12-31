// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md
export type Alignment = 'left' | 'center' | 'right' | 'justify';
export type ListKind = 'none' | 'bullet' | 'numbered';
export type NativeDocxBlockType = 'paragraph' | 'table' | 'image' | 'page_break' | 'unsupported';

export type NativeDocxWarning = {
  id: string;
  code: string;
  message: string;
  severity: 'info' | 'warning';
};

export type NativeDocxRun = {
  id: string;
  text: string;
  bold: boolean;
  italic: boolean;
  underline: boolean;
  font_name: string;
  font_size_pt: number | null;
  color: string;
  highlight: string;
};

export type NativeDocxParagraph = {
  id: string;
  type: 'paragraph';
  style_name: string;
  alignment: Alignment;
  list_kind: ListKind;
  list_level: number;
  page_break_before: boolean;
  keep_with_next: boolean;
  keep_together: boolean;
  runs: NativeDocxRun[];
};

export type NativeDocxTableCell = {
  id: string;
  paragraphs: NativeDocxParagraph[];
  column_span: number;
  row_span: number;
};

export type NativeDocxTableRow = {
  id: string;
  cells: NativeDocxTableCell[];
  /** Columns of the grid left free before the first cell. */
  grid_before?: number;
};

export type NativeDocxTable = {
  id: string;
  type: 'table';
  rows: NativeDocxTableRow[];
  style_name: string;
};

export type NativeDocxImage = {
  id: string;
  type: 'image';
  alt_text: string;
  filename: string;
  content_type: string;
  base64_data: string;
  width_px: number | null;
  height_px: number | null;
  anchor_kind: 'inline' | 'anchor';
};

export type NativeDocxPageBreak = {
  id: string;
  type: 'page_break';
};

export type NativeDocxUnsupportedBlock = {
  id: string;
  type: 'unsupported';
  label: string;
  xml_tag: string;
  xml_payload: string;
};

export type NativeDocxBlock =
  | NativeDocxParagraph
  | NativeDocxTable
  | NativeDocxImage
  | NativeDocxPageBreak
  | NativeDocxUnsupportedBlock;

export type NativeDocxHeaderFooter = {
  paragraphs: NativeDocxParagraph[];
};

export type NativeDocxSectionProperties = {
  page_width_twips: number | null;
  page_height_twips: number | null;
  margin_top_twips: number | null;
  margin_right_twips: number | null;
  margin_bottom_twips: number | null;
  margin_left_twips: number | null;
  start_type: string;
};

export type NativeDocxSection = {
  id: string;
  properties: NativeDocxSectionProperties;
  header: NativeDocxHeaderFooter;
  footer: NativeDocxHeaderFooter;
  blocks: NativeDocxBlock[];
};

export type NativeDocxSelectionPoint = {
  section_index: number;
  block_index: number;
  row_index: number | null;
  cell_index: number | null;
  paragraph_index: number | null;
  run_index: number | null;
  offset: number;
};

export type NativeDocxSelectionRange = {
  anchor: NativeDocxSelectionPoint;
  focus: NativeDocxSelectionPoint;
};

export type NativeDocxDocument = {
  schema_version: number;
  source_format: string;
  title: string;
  path: string;
  sections: NativeDocxSection[];
  warnings: NativeDocxWarning[];
  active_selection?: NativeDocxSelectionRange | null;
  /** SHA-256 of the opened file, and the file itself in base64. Sent back with a save as they
   *  came: the server changes the edited places in that file. */
  source_revision?: string;
  source?: string;
};

/* Helpers for replaceTextInNativeDocx */

export type NativeDocxBlockRange = {
  key: string;
  sectionIndex: number;
  part: 'header' | 'body' | 'footer';
  blockIndex: number;
  paragraphIndex: number | null;
  start: number;
  end: number;
  text: string;
};

/** A copy to edit. The opened file in it is shared, not copied: each undo step is a clone. */
export function cloneNativeDocx(document: NativeDocxDocument): NativeDocxDocument {
  const { source, ...edited } = document;
  const copy = JSON.parse(JSON.stringify(edited)) as NativeDocxDocument;
  return source === undefined ? copy : { ...copy, source };
}

export function flattenNativeDocxText(document: NativeDocxDocument | null | undefined): string {
  if (!document) return '';
  return collectBlockRanges(document)
    .map((range) => range.text)
    .filter((text) => text.trim() !== '')
    .join('\n')
    .trim();
}

export function collectBlockRanges(document: NativeDocxDocument): NativeDocxBlockRange[] {
  const ranges: NativeDocxBlockRange[] = [];
  let offset = 0;

  document.sections.forEach((section, sectionIndex) => {
    section.header.paragraphs.forEach((paragraph, paragraphIndex) => {
      const text = flattenParagraphText(paragraph);
      if (!text) return;
      ranges.push({
        key: `section-${sectionIndex}-header-${paragraphIndex}`,
        sectionIndex,
        part: 'header',
        blockIndex: -1,
        paragraphIndex,
        start: offset,
        end: offset + text.length,
        text,
      });
      offset += text.length + 1;
    });

    section.blocks.forEach((block, blockIndex) => {
      const text = flattenBlockText(block);
      if (!text) return;
      ranges.push({
        key: `section-${sectionIndex}-block-${blockIndex}`,
        sectionIndex,
        part: 'body',
        blockIndex,
        paragraphIndex: null,
        start: offset,
        end: offset + text.length,
        text,
      });
      offset += text.length + 1;
    });

    section.footer.paragraphs.forEach((paragraph, paragraphIndex) => {
      const text = flattenParagraphText(paragraph);
      if (!text) return;
      ranges.push({
        key: `section-${sectionIndex}-footer-${paragraphIndex}`,
        sectionIndex,
        part: 'footer',
        blockIndex: -2,
        paragraphIndex,
        start: offset,
        end: offset + text.length,
        text,
      });
      offset += text.length + 1;
    });
  });

  return ranges;
}

export function flattenBlockText(block: NativeDocxBlock): string {
  switch (block.type) {
    case 'paragraph':
      return flattenParagraphText(block);
    case 'table':
      return block.rows
        .map((row) =>
          row.cells
            .map((cell) => cell.paragraphs.map((paragraph) => flattenParagraphText(paragraph)).join(' '))
            .filter(Boolean)
            .join(' | ')
        )
        .filter(Boolean)
        .join('\n');
    case 'image':
      return block.alt_text || block.filename || '[Image]';
    case 'unsupported':
      return `[${block.label}]`;
    default:
      return '';
  }
}

export function flattenParagraphText(paragraph: NativeDocxParagraph): string {
  return paragraph.runs.map((run) => run.text).join('');
}

// A word, one character of a script written without spaces, or any other single character.
const WORDS = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Thai}]\p{M}*|(?:[^\P{L}\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Thai}]\p{M}*)+|\p{N}+|[^]/gu;
// More changed words than this in one edit count as one change; the effort grows with its square.
const MAX_CHANGED_WORDS = 1000;

/** What differs between two texts, word by word: `[from, to)` of the old one became `added`. */
function changedParts(old: string, text: string): Array<{ from: number; to: number; added: string }> {
  const a = old.match(WORDS) ?? [];
  const b = text.match(WORDS) ?? [];
  // Myers: how far along each diagonal (its place in `a` less its place in `b`) one gets with
  // `d` changes. `steps` keeps every round, to read the way back.
  const steps: Array<Map<number, number>> = [];
  let reach = new Map<number, number>([[1, 0]]);
  let found = false;
  for (let d = 0; d <= Math.min(a.length + b.length, MAX_CHANGED_WORDS) && !found; d += 1) {
    steps.push(reach);
    const next = new Map<number, number>();
    for (let k = -d; k <= d && !found; k += 2) {
      const down = k === -d || (k !== d && (reach.get(k - 1) ?? -1) < (reach.get(k + 1) ?? -1));
      let x = down ? reach.get(k + 1)! : reach.get(k - 1)! + 1;
      while (x < a.length && x - k < b.length && a[x] === b[x - k]) x += 1;
      next.set(k, x);
      found = x >= a.length && x - k >= b.length;
    }
    reach = next;
  }
  if (!found) return [{ from: 0, to: old.length, added: text }];
  const keptA = new Array<number>(a.length).fill(-1);
  let x = a.length;
  let y = b.length;
  for (let d = steps.length - 1; d >= 0; d -= 1) {
    const before = steps[d];
    const k = x - y;
    const down = k === -d || (k !== d && (before.get(k - 1) ?? -1) < (before.get(k + 1) ?? -1));
    const from = d === 0 ? 0 : down ? before.get(k + 1)! : before.get(k - 1)! + 1;
    while (x > from) { x -= 1; y -= 1; keptA[x] = y; }
    if (d > 0) { if (down) y -= 1; else x -= 1; }
  }
  const parts: Array<{ from: number; to: number; added: string }> = [];
  let at = 0;
  let j = 0;
  let open: { from: number; to: number; added: string } | null = null;
  for (let i = 0; i <= a.length; i += 1) {
    const until = i < a.length ? keptA[i] : b.length;
    if (until > j) {
      open = open ?? { from: at, to: at, added: '' };
      open.added += b.slice(j, until).join('');
      j = until;
    }
    if (i < a.length && until < 0) {
      open = open ?? { from: at, to: at, added: '' };
      open.to += a[i].length;
    } else if (open) {
      parts.push(open);
      open = null;
    }
    if (i < a.length) { at += a[i].length; if (until >= 0) j += 1; }
  }
  return parts;
}

/**
 * The runs of a paragraph after its text became `text`. The words that stay keep their run, and
 * with it their formatting, also between two changes. What is typed over other text takes that
 * text's formatting, and what is added that of the character before it.
 */
export function replaceRunsText(runs: NativeDocxRun[], text: string): NativeDocxRun[] {
  if (runs.length === 0) return runs;
  const old = runs.map((run) => run.text).join('');
  const ends: number[] = [];
  runs.forEach((run) => ends.push((ends[ends.length - 1] ?? 0) + run.text.length));
  const out = runs.map(() => '');
  let run = 0;
  const at = (position: number) => {
    while (ends[run] <= position && ends[run] < old.length) run += 1;
    return run;
  };
  let done = 0;
  const keep = (until: number) => {
    while (done < until) {
      const here = at(done);
      const stop = Math.min(until, ends[here]);
      out[here] += old.slice(done, stop);
      done = stop;
    }
  };
  for (const part of changedParts(old, text)) {
    // Within a changed word only the characters that differ, whole ones: emoji have two halves.
    const was = Array.from(old.slice(part.from, part.to));
    const now = Array.from(part.added);
    let from = part.from;
    let to = part.to;
    let same = 0;
    while (same < was.length && was[same] === now[same]) { from += was[same].length; same += 1; }
    let end = now.length;
    for (let last = was.length; last > same && end > same && was[last - 1] === now[end - 1]; last -= 1, end -= 1) {
      to -= was[last - 1].length;
    }
    keep(from);
    if (end > same) out[at(to > from ? from : Math.max(0, from - 1))] += now.slice(same, end).join('');
    done = to;
  }
  keep(old.length);
  const filled = runs.map((r, i) => ({ ...r, text: out[i] })).filter((r) => r.text !== '');
  return filled.length > 0 ? filled : [{ ...runs[0], text: '' }];
}

/** A paragraph of a table's text (`flattenBlockText`) and where it stands in it. */
type TablePiece = { paragraph: NativeDocxParagraph; cell: number; start: number; end: number };

function tablePieces(table: NativeDocxTable): TablePiece[] {
  const pieces: TablePiece[] = [];
  let at = 0;
  let cellNumber = 0;
  let written = '';
  table.rows.forEach((row) => {
    let rowText = '';
    row.cells.forEach((cell) => {
      cellNumber += 1;
      const texts = cell.paragraphs.map((paragraph) => flattenParagraphText(paragraph));
      const cellText = texts.join(' ');
      if (!cellText) return;
      const start = (rowText ? rowText.length + 3 : 0) + (written ? at + 1 : 0);
      let offset = start;
      cell.paragraphs.forEach((paragraph, index) => {
        pieces.push({ paragraph, cell: cellNumber, start: offset, end: offset + texts[index].length });
        offset += texts[index].length + 1;
      });
      rowText = rowText ? `${rowText} | ${cellText}` : cellText;
    });
    if (!rowText) return;
    written = written ? `${written}\n${rowText}` : rowText;
    at = written.length;
  });
  return pieces;
}

/** Put `text` in place of the characters `[start, end)` of a table's text. */
function replaceTextInTable(table: NativeDocxTable, start: number, end: number, text: string): void {
  const pieces = tablePieces(table);
  const put = (piece: TablePiece, from: number, to: number, added: string) => {
    const old = flattenParagraphText(piece.paragraph);
    const runs = piece.paragraph.runs.length > 0 ? piece.paragraph.runs : [emptyRun(piece.paragraph.id)];
    piece.paragraph.runs = replaceRunsText(runs, old.slice(0, from - piece.start) + added + old.slice(to - piece.start));
  };
  const holding = (from: number, to: number) => pieces.find((piece) => piece.start <= from && to <= piece.end);
  // The words that differ, when each change lies in one paragraph; else the new text cell by cell.
  const whole = flattenBlockText(table).slice(start, end);
  const changes = holding(start, end) ? [{ from: 0, to: end - start, added: text }] : changedParts(whole, text);
  const places = changes.map((change) => holding(start + change.from, start + change.to));
  if (places.every(Boolean) && changes.every((change) => holding(start, end) || !/[\n|]/.test(change.added))) {
    // From the last on, so that the places before a change stay right.
    for (let i = changes.length - 1; i >= 0; i -= 1) {
      put(places[i]!, start + changes[i].from, start + changes[i].to, changes[i].added);
    }
    return;
  }
  let touched = pieces.filter((piece) => piece.end > start && piece.start < end);
  if (touched.length === 0) touched = pieces.filter((piece) => piece.end >= start).slice(0, 1);
  const cells = [...new Set(touched.map((piece) => piece.cell))];
  const given = text.split(/( \| |\n)/);
  cells.forEach((cell, index) => {
    const own = touched.filter((piece) => piece.cell === cell);
    // More cells than there are: what is left over goes into the last one, separators and all.
    const added = index === cells.length - 1 ? given.slice(index * 2).join('') : given[index * 2] ?? '';
    const from = (piece: TablePiece) => Math.min(Math.max(piece.start, start), piece.end);
    const to = (piece: TablePiece) => Math.max(from(piece), Math.min(piece.end, end));
    if (whole.slice(from(own[0]) - start, to(own[own.length - 1]) - start) === added) return;
    own.forEach((piece, n) => put(piece, from(piece), to(piece), n === 0 ? added : ''));
  });
}

/** Give a header or footer paragraph its new runs, in every section that shows it: sections that
 *  continue one carry the same paragraph, under the same id. */
export function setRunsEverywhere(document: NativeDocxDocument, part: 'header' | 'footer', edited: NativeDocxParagraph): void {
  document.sections.forEach((section) => {
    section[part].paragraphs = section[part].paragraphs.map((paragraph) => (paragraph.id === edited.id ? { ...edited } : paragraph));
  });
}

/**
 * Replace the characters `[start, end)` of the document's text (`flattenNativeDocxText`, whose
 * offsets the agent's editor tools name) by `newText`. A range over several blocks puts it into
 * the first one, and the words that stay keep their formatting.
 */
export function replaceTextInNativeDocx(
  document: NativeDocxDocument,
  start: number,
  end: number,
  newText: string
): NativeDocxDocument {
  const next = cloneNativeDocx(document);
  let left = newText;
  const inside = collectBlockRanges(document).filter((range) => end > range.start && start < range.end);
  // A header that later sections continue stands in the text once per section and is one
  // paragraph: it is changed at its first place, or where the range names nothing else.
  const idOf = ({ part, sectionIndex, paragraphIndex }: (typeof inside)[number]) =>
    part === 'body' ? null : document.sections[sectionIndex][part].paragraphs[paragraphIndex ?? 0].id;
  const continued = (range: (typeof inside)[number]) => range.part !== 'body'
    && document.sections.slice(0, range.sectionIndex).some((section) => section[range.part as 'header' | 'footer'].paragraphs.some((p) => p.id === idOf(range)));
  const own = inside.filter((range) => !continued(range));
  const touched = own.length > 0 ? own : inside.filter((range, i) => inside.findIndex((other) => idOf(other) === idOf(range)) === i);
  touched.forEach((range) => {
    const localStart = Math.max(0, start - range.start);
    const localEnd = Math.min(range.end - range.start, end - range.start);
    const text = range.text.slice(0, localStart) + left + range.text.slice(localEnd);
    const section = next.sections[range.sectionIndex];
    if (range.part !== 'body') {
      const paragraph = section[range.part].paragraphs[range.paragraphIndex ?? 0];
      setRunsEverywhere(next, range.part, { ...paragraph, runs: replaceRunsText(paragraph.runs, text) });
    } else {
      const block = section.blocks[range.blockIndex];
      if (block.type === 'paragraph') block.runs = replaceRunsText(block.runs, text);
      else if (block.type === 'table') replaceTextInTable(block, localStart, localEnd, left);
      else if (block.type === 'image') block.alt_text = text;
      else return; // Not shown as text: the words go into the next block that is.
    }
    left = '';
  });
  if (left && touched.length > 0) {
    // Only content the editor does not show was meant: the words stand behind it.
    const { sectionIndex, blockIndex } = touched[touched.length - 1];
    const { blocks } = next.sections[sectionIndex];
    const [paragraph] = createEmptyNativeDocx().sections[0].blocks as NativeDocxParagraph[];
    const id = `p-${Date.now()}`;
    blocks.splice(blockIndex + 1, 0, { ...paragraph, id, runs: [{ ...paragraph.runs[0], id: `${id}-run0`, text: left }] });
  }
  return next;
}

/** Where a new block goes that is put behind the one at `index`: a paragraph, the pictures in it
 *  and its page break are one paragraph of the file, which nothing can be put into. */
export function indexBehind(blocks: NativeDocxBlock[], index: number): number {
  const paragraphOf = (block?: NativeDocxBlock) => /^(?:paragraph|image|page-break)-(\d+)(?:-|$)/.exec(block?.id ?? '')?.[1];
  const own = paragraphOf(blocks[index]);
  let at = index + 1;
  while (own !== undefined && paragraphOf(blocks[at]) === own) at += 1;
  return at;
}

export type NativeDocxPlacedCell = { cell: NativeDocxTableCell; column: number };

/** The grid of a table: how many columns it has, and in which column each cell starts beside the
 *  cells that reach down from the rows above. */
export function tableGrid(table: NativeDocxTable): { columns: number; rows: NativeDocxPlacedCell[][] } {
  // For each column: the first row that is free again.
  const free: number[] = [];
  let columns = 1;
  const rows = table.rows.map((row, rowIndex) => {
    let column = row.grid_before ?? 0;
    return row.cells.map((cell) => {
      while ((free[column] ?? 0) > rowIndex) column += 1;
      const placed = { cell, column };
      for (let i = 0; i < Math.max(1, cell.column_span); i += 1, column += 1) free[column] = rowIndex + Math.max(1, cell.row_span);
      columns = Math.max(columns, column);
      return placed;
    });
  });
  return { columns, rows };
}

/** The run of a paragraph that has none, for what is typed into it. */
export function emptyRun(paragraphId: string): NativeDocxRun {
  return {
    id: `${paragraphId}-run-0`, text: '', bold: false, italic: false, underline: false,
    font_name: 'Arial', font_size_pt: 11, color: '', highlight: '',
  };
}

export function createEmptyNativeDocx(path = '', title = 'Document'): NativeDocxDocument {
  return {
    schema_version: 1,
    source_format: 'docx',
    title,
    path,
    warnings: [],
    active_selection: null,
    sections: [
      {
        id: 'section-0',
        properties: {
          page_width_twips: 12240,
          page_height_twips: 15840,
          margin_top_twips: 1440,
          margin_right_twips: 1440,
          margin_bottom_twips: 1440,
          margin_left_twips: 1440,
          start_type: 'newPage',
        },
        header: { paragraphs: [] },
        footer: { paragraphs: [] },
        blocks: [
          {
            id: 'paragraph-0',
            type: 'paragraph',
            style_name: 'Normal',
            alignment: 'left',
            list_kind: 'none',
            list_level: 0,
            page_break_before: false,
            keep_with_next: false,
            keep_together: false,
            runs: [emptyRun('paragraph-0')],
          },
        ],
      },
    ],
  };
}
