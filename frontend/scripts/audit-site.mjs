// Objective site-wide QA over every marketing URL: HTTP status, console errors, failed requests,
// broken images, desktop + MOBILE horizontal overflow, title/description length (search snippets
// truncate), og:image, canonical, h1 count, alt text, dead links. Needs the dev stack up.
import { chromium } from 'playwright';

const VERTICALS = [
	'beauty',
	'clinics',
	'auto-dealers',
	'auto-repair',
	'hotels',
	'restaurants',
	'education',
	'real-estate',
	'ecommerce'
];
const ROLES = [
	'custom',
	'appointment',
	'confirmation',
	'qualification',
	'reactivation',
	'reminder',
	'sales',
	'support'
];
const OPERATORS = ['mts', 'beeline', 'megafon', 't2', 'yota'];
const PAGES = [
	'/',
	'/about',
	'/contacts',
	'/mcp',
	'/partner-agreement',
	'/partners',
	'/platform',
	'/pricing',
	'/privacy',
	'/terms',
	'/solutions/call-forwarding',
	'/solutions/golosovoy-robot',
	'/solutions/missed-calls',
	...VERTICALS.map((v) => `/solutions/${v}`),
	...ROLES.map((r) => `/assistants/${r}`),
	...OPERATORS.map((o) => `/solutions/call-forwarding/${o}`)
];

const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'light' });
await ctx.addInitScript(() => {
	localStorage.setItem('cookie-consent', 'accepted');
	localStorage.setItem('cookieConsent', 'accepted');
});
const rows = [];

for (const path of PAGES) {
	const page = await ctx.newPage();
	const errors = [],
		failed = [];
	page.on('console', (m) => {
		if (m.type() === 'error') errors.push(m.text().slice(0, 120));
	});
	page.on('requestfailed', (r) => failed.push(r.url().split('/').pop()));
	page.on('response', (r) => {
		if (r.status() >= 400) failed.push(`${r.status()} ${r.url().split('/').pop()}`);
	});

	let status;
	try {
		const resp = await page.goto('http://localhost' + path, { waitUntil: 'networkidle', timeout: 30000 });
		status = resp?.status() ?? 0;
	} catch (e) {
		rows.push({ path, fatal: String(e).slice(0, 80) });
		await page.close();
		continue;
	}

	const data = await page.evaluate(() => {
		const q = (s) => document.querySelector(s);
		const overflow =
			document.documentElement.scrollWidth > window.innerWidth + 1
				? document.documentElement.scrollWidth - window.innerWidth
				: 0;
		const h1s = [...document.querySelectorAll('h1')].map((h) => h.textContent.trim());
		const imgs = [...document.querySelectorAll('img')];
		return {
			title: document.title,
			desc: q('meta[name="description"]')?.content ?? '',
			ogImage: q('meta[property="og:image"]')?.content ?? '',
			canonical: q('link[rel="canonical"]')?.href ?? '',
			h1s,
			overflow,
			imgNoAlt: imgs.filter((i) => !i.hasAttribute('alt')).length,
			imgBroken: imgs.filter((i) => i.complete && i.naturalWidth === 0).map((i) => i.getAttribute('src')),
			emptyLinks: [...document.querySelectorAll('a[href="#"], a:not([href])')].length,
			textLen: (document.body.innerText || '').length
		};
	});

	// mobile overflow
	await page.setViewportSize({ width: 375, height: 812 });
	const mobileOverflow = await page.evaluate(() =>
		document.documentElement.scrollWidth > window.innerWidth + 1
			? document.documentElement.scrollWidth - window.innerWidth
			: 0
	);

	rows.push({
		path,
		status,
		...data,
		mobileOverflow,
		errors: errors.slice(0, 2),
		failed: [...new Set(failed)].slice(0, 3)
	});
	await page.close();
}
await browser.close();

const bad = [];
for (const r of rows) {
	const issues = [];
	if (r.fatal) issues.push(`FATAL ${r.fatal}`);
	if (r.status && r.status !== 200) issues.push(`HTTP ${r.status}`);
	if (!r.title) issues.push('no <title>');
	if (r.title && r.title.length > 60) issues.push(`title ${r.title.length}ch`);
	if (!r.desc) issues.push('no meta description');
	if (r.desc && (r.desc.length < 70 || r.desc.length > 160)) issues.push(`desc ${r.desc.length}ch`);
	if (!r.ogImage) issues.push('no og:image');
	if (!r.canonical) issues.push('no canonical');
	if (r.h1s && r.h1s.length !== 1) issues.push(`h1 count ${r.h1s.length}`);
	if (r.overflow) issues.push(`desktop overflow ${r.overflow}px`);
	if (r.mobileOverflow) issues.push(`MOBILE overflow ${r.mobileOverflow}px`);
	if (r.imgNoAlt) issues.push(`${r.imgNoAlt} img no alt`);
	if (r.imgBroken?.length) issues.push(`broken img ${r.imgBroken.join(',')}`);
	if (r.emptyLinks) issues.push(`${r.emptyLinks} dead links`);
	if (r.errors?.length) issues.push(`console: ${r.errors.join(' | ')}`);
	if (r.failed?.length) issues.push(`net: ${r.failed.join(',')}`);
	if (issues.length) bad.push(`${r.path}\n    ${issues.join('\n    ')}`);
}
console.log(`\nAUDITED ${rows.length} pages\n`);
console.log(bad.length ? bad.join('\n') : 'no objective issues found');
console.log(
	`\nTITLE LENGTHS: ${Math.min(...rows.map((r) => r.title?.length || 0))}–${Math.max(...rows.map((r) => r.title?.length || 0))}`
);
