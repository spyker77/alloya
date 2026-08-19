#!/usr/bin/env node
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const routes = join(fileURLToPath(import.meta.url), '..', '..', 'src/routes/dashboard');

const NO_TYPED_WORK = new Set(['calls/[id]']);

function pages(dir) {
	const out = [];
	for (const entry of readdirSync(dir)) {
		const full = join(dir, entry);
		if (statSync(full).isDirectory()) out.push(...pages(full));
		else if (entry === '+page.svelte') out.push(full);
	}
	return out;
}

const offenders = [];
for (const path of pages(routes)) {
	const route = path.slice(path.indexOf('dashboard/') + 'dashboard/'.length).replace('/+page.svelte', '');
	if (route.includes('kitchen-sink') || NO_TYPED_WORK.has(route)) continue;
	if (!/(^|\/)(new|\[id\])$/.test(route)) continue;
	const src = readFileSync(path, 'utf8');
	if ((src.match(/\$state[<(]/g) || []).length < 3) continue;
	if (!src.includes('trackUnsaved')) offenders.push(route);
}

if (offenders.length) {
	console.error(`${offenders.length} create/edit page(s) can lose typed work on navigation:\n`);
	for (const o of offenders) console.error(`  ✗ dashboard/${o} — holds form state but never calls trackUnsaved()`);
	console.error('\n  Add trackUnsaved(id, snapshot), capture() ONCE on mount (an $effect re-baselines on every');
	console.error('  keystroke so the guard never fires), and release() before the post-save goto.');
	process.exit(1);
}
console.log('all create/edit pages guard unsaved work');
