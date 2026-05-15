#!/usr/bin/env node
// Backend `_i18n_key="..."` literals must have matching exports in messages.ts —
// `translateKey()` silently falls back to the raw key string otherwise.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const repoRoot = join(frontendRoot, '..');
const messagesPaths = [
	join(frontendRoot, 'src/lib/i18n/messages-website.ts'),
	join(frontendRoot, 'src/lib/i18n/messages-dashboard.ts'),
	join(frontendRoot, 'src/lib/i18n/messages-shared.ts')
];
const backendRoot = join(repoRoot, 'backend/src');

const exportRe = /^export const (\w+)\s*=/gm;
const backendKeyRe = /[a-z_]+_i18n_key\s*=\s*["']([a-z][a-z0-9_]*)["']/g;

const exportedKeys = new Set();
for (const p of messagesPaths) {
	const src = readFileSync(p, 'utf8');
	for (const m of src.matchAll(exportRe)) exportedKeys.add(m[1]);
}

const skipDirs = new Set([
	'__pycache__',
	'.venv',
	'venv',
	'.pytest_cache',
	'.mypy_cache',
	'.ruff_cache',
	'node_modules'
]);
const includeExt = /\.py$/;

function* walk(dir) {
	for (const entry of readdirSync(dir)) {
		if (skipDirs.has(entry)) continue;
		const p = join(dir, entry);
		const st = statSync(p);
		if (st.isDirectory()) yield* walk(p);
		else if (includeExt.test(entry)) yield p;
	}
}

// One example source location per key keeps output actionable.
const required = new Map();
for (const file of walk(backendRoot)) {
	const src = readFileSync(file, 'utf8');
	for (const m of src.matchAll(backendKeyRe)) {
		const key = m[1];
		if (!required.has(key)) required.set(key, file.replace(`${repoRoot}/`, ''));
	}
}

const missing = [...required.keys()].filter((k) => !exportedKeys.has(k)).sort();

const countOnly = process.argv.includes('--count');
if (countOnly) {
	console.log(`${missing.length} missing translation(s) of ${required.size} backend keys`);
} else {
	console.log(`Backend i18n keys referenced: ${required.size}`);
	console.log(`Translated in i18n bundles:   ${required.size - missing.length}`);
	console.log(`Missing:                      ${missing.length}`);
	if (missing.length > 0) {
		console.log('\nMissing translations (key — first reference):');
		for (const k of missing) console.log(`  ${k}  —  ${required.get(k)}`);
	}
}

process.exit(missing.length > 0 && process.env.CI ? 1 : 0);
