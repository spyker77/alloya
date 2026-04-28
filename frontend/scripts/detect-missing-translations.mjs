#!/usr/bin/env node
/**
 * Catches backend-emitted i18n keys that have no matching export in
 * ``src/lib/i18n/messages.ts``. Without this check a missing translation
 * silently degrades to the raw key (``translateKey()`` falls back to its
 * input), which is exactly the bug we hit when the paraglide removal in
 * 2aa9b2c dropped the ``integrations_*_name`` / ``_description`` keys —
 * the integrations page rendered ``integrations_yclients_name`` literally.
 *
 * Static ``m.foo()`` calls are already caught by TypeScript. This script
 * exists for the dynamic ``translateKey(backendKey)`` path: keys flow from
 * Python ``_i18n_key="..."`` literals through the API into the frontend,
 * so neither side knows about the other's set unilaterally — but together
 * they have to agree.
 *
 * Usage:
 *   node scripts/detect-missing-translations.mjs           # prints missing keys
 *   node scripts/detect-missing-translations.mjs --count   # count only
 *
 * Exit codes: non-zero in CI when any backend key is missing a frontend
 * translation; zero locally so it stays advisory during prototyping.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const repoRoot = join(frontendRoot, '..');
const messagesPath = join(frontendRoot, 'src/lib/i18n/messages.ts');
const backendRoot = join(repoRoot, 'backend/src');

const exportRe = /^export const (\w+)\s*=/gm;
// Match backend literals of the form ``something_i18n_key="some_key"`` (or
// single-quoted). The key is restricted to the lowercase-snake form we
// actually use — keeps us from picking up unrelated assignments.
const backendKeyRe = /[a-z_]+_i18n_key\s*=\s*["']([a-z][a-z0-9_]*)["']/g;

const messagesSrc = readFileSync(messagesPath, 'utf8');
const exportedKeys = new Set([...messagesSrc.matchAll(exportRe)].map((m) => m[1]));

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

// ``required`` maps each backend key to one example source location, so the
// output is actionable (you immediately know which provider/channel needs a
// translation added). Multiple sites for the same key are common; we only
// surface the first to keep noise low.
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
	console.log(`Translated in messages.ts:    ${required.size - missing.length}`);
	console.log(`Missing:                      ${missing.length}`);
	if (missing.length > 0) {
		console.log('\nMissing translations (key — first reference):');
		for (const k of missing) console.log(`  ${k}  —  ${required.get(k)}`);
	}
}

process.exit(missing.length > 0 && process.env.CI ? 1 : 0);
