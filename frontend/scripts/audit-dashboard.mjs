import { auditSettings, readInputMode, verifyInputMode, verifyViewportWidth } from './audit-browser.mjs';

const BASE = process.env.AUDIT_BASE ?? 'http://localhost';
const EMAIL = process.env.AUDIT_EMAIL ?? 'demo@alloya.ru';
const PASSWORD = process.env.AUDIT_PASSWORD ?? 'DemoPass0+';

const PAGES = [
	'/dashboard',
	'/dashboard/calls',
	'/dashboard/live',
	'/dashboard/assistants',
	'/dashboard/assistants/new',
	'/dashboard/teams',
	'/dashboard/teams/new',
	'/dashboard/campaigns',
	'/dashboard/campaigns/new',
	'/dashboard/numbers',
	'/dashboard/knowledge',
	'/dashboard/integrations',
	'/dashboard/settings',
	'/dashboard/settings?tab=notifications',
	'/dashboard/settings?tab=team',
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

async function auditSidebarMotion(page) {
	return page.evaluate(async () => {
		const sidebar = document.querySelector('aside');
		const nav = sidebar.querySelector('nav');
		const controls = [...sidebar.querySelectorAll('nav a, nav button, nav + div a, nav + div button')];
		const icons = controls.map((control) =>
			[...control.querySelectorAll('svg')].find((icon) => icon.getBoundingClientRect().width > 0)
		);
		const positions = icons.map((icon) => icon.getBoundingClientRect().left);
		const coarse = matchMedia('(pointer: coarse)').matches;
		let movement = 0;
		let overflow = 0;
		let undersized = false;
		sidebar.querySelector('[aria-keyshortcuts]').click();
		await new Promise(requestAnimationFrame);
		const animations = sidebar.getAnimations();
		const deadline = performance.now() + 2000;
		do {
			movement = Math.max(
				movement,
				...icons.map((icon, index) => Math.abs(icon.getBoundingClientRect().left - positions[index]))
			);
			overflow = Math.max(overflow, nav.scrollWidth - nav.clientWidth);
			undersized ||=
				coarse &&
				controls.some((control) => {
					const rect = control.getBoundingClientRect();
					return rect.width < 44 || rect.height < 44;
				});
			await new Promise(requestAnimationFrame);
			if (performance.now() > deadline) throw new Error('Sidebar transition did not finish');
		} while (animations.some((animation) => animation.playState === 'running'));
		return { movement, overflow, undersized };
	});
}

async function auditMonitor(context, viewport, profile, colorScheme) {
	const page = await context.browser().newPage({
		...profile,
		viewport,
		colorScheme,
		storageState: await context.storageState(),
		serviceWorkers: 'block'
	});
	try {
		const id = crypto.randomUUID();
		const caller = '+70000000001';
		let socket;
		await page.routeWebSocket('**/live/ws', (route) => {
			route.connectToServer();
			socket = route;
		});
		await page.route(`**/api/calls/${id}/whisper`, (route) => route.fulfill({ json: { available: false } }));
		return await auditPage(page, '/dashboard/live', viewport, profile, async (idle) => {
			const timestamp = new Date().toISOString();
			socket.send(
				JSON.stringify({
					type: 'call_started',
					call_id: id,
					timestamp,
					data: { direction: 'incoming', outgoing_number: caller, called_number: '+70000000002', started_at: timestamp }
				})
			);
			const main = page.locator('main');
			await main.getByRole('button', { name: caller, pressed: true }).waitFor();
			await main.locator(`a[href="/dashboard/calls/${id}"]`).waitFor();
			await idle.waitFor({ state: 'detached' });
			console.log(`Idle monitor displayed and selected the incoming call at ${viewport.width}px`);
		});
	} finally {
		await page.close();
	}
}

async function auditPage(page, path, viewport, profile, verifyIncomingCall) {
	const errors = [];
	const onConsole = (m) => m.type() === 'error' && errors.push(m.text().slice(0, 120));
	const onPageError = (e) => errors.push(String(e).slice(0, 120));
	page.on('console', onConsole);
	page.on('pageerror', onPageError);
	await page.setViewportSize(viewport);
	await page.goto(`${BASE}${path}`, { waitUntil: 'domcontentloaded' });
	await page.locator('main [data-page-header] h1').waitFor({ state: 'visible' });
	await page.waitForTimeout(900);
	verifyInputMode(await page.evaluate(readInputMode), profile);
	verifyViewportWidth(await page.evaluate(() => window.innerWidth), viewport.width);

	if (path.startsWith('/dashboard/settings')) {
		const expected = new URL(path, BASE).searchParams.get('tab') ?? 'account';
		const selected = await page.locator('[role="tab"][aria-selected="true"]').getAttribute('data-value');
		if (expected === 'notifications')
			await page.locator('main').getByText('Push-уведомления', { exact: true }).waitFor({ state: 'visible' });
		if (selected !== expected) throw new Error(`Expected settings tab ${expected}, opened ${selected}`);
	}

	const emptyTitle = verifyIncomingCall
		? 'Нет активных звонков'
		: path === '/dashboard/numbers'
			? 'Номеров пока нет'
			: null;
	const empty = emptyTitle && page.locator('main').getByRole('heading', { name: emptyTitle, exact: true });
	const [emptyHeading] = empty ? await empty.elementHandles() : [];
	const found = await page.evaluate((emptyHeading) => {
		const visible = (el) => {
			if (el.closest('[inert]')) return false;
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
			.filter((card) => card !== emptyHeading?.closest('.border-dashed'))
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
		const sidebar = document.querySelector('aside');
		const sidebarNav = sidebar?.querySelector('nav');
		const sidebarLayout =
			sidebar && sidebarNav && visible(sidebar)
				? {
						collapsed: sidebar.dataset.collapsed === 'true',
						overflow: sidebarNav.scrollWidth - sidebarNav.clientWidth,
						clippedControls: [...sidebar.querySelectorAll('a, button')]
							.filter(visible)
							.filter((control) => {
								const rect = control.getBoundingClientRect();
								const bounds = (sidebarNav.contains(control) ? sidebarNav : sidebar).getBoundingClientRect();
								return rect.left < bounds.left || rect.right > bounds.right;
							})
							.map((control) => control.getAttribute('title') || control.textContent.trim())
					}
				: null;
		const main = document.querySelector('main');
		return {
			pageHeader,
			sidebarLayout,
			texts,
			clipped,
			duplicateControls,
			deadEnds,
			overflow: Math.max(
				document.documentElement.scrollWidth - document.documentElement.clientWidth,
				main ? main.scrollWidth - main.clientWidth : 0
			)
		};
	}, emptyHeading ?? null);

	if (emptyHeading) {
		if (verifyIncomingCall) {
			await verifyIncomingCall(empty);
		} else {
			const add = page.locator('main [data-page-header]').getByRole('button', { name: 'Добавить номер', exact: true });
			if (profile.hasTouch) await add.tap();
			else await add.click();
			const wizard = page.getByRole('dialog', { name: 'У вас уже есть рабочий номер?', exact: true });
			await wizard.getByRole('button', { name: 'Да, у меня есть', exact: true }).waitFor();
			await page.keyboard.press('Escape');
			await wizard.waitFor({ state: 'hidden' });
		}
	}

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

async function auditProfile(browser, name, profile, colorScheme) {
	const context = await browser.newContext({ ...profile, colorScheme });
	try {
		const page = await context.newPage();
		const input = await page.evaluate(readInputMode);
		verifyInputMode(input, profile);
		console.log(`${name}: ${JSON.stringify({ ...profile, input })}`);
		await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
		await page.fill('input[type="email"]', EMAIL);
		await page.fill('input[type="password"]', PASSWORD);
		const submit = page.locator('button[type="submit"]');
		if (profile.hasTouch) await submit.tap();
		else await submit.click();
		for (let i = 0; i < 40 && !page.url().includes('/dashboard'); i += 1) await page.waitForTimeout(250);
		if (!page.url().includes('/dashboard')) {
			throw new Error(`Login failed for ${name} — is the dev stack seeded?`);
		}

		await page.locator('main [data-page-header] h1').waitFor({ state: 'visible' });

		const bad = [];
		const review = [];
		for (const path of PAGES) {
			const inspect = (viewport) =>
				path === '/dashboard/live'
					? auditMonitor(context, viewport, profile, colorScheme)
					: auditPage(page, path, viewport, profile);
			const initial = await inspect(profile.viewport);
			const variants = [['initial', initial]];
			if (path === '/dashboard' && profile.viewport.width >= 1024) {
				if (!(await page.locator('aside').isVisible())) throw new Error(`${name}: desktop sidebar is hidden`);
				const collapse = await auditSidebarMotion(page);
				variants.push([
					'toggled sidebar, short window',
					await auditPage(page, path, { width: profile.viewport.width, height: 466 }, profile)
				]);
				const expand = await auditSidebarMotion(page);
				for (const [direction, result] of [
					['collapse', collapse],
					['expand', expand]
				]) {
					if (result.movement > 1 || result.overflow > 0 || result.undersized)
						bad.push(`sidebar ${direction}: ${JSON.stringify(result)}`);
				}
			}
			const mobile = await inspect({ width: 390, height: 844 });
			variants.push(['narrow', mobile]);
			const issues = [];
			for (const [label, result] of variants) {
				if (result.overflow > 1) issues.push(`${label}: overflow ${result.overflow}px`);
				if (!result.pageHeader) issues.push(`${label}: missing page header`);
				else {
					if (result.pageHeader.titleHeight < 44) issues.push(`${label}: title row below 44px`);
					if (result.pageHeader.emptyActionsVisible) issues.push(`${label}: empty actions reserve layout space`);
				}
				if (result.sidebarLayout?.overflow > 0)
					issues.push(`${label}: sidebar overflow ${result.sidebarLayout.overflow}px`);
				if (result.sidebarLayout?.clippedControls.length)
					issues.push(`${label}: sidebar clips ${result.sidebarLayout.clippedControls.join(', ')}`);
				if (result.errors.length) issues.push(`${label}: console: ${[...new Set(result.errors)].join(' | ')}`);
				if (result.deadEnds.length) issues.push(`${label}: empty state with no action: ${result.deadEnds.join(' | ')}`);
			}
			if (initial.identifiers.length) issues.push(`identifier on screen: ${initial.identifiers.join(' | ')}`);
			if (initial.latin.length) issues.push(`latin in russian copy: ${initial.latin.join(' | ')}`);
			if (initial.duplicateControls.length)
				issues.push(`duplicate control in a row: ${initial.duplicateControls.join(' | ')}`);
			if (issues.length) bad.push(`${path}\n    ${issues.join('\n    ')}`);
			if (mobile.clipped.length) review.push(`${path}: truncated at 390px — ${mobile.clipped.slice(0, 3).join(' | ')}`);
		}

		console.log(`\nAUDITED ${PAGES.length} dashboard screens [${name}]\n`);
		console.log(bad.length ? bad.join('\n') : 'no objective issues found');
		if (review.length)
			console.log(
				`\nREVIEW (truncation is often deliberate — read these, do not fail on them):\n  ${review.join('\n  ')}`
			);
		verifyInputMode(await page.evaluate(readInputMode), profile);
		return bad.length ? 1 : 0;
	} finally {
		await context.close();
	}
}

async function main() {
	const settings = auditSettings(process.env);
	const playwright = await import('playwright');
	const browser = await playwright[settings.engine].launch(settings.launchOptions);
	try {
		console.log(`Engine: ${settings.engine} ${browser.version()}, theme: ${settings.colorScheme}`);
		let failed = false;
		for (const [name, profile] of settings.profiles) {
			const result = await auditProfile(browser, name, profile, settings.colorScheme);
			failed ||= result !== 0;
		}
		process.exitCode = failed ? 1 : 0;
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
