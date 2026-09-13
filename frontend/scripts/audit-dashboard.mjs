import { chromium } from 'playwright';

const BASE = process.env.AUDIT_BASE ?? 'http://localhost:5173';
const EMAIL = process.env.AUDIT_EMAIL ?? 'demo@alloya.ru';
const PASSWORD = process.env.AUDIT_PASSWORD ?? 'DemoPass0+';

const PAGES = [
	'/dashboard',
	'/dashboard/calls',
	'/dashboard/live',
	'/dashboard/assistants',
	'/dashboard/teams',
	'/dashboard/campaigns',
	'/dashboard/numbers',
	'/dashboard/knowledge',
	'/dashboard/integrations',
	'/dashboard/settings?tab=profile',
	'/dashboard/settings?tab=notifications',
	'/dashboard/settings?tab=members',
	'/dashboard/settings?tab=partner',
	'/dashboard/settings?tab=billing',
	'/dashboard/settings?tab=apikeys',
	'/dashboard/settings?tab=compliance'
];

const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;
const LATIN_IN_RUSSIAN = /[а-яё][^.!?]{0,40}?[:\s]\s?(?<token>[a-z][a-z_]{3,})(?![\w.-])/;
const BRANDS = new Set([
	'telegram',
	'max',
	'sip',
	'whatsapp',
	'bitrix',
	'amocrm',
	'yclients',
	'bnovo',
	'iiko',
	'retailcrm',
	'sms',
	'alloya',
	'claude',
	'openai',
	'yandex',
	'livekit',
	'exolve',
	'minio',
	'pdf',
	'csv',
	'json',
	'api',
	'mcp',
	'push',
	'webhook',
	'oauth',
	'http',
	'https',
	'url',
	'id',
	'ip',
	'crm',
	'cloudpayments',
	'tbank',
	'tochka',
	'sbp',
	't2'
]);

async function auditPage(page, path, viewport) {
	const errors = [];
	const onConsole = (m) => m.type() === 'error' && errors.push(m.text().slice(0, 120));
	const onPageError = (e) => errors.push(String(e).slice(0, 120));
	page.on('console', onConsole);
	page.on('pageerror', onPageError);
	await page.setViewportSize(viewport);
	await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
	await page.waitForTimeout(900);

	const found = await page.evaluate(() => {
		const visible = (el) => {
			const r = el.getBoundingClientRect();
			return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
		};
		const leaves = [...document.querySelectorAll('main *, [role="main"] *')].filter(
			(el) => visible(el) && el.children.length === 0 && (el.textContent || '').trim()
		);
		// sr-only text is clipped to 1px on purpose; it is read aloud, never truncated on screen.
		const clipped = leaves
			.filter((el) => el.clientWidth > 4 && !el.closest('.sr-only'))
			.filter((el) => el.scrollWidth > el.clientWidth + 1)
			.map((el) => el.textContent.trim().slice(0, 50));
		const texts = leaves.map((el) => el.textContent.trim());
		const rows = [...document.querySelectorAll('li, tr, [data-row]')];
		const duplicateControls = rows
			.map((row) => {
				const names = [...row.querySelectorAll('button, a[href]')]
					.filter(visible)
					.map((b) => (b.getAttribute('aria-label') || b.textContent || '').trim())
					.filter(Boolean);
				const dupes = names.filter((n, i) => names.indexOf(n) !== i);
				return dupes.length ? `${dupes[0]} ×${dupes.length + 1}` : null;
			})
			.filter(Boolean);
		const deadEnds = [...document.querySelectorAll('.border-dashed')]
			.filter(visible)
			.filter((card) => (card.textContent || '').trim().length > 30)
			.filter((card) => !card.closest('button, a[href], [role="button"]'))
			.filter((card) => card.querySelectorAll('button, a[href], input[type="file"], [role="button"]').length === 0)
			.map((card) => (card.textContent || '').trim().slice(0, 60));
		const header = document.querySelector('main [data-page-header]');
		const headerTitle = header?.firstElementChild;
		const headerActions = header?.lastElementChild;
		const pageHeader = headerTitle
			? {
					titleHeight: headerTitle.getBoundingClientRect().height,
					emptyActionsVisible:
						headerActions !== headerTitle &&
						headerActions.matches(':empty') &&
						getComputedStyle(headerActions).display !== 'none'
				}
			: null;
		return {
			pageHeader,
			texts,
			clipped,
			duplicateControls,
			deadEnds,
			overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth
		};
	});

	page.off('console', onConsole);
	page.off('pageerror', onPageError);

	const identifiers = found.texts.filter((t) => UUID.test(t)).map((t) => t.slice(0, 50));
	const latin = found.texts
		.map((t) => {
			const m = LATIN_IN_RUSSIAN.exec(t);
			const token = m?.groups?.token;
			return token && !BRANDS.has(token.toLowerCase()) ? `${token} — «${t.slice(0, 45)}»` : null;
		})
		.filter(Boolean);

	return { ...found, identifiers, latin, errors };
}

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
await page.fill('input[type="email"]', EMAIL);
await page.fill('input[type="password"]', PASSWORD);
await page.click('button[type="submit"]');
for (let i = 0; i < 40 && !page.url().includes('/dashboard'); i += 1) await page.waitForTimeout(250);
if (!page.url().includes('/dashboard')) {
	console.error(`login failed as ${EMAIL} — is the dev stack seeded?`);
	process.exit(1);
}

const bad = [];
const review = [];
for (const path of PAGES) {
	const desktop = await auditPage(page, path, { width: 1440, height: 1000 });
	const mobile = await auditPage(page, path, { width: 390, height: 844 });
	const issues = [];
	for (const [label, result] of [
		['desktop', desktop],
		['mobile', mobile]
	]) {
		if (!result.pageHeader) issues.push(`${label}: missing page header`);
		else {
			if (result.pageHeader.titleHeight < 44) issues.push(`${label}: title row below 44px`);
			if (result.pageHeader.emptyActionsVisible) issues.push(`${label}: empty actions reserve layout space`);
		}
	}
	if (desktop.identifiers.length) issues.push(`identifier on screen: ${desktop.identifiers.join(' | ')}`);
	if (desktop.latin.length) issues.push(`latin in russian copy: ${desktop.latin.join(' | ')}`);
	if (desktop.duplicateControls.length)
		issues.push(`duplicate control in a row: ${desktop.duplicateControls.join(' | ')}`);
	if (desktop.deadEnds.length) issues.push(`empty state with no action: ${desktop.deadEnds.join(' | ')}`);
	if (mobile.overflow > 0) issues.push(`MOBILE overflow ${mobile.overflow}px`);
	if (desktop.errors.length || mobile.errors.length)
		issues.push(`console: ${[...new Set([...desktop.errors, ...mobile.errors])].join(' | ')}`);
	if (issues.length) bad.push(`${path}\n    ${issues.join('\n    ')}`);
	if (mobile.clipped.length) review.push(`${path}: truncated at 390px — ${mobile.clipped.slice(0, 3).join(' | ')}`);
}

console.log(`\nAUDITED ${PAGES.length} dashboard screens (desktop + mobile)\n`);
console.log(bad.length ? bad.join('\n') : 'no objective issues found');
if (review.length)
	console.log(`\nREVIEW (truncation is often deliberate — read these, do not fail on them):\n  ${review.join('\n  ')}`);
await browser.close();
process.exit(bad.length ? 1 : 0);
