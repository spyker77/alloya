import { auditSettings, readInputMode, verifyInputMode, verifyViewportWidth } from './audit-browser.mjs';

export function sitemapPages(xml) {
	const doc = new DOMParser().parseFromString(xml, 'application/xml');
	if (doc.querySelector('parsererror') || doc.documentElement.localName !== 'urlset') {
		throw new Error('Invalid sitemap: expected an XML urlset');
	}
	const entries = [...doc.documentElement.children];
	if (!entries.length) throw new Error('Sitemap has no pages');
	const pages = new Map();
	let origin;
	for (const entry of entries) {
		const locations = [...entry.children].filter((child) => child.localName === 'loc');
		if (entry.localName !== 'url' || locations.length !== 1) throw new Error('Invalid sitemap URL entry');
		const url = new URL(locations[0].textContent.trim());
		origin ??= url.origin;
		if (
			!['http:', 'https:'].includes(url.protocol) ||
			url.origin !== origin ||
			url.username ||
			url.password ||
			url.search ||
			url.hash ||
			url.pathname.startsWith('//')
		) {
			throw new Error(`Invalid sitemap location: ${url.origin}${url.pathname}`);
		}
		pages.set(url.pathname, { path: url.pathname, canonical: url.href });
	}
	return [...pages.values()];
}

export function pageFindings(row) {
	const failures = [];
	const warnings = [];
	if (row.fatal) return { failures: [`FATAL ${row.fatal}`], warnings };
	if (row.status !== 200) failures.push(`HTTP ${row.status ?? 'no response'}`);
	if (!row.title?.trim()) failures.push('no <title>');
	else if (row.title.length > 60) warnings.push(`title ${row.title.length}ch (review snippet presentation)`);
	if (!row.desc?.trim()) failures.push('no meta description');
	else if (row.desc.length < 70 || row.desc.length > 160)
		warnings.push(`desc ${row.desc.length}ch (review snippet presentation)`);
	if (!row.ogImage) failures.push('no og:image');
	if (!row.canonical) failures.push('no canonical');
	else if (row.canonical !== row.expectedCanonical)
		failures.push(`canonical ${row.canonical}, expected ${row.expectedCanonical}`);
	if (row.h1s?.length !== 1 || !row.h1s[0]?.trim())
		failures.push(`h1 count ${row.h1s?.length ?? 0} (expected one nonempty heading)`);
	if (row.overflow) failures.push(`initial viewport overflow ${row.overflow}px`);
	if (row.mobileOverflow) failures.push(`narrow viewport overflow ${row.mobileOverflow}px`);
	if (row.imgNoAlt) failures.push(`${row.imgNoAlt} img no alt`);
	if (row.imgBroken?.length) failures.push(`broken img ${row.imgBroken.join(',')}`);
	if (row.emptyLinks) failures.push(`${row.emptyLinks} empty link targets`);
	if (row.errors?.length) failures.push(`console/runtime: ${row.errors.join(' | ')}`);
	if (row.failed?.length) failures.push(`net: ${row.failed.join(',')}`);
	return { failures, warnings };
}

export function reportResults(rows) {
	const failures = [];
	const warnings = [];
	for (const row of rows) {
		const found = pageFindings(row);
		const label = row.profile ? `${row.path} [${row.profile}]` : row.path;
		if (found.failures.length) failures.push(`${label}\n    ${found.failures.join('\n    ')}`);
		if (found.warnings.length) warnings.push(`${label}\n    ${found.warnings.join('\n    ')}`);
	}
	if (!rows.length) failures.push('No pages audited');
	console.log(`\nAUDITED ${rows.length} page/profile checks\n`);
	if (failures.length) console.error(`FAILURES (${failures.length})\n${failures.join('\n')}`);
	else console.log('No failures found');
	if (warnings.length) console.warn(`\nADVISORY ONLY (${warnings.length})\n${warnings.join('\n')}`);
	return failures.length ? 1 : 0;
}

