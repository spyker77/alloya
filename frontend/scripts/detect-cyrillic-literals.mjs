#!/usr/bin/env node
// Flags hardcoded Cyrillic string literals in src/ .ts files — RU copy belongs in
// src/lib/i18n/ (messages-*.ts), where detect-missing-translations can see it. The
// intrinsic RU-data layers (i18n, generated SDK, content catalogs, legal/identity env
// config, the RU duration formatter) and comments are exempt. .svelte markup is out of
// scope (visible in review); this guards the .ts logic that is invisible to CI.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const srcRoot = join(frontendRoot, 'src');

const skipDirs = new Set(['node_modules', '.svelte-kit', 'build', 'coverage', 'paraglide']);

// Files/dirs where RU literals are intrinsic by design, not user-facing copy to translate.
const exemptRe = [
	/^src[/\\]lib[/\\]i18n[/\\]/, // message + lookup modules
	/^src[/\\]lib[/\\]data[/\\]/, // static content catalogs
	/[/\\]generated[/\\]/, // generated SDK
	/\.gen\.ts$/,
	/\.(test|spec)\.ts$/, // tests legitimately assert on RU strings
	/^src[/\\]lib[/\\]legal\.ts$/, // env-override config constants
	/^src[/\\]lib[/\\]identity\.ts$/,
	/^src[/\\]lib[/\\]utils[/\\]format\.ts$/, // RU duration formatter (units + plural forms)
	/^src[/\\]routes[/\\]dashboard[/\\]kitchen-sink[/\\]fixtures\.ts$/ // демо-данные dev-галереи
];

const cyrillicInString = /(['"`])[^'"`\n]*[А-Яа-яЁё][^'"`\n]*\1/;

function* walk(dir) {
	for (const entry of readdirSync(dir)) {
		if (skipDirs.has(entry)) continue;
		const p = join(dir, entry);
		if (statSync(p).isDirectory()) yield* walk(p);
		else if (entry.endsWith('.ts')) yield p;
	}
}

// Strip // line and /* */ block comments so only real string literals match.
function stripComments(src) {
	let out = '';
	let inBlock = false;
	for (let line of src.split('\n')) {
		if (inBlock) {
			const end = line.indexOf('*/');
			if (end === -1) {
				out += '\n';
				continue;
			}
			line = line.slice(end + 2);
			inBlock = false;
		}
		line = line.replace(/\/\*.*?\*\//g, '');
		const open = line.indexOf('/*');
		if (open !== -1) {
			inBlock = true;
			line = line.slice(0, open);
		}
		const lineComment = line.indexOf('//');
		if (lineComment !== -1) line = line.slice(0, lineComment);
		out += line + '\n';
	}
	return out;
}

const violations = [];
for (const file of walk(srcRoot)) {
	const rel = relative(frontendRoot, file);
	if (exemptRe.some((re) => re.test(rel))) continue;
	stripComments(readFileSync(file, 'utf8'))
		.split('\n')
		.forEach((line, i) => {
			if (cyrillicInString.test(line)) violations.push({ rel, line: i + 1, text: line.trim().slice(0, 100) });
		});
}

if (process.argv.includes('--count')) {
	console.log(`${violations.length} hardcoded Cyrillic literal(s) in .ts files`);
} else {
	console.log(`Hardcoded Cyrillic literals in .ts files: ${violations.length}`);
	for (const v of violations) console.log(`  ${v.rel}:${v.line}  ${v.text}`);
	if (violations.length > 0) {
		console.log(
			'\nMove RU copy into src/lib/i18n/messages-*.ts, or exempt the file in this script if it is an intrinsic RU-data layer.'
		);
	}
}

process.exit(violations.length > 0 && process.env.CI ? 1 : 0);
