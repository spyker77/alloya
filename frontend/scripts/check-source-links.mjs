import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const source = readFileSync(join(root, 'src/lib/data/industry-verticals.ts'), 'utf8');

const NOT_FOUND_MARKERS = ['такой страницы нет', 'страница не найдена', 'page not found', 'ничего не найдено'];
const GONE_STATUSES = new Set([404, 410]);
const BROWSER_HEADERS = {
	'user-agent':
		'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36',
	'accept-language': 'ru-RU,ru;q=0.9'
};
const TIMEOUT_MS = 20000;
const DOCUMENT_ID = /^\d{4,}$/;

function looksLikeASection(url) {
	const segments = new URL(url).pathname.split('/').filter(Boolean).map(decodeURIComponent);
	if (segments.length === 0) return 'points at the site root';
	const last = segments[segments.length - 1];
	const identifies = (segment) => DOCUMENT_ID.test(segment) || /[0-9a-f]{16,}/i.test(segment);
	if (segments.some(identifies)) return null;
	if (/\d{4,}/.test(last)) return null;
	if (last.split(/[-_.]/).filter(Boolean).length >= 3) return null;
	return `points at a section index (/${segments.join('/')}), not a document`;
}

function citedLinks() {
	const links = [];
	let vertical = 'unknown';
	for (const line of source.split('\n')) {
		const slug = line.match(/slug:\s*'([^']+)'/);
		if (slug) vertical = slug[1];
		const name = line.match(/name:\s*'((?:[^'\\]|\\.)*)'/);
		if (name) links.push({ vertical, name: name[1], url: null });
		const url = line.match(/url:\s*'([^']+)'/);
		if (url && links.length > 0 && links[links.length - 1].url === null) links[links.length - 1].url = url[1];
	}
	return links.filter((l) => l.url);
}

async function verdictFor(url) {
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
	try {
		const response = await fetch(url, { redirect: 'follow', signal: controller.signal, headers: BROWSER_HEADERS });
		if (GONE_STATUSES.has(response.status)) return { broken: `HTTP ${response.status}` };
		if (!response.ok) return { unverified: `HTTP ${response.status} — the host refused an automated request` };
		const body = (await response.text()).toLowerCase();
		if (NOT_FOUND_MARKERS.some((marker) => body.includes(marker))) return { broken: 'renders a not-found page' };
		const landed = new URL(response.url);
		if (landed.pathname === '/' && new URL(url).pathname !== '/') return { broken: `redirected to ${landed.origin}/` };
		return {};
	} catch (err) {
		return { unverified: `unreachable — ${err.name === 'AbortError' ? 'timed out' : err.message}` };
	} finally {
		clearTimeout(timer);
	}
}

const links = citedLinks();
const broken = [];
const unsourced = [];
const unverified = [];
for (const link of links) {
	const verdict = await verdictFor(link.url);
	const entry = `${link.vertical}: ${link.url}\n     cited as «${link.name}»`;
	const section = looksLikeASection(link.url);
	if (verdict.broken) broken.push(`${entry}\n     ${verdict.broken}`);
	else if (section) unsourced.push(`${entry}\n     ${section}`);
	else if (verdict.unverified) unverified.push(`${entry}\n     ${verdict.unverified}`);
}

if (unverified.length > 0) {
	console.log(
		`${unverified.length} of ${links.length} link(s) could not be checked automatically — open them by hand:\n`
	);
	for (const entry of unverified) console.log(`  ? ${entry}\n`);
}
if (unsourced.length > 0) {
	console.log(`${unsourced.length} of ${links.length} link(s) cannot substantiate a specific figure:\n`);
	for (const entry of unsourced) console.log(`  ~ ${entry}\n`);
}
if (broken.length > 0) {
	console.error(`${broken.length} of ${links.length} cited source link(s) do not exist:\n`);
	for (const entry of broken) console.error(`  ✗ ${entry}\n`);
	console.error('A statistic on a marketing page must cite a document a reader can open.');
	process.exit(1);
}
console.log(`${links.length - unverified.length} of ${links.length} cited source links resolve`);