async function auditPage(ctx, base, entry, profile) {
	const page = await ctx.newPage();
	const errors = [],
		failed = [];
	page.on('console', (m) => {
		if (m.type() === 'error') errors.push(m.text().slice(0, 120));
	});
	page.on('pageerror', (e) => errors.push(e.message.slice(0, 120)));
	page.on('requestfailed', (r) => failed.push(r.url().split('/').pop()));
	page.on('response', (r) => {
		if (r.status() >= 400) failed.push(`${r.status()} ${r.url().split('/').pop()}`);
	});

	try {
		const resp = await page.goto(new URL(entry.path, base).href, { waitUntil: 'networkidle', timeout: 30000 });

		const data = await page.evaluate(() => {
			const q = (s) => document.querySelector(s);
			const overflow =
				document.documentElement.scrollWidth > window.innerWidth + 1
					? document.documentElement.scrollWidth - window.innerWidth
					: 0;
			const h1s = [...document.querySelectorAll('h1')].map((h) => h.textContent.trim());
			const imgs = [...document.querySelectorAll('img')];
			return {
				viewportWidth: window.innerWidth,
				title: document.title,
				desc: q('meta[name="description"]')?.content ?? '',
				ogImage: q('meta[property="og:image"]')?.content ?? '',
				canonical: q('link[rel="canonical"]')?.href ?? '',
				h1s,
				overflow,
				imgNoAlt: imgs.filter((i) => !i.hasAttribute('alt')).length,
				imgBroken: imgs.filter((i) => i.complete && i.naturalWidth === 0).map((i) => i.getAttribute('src')),
				emptyLinks: [...document.querySelectorAll('a[href="#"], a:not([href])')].length
			};
		});
		verifyInputMode(await page.evaluate(readInputMode), profile);
		verifyViewportWidth(data.viewportWidth, profile.viewport.width);

		await page.setViewportSize({ width: 375, height: 812 });
		const narrow = await page.evaluate(async () => {
			await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
			const overflow = document.documentElement.scrollWidth - window.innerWidth;
			return { overflow: overflow > 1 ? overflow : 0, width: window.innerWidth };
		});
		verifyViewportWidth(narrow.width, 375);
		verifyInputMode(await page.evaluate(readInputMode), profile);

		return {
			path: entry.path,
			expectedCanonical: entry.canonical,
			status: resp?.status() ?? 0,
			...data,
			mobileOverflow: narrow.overflow,
			errors: [...new Set(errors)],
			failed: [...new Set(failed)]
		};
	} catch (e) {
		return { path: entry.path, fatal: String(e) };
	} finally {
		await page.close();
	}
}

async function main() {
	const base = new URL(process.env.AUDIT_BASE ?? 'http://localhost');
	if (!['http:', 'https:'].includes(base.protocol)) throw new Error('AUDIT_BASE must be an HTTP(S) URL');
	const settings = auditSettings(process.env);
	const playwright = await import('playwright');
	const browser = await playwright[settings.engine].launch(settings.launchOptions);
	try {
		console.log(`Engine: ${settings.engine} ${browser.version()}, theme: ${settings.colorScheme}`);
		const rows = [];
		for (const [name, profile] of settings.profiles) {
			const ctx = await browser.newContext({ ...profile, colorScheme: settings.colorScheme });
			try {
				const parser = await ctx.newPage();
				const input = await parser.evaluate(readInputMode);
				verifyInputMode(input, profile);
				console.log(`${name}: ${JSON.stringify({ ...profile, input })}`);
				const response = await ctx.request.get(new URL('/sitemap.xml', base).href);
				if (response.status() !== 200) throw new Error(`Sitemap HTTP ${response.status()}`);
				const pages = await parser.evaluate(sitemapPages, await response.text());
				await parser.close();
				for (const entry of pages) rows.push({ ...(await auditPage(ctx, base, entry, profile)), profile: name });
			} finally {
				await ctx.close();
			}
		}
		process.exitCode = reportResults(rows);
	} finally {
		await browser.close();
	}
}

if (import.meta.main) {
	try {
		await main();
	} catch (error) {
		console.error(`AUDIT FAILED: ${error.message}`);
		process.exitCode = 1;
	}
}
