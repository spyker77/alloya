#!/usr/bin/env node
// Flags bare English string literals assigned to state that reaches the screen. The
// counterpart to detect-cyrillic-literals: that one stops RU copy being hardcoded into
// .ts, this one stops EN copy being hardcoded into user-visible error state. Both halves
// are needed — an English literal in #error rendered in an <Alert> is invisible to the
// Cyrillic check precisely because it contains no Cyrillic.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const srcRoot = join(frontendRoot, 'src');

const skipDirs = new Set(['node_modules', '.svelte-kit', 'build', 'coverage', 'paraglide']);
const exemptRe = [/^src[/\\]lib[/\\]i18n[/\\]/, /[/\\]generated[/\\]/];

// Assignments whose value is shown to a user: error banners, toasts, end-state reasons.
// Assignment only (never `key:`), so Tailwind variant maps like `error: 'bg-error-muted'` are not hits.
const userVisibleAssignment = /(?:this\.#error|this\.error|\berrorHint|\berror)\s*=\s*(['"])([^'"\n]{2,})\1/g;
const endStateReason = /\breason:\s*(['"])([^'"\n]{2,})\1/g;
const cssClassList = /^[a-z0-9-]+(\s+[a-z0-9-]+)*$/;

function walk(dir, out = []) {
	for (const entry of readdirSync(dir)) {
		if (skipDirs.has(entry)) continue;
		const full = join(dir, entry);
		if (statSync(full).isDirectory()) walk(full, out);
		else if (/\.(ts|svelte)$/.test(entry)) out.push(full);
	}
	return out;
}

const offenders = [];
for (const file of walk(srcRoot)) {
	const rel = relative(frontendRoot, file);
	if (exemptRe.some((re) => re.test(rel))) continue;

	const source = readFileSync(file, 'utf8');
	for (const pattern of [userVisibleAssignment, endStateReason]) {
		for (const match of source.matchAll(pattern)) {
			const value = match[2];
			if (!/[a-z]/i.test(value)) continue;
			if (cssClassList.test(value)) continue;
			const line = source.slice(0, match.index).split('\n').length;
			offenders.push(`${rel}:${line} ${JSON.stringify(value)}`);
		}
	}
}

if (offenders.length > 0) {
	console.error('User-visible strings must come from src/lib/i18n/messages-*.ts:');
	for (const offender of offenders) console.error(`  ${offender}`);
	process.exit(1);
}

if (process.argv.includes('--count')) {
	console.log('Hardcoded user-visible strings: 0');
}
