import { readFileSync, readdirSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendRoot = join(fileURLToPath(import.meta.url), '..', '..');
const srcRoot = join(frontendRoot, 'src');
const skipDirs = new Set(['node_modules', '.svelte-kit', 'build', 'coverage', 'paraglide', 'generated']);

function sources(dir) {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return skipDirs.has(entry.name) ? [] : sources(path);
		return /\.(svelte|ts)$/.test(entry.name) ? [path] : [];
	});
}

const generated = readFileSync(join(srcRoot, 'lib/api/generated/types.gen.ts'), 'utf8');
const enumValues = new Map();
for (const [, name, body] of generated.matchAll(/export const (\w+Enum) = \{([\s\S]*?)\} as const;/g)) {
	enumValues.set(name, new Set([...body.matchAll(/\w+:\s*'([^']+)'/g)].map((m) => m[1])));
}

const constants = readFileSync(join(srcRoot, 'lib/constants.ts'), 'utf8');
const aliasOf = new Map([...constants.matchAll(/(\w+Enum) as (\w+)/g)].map(([, name, alias]) => [alias, name]));

const offenders = [];
for (const path of sources(srcRoot)) {
	const text = readFileSync(path, 'utf8');
	const imported = [...text.matchAll(/import \{([^}]*)\} from '#lib\/constants\.js';/g)]
		.flatMap((m) => m[1].split(','))
		.map((n) => n.trim())
		.filter((n) => aliasOf.has(n));
	if (imported.length === 0) continue;

	const owned = new Map();
	for (const alias of imported) {
		for (const value of enumValues.get(aliasOf.get(alias)) ?? []) owned.set(value, alias);
	}
	const localUnions = new Set(
		[...text.matchAll(/type \w+\s*=\s*((?:\s*'[^']+'\s*\|?)+)/g)].flatMap((m) =>
			[...m[1].matchAll(/'([^']+)'/g)].map((v) => v[1])
		)
	);
	text.split('\n').forEach((line, i) => {
		for (const m of line.matchAll(/(?:===|!==)\s*'([a-z_]+)'|case\s+'([a-z_]+)':/g)) {
			const value = m[1] ?? m[2];
			if (owned.has(value) && !localUnions.has(value)) {
				offenders.push(`${relative(srcRoot, path)}:${i + 1}  '${value}' — use ${owned.get(value)}`);
			}
		}
	});
}

if (process.argv.includes('--count')) console.log(`${offenders.length} enum literal(s) in files that import the enum`);
if (offenders.length > 0) {
	console.error(offenders.join('\n'));
	process.exit(1);
}
