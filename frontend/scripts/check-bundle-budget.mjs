import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = new URL('..', import.meta.url).pathname;
const BUILD = join(ROOT, 'build');

const BUDGETS = [
	{
		dir: 'server/chunks',
		match: /^messages-.*\.js$/,
		maxKB: 700,
		label: 'server messages chunk (700 KB budget)'
	},
	{
		dir: 'client/_app/immutable/chunks',
		match: /\.js$/,
		aggregate: true,
		maxKB: 2500,
		label: 'client JS total (2.5 MB budget)'
	}
];

const ENTRY_BUDGETS = [
	{ page: 'index', maxGzipKB: 260 },
	{ page: 'platform', maxGzipKB: 215 },
	{ page: 'pricing', maxGzipKB: 225 }
];
const MAX_ENTRY_MODULES = 80;

let failed = 0;
for (const budget of BUDGETS) {
	const dirPath = join(BUILD, budget.dir);
	let files;
	try {
		files = readdirSync(dirPath).filter((f) => budget.match.test(f));
	} catch (err) {
		console.error(`FAIL  ${budget.label}: ${dirPath} not found (${err.code ?? err.message})`);
		failed++;
		continue;
	}
	if (files.length === 0) {
		console.error(`FAIL  ${budget.label}: nothing matched in ${budget.dir} — the budget guards nothing`);
		failed++;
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

for (const { page, maxGzipKB } of ENTRY_BUDGETS) {
	try {
		const html = readFileSync(join(BUILD, 'prerendered', `${page}.html`), 'utf8');
		const paths = new Set(
			[...html.matchAll(/<link\b[^>]*\brel="modulepreload"[^>]*>/g)]
				.map(([link]) => new URL(link.match(/\bhref="([^"]+)"/)[1], `https://alloya.invalid/${page}`).pathname)
				.filter((path) => path.startsWith('/_app/immutable/') && path.endsWith('.js'))
		);
		if (paths.size === 0) throw new Error('No preloaded modules; the budget guards nothing');
		const gzipKB = [...paths].reduce((sum, path) => sum + statSync(join(BUILD, 'client', `${path}.gz`)).size, 0) / 1024;
		const details = `${page}: ${paths.size}/${MAX_ENTRY_MODULES} modules, ${gzipKB.toFixed(1)}/${maxGzipKB} KB gzip`;
		if (paths.size > MAX_ENTRY_MODULES || gzipKB > maxGzipKB) {
			console.error(`FAIL  preloaded JavaScript ${details}`);
			failed++;
		} else {
			console.log(`ok    preloaded JavaScript ${details}`);
		}
	} catch (error) {
		console.error(`FAIL  preloaded JavaScript ${page}: ${error.message}`);
		failed++;
	}
}

if (failed > 0) {
	console.error(`\n${failed} bundle-budget violation(s).`);
	process.exit(1);
}
console.log('\nAll bundle budgets within limits.');
