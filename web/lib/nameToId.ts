// SPDX-FileCopyrightText: 2026 Veyllo GmbH
// SPDX-License-Identifier: AGPL-3.0-or-later
// Additional permissions and terms under AGPL Section 7: see LICENSING.md

/** Letters that Unicode does not split into a base letter and a mark, or that German splits
 *  another way ("ü" is "ue", not "u"). */
const SPELLED_OUT: Record<string, string> = { 'ß': 'ss', 'ä': 'ae', 'ö': 'oe', 'ü': 'ue', 'ı': 'i' };

/** IDs the server keeps for itself (`_RESERVED_IDS` in vaf/core/skills_registry.py). */
export const RESERVED_SKILL_IDS = ['git', 'env', 'ssh', 'ftp', 'node_modules', 'manifest'];

/** Names Windows opens as a device, also with an extension; the server refuses them as IDs. */
const WINDOWS_DEVICE = /^(con|prn|aux|nul|com[0-9]|lpt[0-9])$/;

/** The ID a workflow or skill gets from its name: "My Cool Skill" → "my_cool_skill",
 *  "Über uns" → "ueber_uns", "Año" → "ano". It always matches the server's rule
 *  `^[a-z][a-z0-9_]*$`.
 *
 *  - `fallback`: the ID of a name with no Latin letter or digit in it, such as "週報".
 *  - `digitPrefix`: put before an ID that would start with a digit.
 *  - `taken`: the IDs that exist; one of them gets `_2`, `_3` and so on. The list can be old
 *    (another window), so the server still refuses an ID that exists. The name of a Windows device counts as taken. */
export function nameToId(
  name: string,
  { fallback, digitPrefix, taken = [] }: { fallback: string; digitPrefix: string; taken?: string[] },
): string {
  const slug = name
    .normalize('NFC')
    .toLowerCase()
    .replace(/[ßäöüı]/g, c => SPELLED_OUT[c])
    .normalize('NFKD')
    .toLowerCase()          // NFKD can bring capitals back: "™" is "TM"
    .replace(/[^a-z0-9\s-]/g, '')
    .replace(/[\s-]+/g, '_')
    .replace(/^_|_$/g, '');
  const id = /^[0-9]/.test(slug) ? digitPrefix + slug : slug || fallback;
  const used = new Set(taken);
  let free = id;
  for (let n = 2; used.has(free) || WINDOWS_DEVICE.test(free); n++) free = `${id}_${n}`;
  return free;
}
