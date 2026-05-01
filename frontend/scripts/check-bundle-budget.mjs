#!/usr/bin/env node
/**
 * Asserts the built artifacts don't balloon past a sensible ceiling.
 *
 * Budgets are generous headroom above today's measured sizes (captured at
 * the end of the paraglide→plain-TS migration + orphan cleanup). They catch
 * accidental regressions (e.g. someone adds ``import * as something`` that
 * pulls in a massive new dep, or re-introduces paraglide runtime by accident)
 * without flipping red on routine copy additions.
 *
 * Run after ``npm run build``. CI-friendly: exits non-zero on overage.
 *
 * Tighten the budget when you've done a real shrink (e.g. route-splitting
 * ``messages.ts``) so the new low-water mark sticks.
 */
import { readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = new URL('..', import.meta.url).pathname;
const BUILD = join(ROOT, 'build');

/** Each target: a glob-like prefix to find under ``build/``, a kB ceiling, a description. */
const BUDGETS = [
	{
		dir: 'server/chunks',
		match: /^messages-.*\.js$/,
		maxKB: 700,
		label: 'server messages chunk (~590 KB today after legal docs; 700 KB budget)'
	},
	{
		dir: 'client/_app/immutable/chunks',
		match: /\.js$/,
		aggregate: true,
		maxKB: 2500,
		label: 'client JS total (~1.5 MB today; 2.5 MB budget)'
	}
];

let failed = 0;
for (const budget of BUDGETS) {
	const dirPath = join(BUILD, budget.dir);
	let files;
	try {
		files = readdirSync(dirPath).filter((f) => budget.match.test(f));
	} catch (err) {
		console.error(`skip ${budget.label}: ${dirPath} not found (${err.code ?? err.message})`);
		continue;
	}
	if (files.length === 0) {
		console.error(`skip ${budget.label}: no files match in ${budget.dir}`);
		continue;
	}
	if (budget.aggregate) {
		const totalBytes = files.reduce((sum, f) => sum + statSync(join(dirPath, f)).size, 0);
		const kb = (totalBytes / 1024).toFixed(1);
		if (totalBytes / 1024 > budget.maxKB) {
			console.error(`FAIL  ${budget.label}: ${kb} KB > ${budget.maxKB} KB`);
			failed++;
		} else {
			console.log(`ok    ${budget.label}: ${kb} KB`);
		}
	} else {
		for (const f of files) {
			const bytes = statSync(join(dirPath, f)).size;
			const kb = (bytes / 1024).toFixed(1);
			if (bytes / 1024 > budget.maxKB) {
				console.error(`FAIL  ${budget.label}: ${f} ${kb} KB > ${budget.maxKB} KB`);
				failed++;
			} else {
				console.log(`ok    ${budget.label}: ${f} ${kb} KB`);
			}
		}
	}
}

if (failed > 0) {
	console.error(`\n${failed} bundle-budget violation(s).`);
	process.exit(1);
}
console.log('\nAll bundle budgets within limits.');
