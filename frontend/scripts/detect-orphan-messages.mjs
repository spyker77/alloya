#!/usr/bin/env node
/**
 * Finds message keys exported from ``src/lib/i18n/messages.ts`` that have
 * no call sites anywhere under ``src/``.
 *
 * Detection covers two reference styles:
 *   1. Static ``m.key()`` namespace calls in any frontend source.
 *   2. Dynamic ``translateKey(backendKey)`` lookups, where the key flows
 *      from a backend ``_i18n_key="..."`` Python literal — those are the
 *      integration provider names, notification channel labels, auth-field
 *      labels, etc. We scan ``backend/src`` for those literals and treat
 *      them as legitimate references; otherwise the script would flag
 *      everything that's only reached at runtime.
 *
 * Usage:
 *   node scripts/detect-orphan-messages.mjs           # prints orphan keys
 *   node scripts/detect-orphan-messages.mjs --count   # prints count only
 */
import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const repoRoot = join(frontendRoot, '..');
const messagesPath = join(frontendRoot, 'src/lib/i18n/messages.ts');
const exportRe = /^export const (\w+)\s*=/gm;
// Identifier regex matches the subset of JS identifiers actually used as
// message keys: letters, digits, underscores. ASCII-only by convention —
// no $ (JS allows it, we don't) and no non-ASCII characters. Case-sensitive,
// since keys mix snake_case and camelCase (e.g. ``dashboard_completedCount``).
const refRe = /\bm\.([A-Za-z_][A-Za-z0-9_]*)/g;
// Backend literals of the form ``something_i18n_key="some_key"``; matches
// the same set of references covered by ``detect-missing-translations``.
const backendKeyRe = /[a-z_]+_i18n_key\s*=\s*["']([a-z][a-z0-9_]*)["']/g;

const messagesSrc = readFileSync(messagesPath, 'utf8');
const allKeys = new Set([...messagesSrc.matchAll(exportRe)].map((m) => m[1]));

const skipDirs = new Set([
	'node_modules',
	'.svelte-kit',
	'build',
	'coverage',
	'generated',
	'paraglide',
	'__pycache__',
	'.venv',
	'venv',
	'.pytest_cache',
	'.mypy_cache',
	'.ruff_cache'
]);
const includeFrontendExt = /\.(ts|svelte|js|mjs)$/;
const includeBackendExt = /\.py$/;

function* walk(dir, extRe) {
	for (const entry of readdirSync(dir)) {
		if (skipDirs.has(entry)) continue;
		const p = join(dir, entry);
		const st = statSync(p);
		if (st.isDirectory()) yield* walk(p, extRe);
		else if (extRe.test(entry)) yield p;
	}
}

const used = new Set();
// Walk both ``src/`` and ``tests/`` — a key referenced by a test but not by
// production code is still a legitimate use (e.g. plural-integration tests
// that lock in Russian wordings).
for (const rootDir of ['src', 'tests']) {
	for (const file of walk(join(frontendRoot, rootDir), includeFrontendExt)) {
		// Skip messages.ts itself — self-references there don't count as usage.
		if (file === messagesPath) continue;
		const src = readFileSync(file, 'utf8');
		for (const m of src.matchAll(refRe)) used.add(m[1]);
	}
}

// Pull in dynamic references emitted by the Python backend. These don't
// appear as ``m.foo()`` anywhere in the frontend — they come over the wire
// and are resolved at runtime by ``translateKey()``. Without this pass the
// integration provider names + auth-field labels would all read as orphans.
const backendRoot = join(repoRoot, 'backend/src');
if (existsSync(backendRoot)) {
	for (const file of walk(backendRoot, includeBackendExt)) {
		const src = readFileSync(file, 'utf8');
		for (const m of src.matchAll(backendKeyRe)) used.add(m[1]);
	}
}

const orphans = [...allKeys].filter((k) => !used.has(k)).sort();

const countOnly = process.argv.includes('--count');
if (countOnly) {
	console.log(`${orphans.length} orphan keys (of ${allKeys.size} total)`);
} else {
	console.log(`Total message keys: ${allKeys.size}`);
	console.log(`Used: ${allKeys.size - orphans.length}`);
	console.log(`Orphans: ${orphans.length}`);
	if (orphans.length > 0) {
		console.log('\nOrphaned keys:');
		for (const k of orphans) console.log(`  ${k}`);
	}
}

process.exit(orphans.length > 0 && process.env.CI ? 1 : 0);
