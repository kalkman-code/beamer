import fs from 'node:fs';

const [beforePath, afterPath, destination] = process.argv.slice(2);
if (!beforePath || !afterPath || !destination) {
  throw new Error('Usage: node tools/onerow_inventory_report.mjs BEFORE.json AFTER.json REPORT.md');
}
const before = JSON.parse(fs.readFileSync(beforePath, 'utf8'));
const after = JSON.parse(fs.readFileSync(afterPath, 'utf8'));
const escape = value => String(value ?? '').replaceAll('|', '\\|').replaceAll('\n', ' ');
const records = report => [
  ...report.rows.map(row => ({...row, kind: 'row'})),
  ...(report.switch_states ?? []).map(row => ({...row, kind: 'switch'})),
  ...(report.choice_states ?? []).map(row => ({...row, kind: 'choice'})),
  ...(report.nested ?? []).map(row => ({...row, kind: 'nested'})),
];
const count = row => row.count ?? row.controls;
const opens = row => Boolean(row.expanded ?? row.opens ?? row.disclosure);
const key = row => row.row ?? (row.kind === 'nested'
  ? `${row.page}/${row.parent}/nested-${row.index}/${row.title}` : `${row.page}/${row.key}`);
const group = report => {
  const result = new Map();
  for (const row of records(report)) {
    const name = key(row);
    if (!result.has(name)) result.set(name, []);
    result.get(name).push(row);
  }
  return result;
};
const oldGroups = group(before), newGroups = group(after);
const counts = rows => [...new Set(rows.map(count))].sort((a, b) => a - b).join(', ') || 'absent';
const single = rows => rows.filter(row => count(row) === 1 && opens(row)).length;
const multi = rows => rows.filter(row => count(row) >= 2 && opens(row)).length;
const allBefore = records(before), allAfter = records(after);
const lines = [
  '# Generated desktop row inventory', '',
  `Platform: ${after.platform ?? 'AppKit'}. Baseline: ${before.baseline_ref ?? 'a2ee16e3c'}.`, '',
  'Rows are discovered from native widgets. Count ranges include the generated state probes; no row-name list selects membership.', '',
  '| Measure | Before | After |', '| --- | ---: | ---: |',
  `| All recorded row/state observations | ${allBefore.length} | ${allAfter.length} |`,
  `| Distinct row identities | ${oldGroups.size} | ${newGroups.size} |`,
  `| Openings to exactly one control | ${single(allBefore)} | ${single(allAfter)} |`,
  `| Openings to two or more controls | ${multi(allBefore)} | ${multi(allAfter)} |`, '',
  'The complete machine-readable files retain fixture, page, Design tab, switch value and selector/tab index for each observation.', '',
  '| Row | Title | Before control counts | After control counts | One-control openings before/after | Multi-control openings after |',
  '| --- | --- | --- | --- | ---: | ---: |',
];
for (const name of [...new Set([...oldGroups.keys(), ...newGroups.keys()])].sort()) {
  const old = oldGroups.get(name) ?? [], next = newGroups.get(name) ?? [];
  const title = next.find(row => row.title)?.title ?? old.find(row => row.title)?.title ?? '';
  lines.push(`| ${escape(name)} | ${escape(title)} | ${counts(old)} | ${counts(next)} | ${single(old)}/${single(next)} | ${multi(next)} |`);
}
lines.push('', '## Controls in retained multi-control disclosures', '');
for (const [name, rows] of [...newGroups].sort(([a], [b]) => a.localeCompare(b))) {
  const retained = rows.filter(row => count(row) >= 2 && opens(row));
  if (!retained.length) continue;
  const names = new Set(retained.flatMap(row => Array.isArray(row.controls)
    ? row.controls.map(control => control.name || control.type) : row.names ?? []));
  lines.push(`- ${escape(name)}: ${[...names].map(escape).join('; ') || 'See the state records for control names.'}`);
}
lines.push('', '## Probe boundaries', '',
  'This is a finite state matrix, with every available row enumerated in each visited state. Signals are blocked for generic selector/tab and unbound switch probes to prevent device or service actions. Config-bound switch probes also run the native configuration reflection path. This does not claim all possible combinations of user data.', '',
  `Actual pages: ${(after.page_keys ?? after.pages_visited ?? []).join(', ')}.`,
  `Requested page names absent as top-level Qt destinations: ${(after.requested_page_absence ?? []).join(', ') || 'none'}.`, '');
fs.writeFileSync(destination, lines.join('\n'), 'utf8');
console.log(JSON.stringify({observationsBefore: allBefore.length, observationsAfter: allAfter.length,
  rowsBefore: oldGroups.size, rowsAfter: newGroups.size,
  singleOpeningsBefore: single(allBefore), singleOpeningsAfter: single(allAfter),
  multiOpeningsBefore: multi(allBefore), multiOpeningsAfter: multi(allAfter)}));
