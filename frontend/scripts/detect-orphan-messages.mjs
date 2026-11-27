import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const repoRoot = join(frontendRoot, '..');
const messagesPaths = [
	join(frontendRoot, 'src/lib/i18n/messages-website.ts'),
	join(frontendRoot, 'src/lib/i18n/messages-legal.ts'),
	join(frontendRoot, 'src/lib/i18n/messages-dashboard.ts'),
	join(frontendRoot, 'src/lib/i18n/messages-shared.ts')
];
const exportRe = /^export const (\w+)\s*=/gm;
const messageRefs = /\bm\.([A-Za-z_][A-Za-z0-9_]*)/g;
const sharedMessageRefs = /\bshared\.([A-Za-z_][A-Za-z0-9_]*)/g;
const backendKeyRe = /[a-z_]+_i18n_key\s*=\s*["']([a-z][a-z0-9_]*)["']/g;

const allKeys = new Set();
for (const p of messagesPaths) {
	const src = readFileSync(p, 'utf8');
	for (const m of src.matchAll(exportRe)) allKeys.add(m[1]);
}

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

const messagesPathSet = new Set(messagesPaths);
const used = new Set();
const usedInProduct = new Set();
for (const rootDir of ['src', 'tests']) {
	for (const file of walk(join(frontendRoot, rootDir), includeFrontendExt)) {
		if (messagesPathSet.has(file)) continue;
		const src = readFileSync(file, 'utf8');
		const patterns = [messageRefs];
		if (src.includes("import * as shared from '#lib/i18n/messages-shared.js'")) patterns.push(sharedMessageRefs);
		for (const pattern of patterns) {
			for (const match of src.matchAll(pattern)) {
				used.add(match[1]);
				if (rootDir === 'src') usedInProduct.add(match[1]);
			}
		}
	}
}

const backendRoot = join(repoRoot, 'backend/src');
if (existsSync(backendRoot)) {
	for (const file of walk(backendRoot, includeBackendExt)) {
		const src = readFileSync(file, 'utf8');
		for (const m of src.matchAll(backendKeyRe)) {
			used.add(m[1]);
			usedInProduct.add(m[1]);
		}
	}
}

const orphans = [...allKeys].filter((k) => !used.has(k)).sort();
const testOnly = [...allKeys].filter((k) => used.has(k) && !usedInProduct.has(k)).sort();

const countOnly = process.argv.includes('--count');
if (countOnly) {
	console.log(`${orphans.length} orphan keys, ${testOnly.length} test-only keys (of ${allKeys.size} total)`);
} else {
	console.log(`Total message keys: ${allKeys.size}`);
	console.log(`Used: ${allKeys.size - orphans.length}`);
	console.log(`Orphans: ${orphans.length}`);
	if (orphans.length > 0) {
		console.log('\nOrphaned keys:');
		for (const k of orphans) console.log(`  ${k}`);
	}
	if (testOnly.length > 0) {
		console.log('\nReferenced only by tests (dead in the product):');
		for (const k of testOnly) console.log(`  ${k}`);
	}
}

process.exit(orphans.length + testOnly.length > 0 ? 1 : 0);
