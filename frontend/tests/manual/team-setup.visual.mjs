import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromium } from 'playwright';

const BASE = process.env.AUDIT_BASE ?? 'http://localhost:5173';
const OUT = resolve(process.env.AUDIT_OUT ?? '../output/team-setup-qa');
const DATE = '2026-09-09T00:00:00Z';
const LONG = 'Высококвалифицированныйспециалистпокорпоративномуобслуживанию';
const DOCUMENT = {
	id: 'document',
	filename: 'prices.md',
	original_filename: 'Прайс.md',
	content_type: 'text/markdown',
	file_size: 100,
	status: 'ready',
	error_message: null,
	created_at: DATE,
	updated_at: DATE
};
const ASSISTANTS = ['Анна', 'Борис', 'Вера'].map((name, index) => ({
	id: `assistant-${index}`,
	name,
	description: ['Приём обращений', 'Продажи и консультации', 'Поддержка клиентов'][index],
	system_prompt: 'Уточните имя и цель обращения.',
	voice: 'alexander',
	amplua: 'neutral',
	first_message: null,
	first_message_mode: 'assistant-speaks-first',
	enabled_builtin_tools: [],
	recording_enabled: false,
	recording_consent_message: null,
	role_type: 'custom',
	transcript_email_recipients: [],
	forward_phone_number: null,
	avatar_url: null,
	team_id: 'team',
	knowledge_documents: index === 1 ? [DOCUMENT] : [],
	self_improve_enabled: false,
	enhanced_system_prompt: null,
	enabled_integration_connection_ids: [],
	enabled_mcp_connection_ids: [],
	created_at: DATE,
	updated_at: DATE
}));
const TEAM = {
	id: 'team',
	name: 'Продажи и поддержка',
	description: 'Команда специалистов',
	entry_assistant_id: ASSISTANTS[0].id,
	members: ASSISTANTS,
	created_at: DATE,
	updated_at: DATE
};
const TEMPLATES = ['Клиника', 'Интернет-магазин', 'Салон красоты'].map((name, index) => ({
	id: `template-${index}`,
	name,
	description: 'Приём обращений, консультации и поддержка клиентов.',
	icon: 'stethoscope',
	members: ASSISTANTS.map((a) => ({ name: a.name, description: a.description, voice: a.voice, role: a.role_type }))
}));
const USER = {
	id: 'qa-user',
	email: 'demo@alloya.ru',
	name: 'Демо',
	is_active: true,
	email_verified_at: DATE,
	last_login_at: DATE,
	memberships: [
		{ workspace: { id: 'qa-workspace', name: 'Демонстрация', slug: 'demo' }, role: 'owner', joined_at: DATE }
	],
	created_at: DATE,
	updated_at: DATE
};
const TOKEN = `qa.${Buffer.from(JSON.stringify({ active_workspace_id: 'qa-workspace', exp: Math.floor(Date.now() / 1000) + 3600 })).toString('base64url')}.qa`;
const report = {
	base: BASE,
	apiMode: 'all mocked; no database or provider traffic',
	cells: [],
	unexpectedRequests: [],
	pageErrors: [],
	sockets: []
};
mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({
	channel: 'chrome',
	args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream']
});

function fixture(assistants, team) {
	return { assistants, team, pending: null, release: null, error: false, calls: [] };
}

async function open(context, state, path) {
	const page = await context.newPage();
	page.on('pageerror', (error) => report.pageErrors.push(error.message));
	page.on('dialog', (dialog) => dialog.accept());
	await page.route('**/*', async (route) => {
		const request = route.request();
		const url = new URL(request.url());
		if (url.origin !== new URL(BASE).origin) return route.abort();
		if (!url.pathname.startsWith('/api/')) {
			assert.equal(request.method(), 'GET');
			return route.continue();
		}
		state.calls.push({ method: request.method(), path: url.pathname });
		if (request.method() !== 'GET') {
			if (state.pending && url.pathname === state.pending) {
				await new Promise((resolve) => {
					state.release = resolve;
				});
				return route.fulfill({ status: 503, json: { detail: 'Не удалось сохранить команду. Попробуйте ещё раз' } });
			}
			report.unexpectedRequests.push(`${request.method()} ${url.pathname}`);
			return route.fulfill({ status: 403, json: { detail: 'Запись заблокирована визуальной проверкой' } });
		}
		const data = new Map([
			['/api/users/me', USER],
			['/api/roles', []],
			['/api/assistants/assistant-0', ASSISTANTS[0]],
			['/api/billing/trial', null],
			['/api/calls/live', []],
			[
				'/api/assistants',
				{ items: state.assistants, total: state.assistants.length, page: 1, page_size: 100, pages: 1 }
			],
			['/api/teams/team', state.team],
			['/api/teams', { items: [state.team], total: 1, page: 1, page_size: 20, pages: 1 }],
			['/api/teams/templates', { templates: TEMPLATES }]
		]);
		if (url.pathname === '/api/teams/team' && state.error)
			return route.fulfill({ status: 404, json: { detail: 'Команда не найдена' } });
		if (!data.has(url.pathname)) {
			report.unexpectedRequests.push(`GET ${url.pathname}`);
			return route.fulfill({ status: 404, json: { detail: 'Нет данных для визуальной проверки' } });
		}
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify(data.get(url.pathname)) });
	});
	await page.goto(`${BASE}${path}`, { waitUntil: 'networkidle' });
	await page.locator('#team-name').waitFor();
	await page.evaluate(() => document.fonts.ready);
	return page;
}

async function measure(page) {
	return page.evaluate(() => ({
		viewport: document.documentElement.clientWidth,
		page: document.documentElement.scrollWidth,
		escaped: [...document.querySelectorAll('form button[aria-pressed], form a')]
			.filter((e) => {
				const rect = e.getBoundingClientRect();
				const parent = e.parentElement.getBoundingClientRect();
				return (
					rect.left < parent.left - 1 ||
					rect.right > parent.right + 1 ||
					rect.right > document.documentElement.clientWidth
				);
			})
			.map((e) => e.textContent),
		profileLinks: [...document.querySelectorAll('form a[aria-label^="Профиль:"]')].map((a) => ({
			label: a.getAttribute('aria-label'),
			width: a.getBoundingClientRect().width,
			height: a.getBoundingClientRect().height
		})),
		truncated: [...document.querySelectorAll('main .truncate')]
			.filter((e) => e.scrollWidth > e.clientWidth)
			.map((e) => e.textContent)
	}));
}

async function capture(page, key, width, theme, expected) {
	const warnings = page.locator('button[aria-pressed="true"]').filter({ hasText: 'Без файлов знаний' });
	assert.deepEqual(await warnings.locator('p.truncate.font-medium').allTextContents(), expected.warning ?? [], key);
	const test = page.getByRole('button', { name: 'Тестировать', exact: true });
	if (expected.test !== undefined) {
		assert.equal(await test.count(), expected.test === null ? 0 : 1, key);
		if (expected.test !== null) assert.equal(await test.isDisabled(), !expected.test, key);
	}
	if (expected.draft !== undefined)
		assert.equal(await page.locator('#team-test-draft').count(), expected.draft ? 1 : 0, key);
	if (expected.entry) assert.ok((await page.locator('#team-entry').textContent()).includes(expected.entry), key);
	await page.evaluate(() => window.scrollTo(0, 0));
	assert.equal(await page.evaluate(() => matchMedia('(pointer: coarse)').matches), true);
	const geometry = await measure(page);
	const filename = `${key}-${theme}-${width}.png`;
	await page.screenshot({ path: resolve(OUT, filename), animations: 'disabled' });
	if (await page.locator('#team-entry').count()) {
		await page.locator('#team-entry').scrollIntoViewIfNeeded();
		await page.screenshot({ path: resolve(OUT, filename.replace('.png', '-entry.png')), animations: 'disabled' });
	}
	assert.equal(await page.evaluate(() => matchMedia('(pointer: coarse)').matches), true);
	report.cells.push({ key, width, theme, filename, expected, geometry });
	assert.ok(geometry.page <= geometry.viewport, `${filename}: horizontal overflow ${JSON.stringify(geometry)}`);
	assert.deepEqual(geometry.escaped, [], `${filename}: content escapes its container`);
	assert.ok(
		geometry.profileLinks.every((link) => link.width >= 44 && link.height >= 44),
		`${filename}: undersized profile links`
	);
}

async function waitPending(state) {
	for (let i = 0; i < 100 && !state.release; i++) await new Promise((resolve) => setTimeout(resolve, 10));
	assert.ok(state.release, 'mock write seam must be reached');
}

try {
	for (const width of [390, 768, 1440])
		for (const theme of ['light', 'dark']) {
			const context = await browser.newContext({
				viewport: { width, height: 900 },
				colorScheme: theme,
				hasTouch: true,
				serviceWorkers: 'block',
				reducedMotion: 'reduce'
			});
			await context.addInitScript(
				({ token, theme }) => {
					localStorage.setItem('token', token);
					localStorage.setItem('theme', theme);
				},
				{ token: TOKEN, theme }
			);
			let playgroundSocket;
			await context.routeWebSocket('**', (socket) => {
				report.sockets.push(socket.url());
				if (new URL(socket.url()).pathname === '/api/live/ws')
					socket.send(JSON.stringify({ type: 'active_calls', calls: [], timestamp: DATE }));
				if (new URL(socket.url()).pathname === '/api/playground/web-call') playgroundSocket = socket;
				socket.onMessage((raw) => {
					const message = JSON.parse(String(raw));
					if (message.type === 'ping') socket.send(JSON.stringify({ type: 'pong', timestamp: DATE }));
				});
			});
			let state = fixture([], { ...TEAM, members: [], entry_assistant_id: null });
			let page = await open(context, state, '/dashboard/teams/new');
			assert.ok(await page.getByText('Сначала создайте ассистентов, чтобы добавить их в команду.').count());
			await capture(page, 'new-empty', width, theme, { test: null });
			await page.close();

			state = fixture(ASSISTANTS, TEAM);
			page = await open(context, state, '/dashboard/teams/new');
			assert.equal(await page.locator('button[aria-pressed]').count(), 3);
			await capture(page, 'new-unselected', width, theme, { test: null });
			await page.locator('#team-name').fill('Приём обращений');
			await page.locator('button[aria-pressed]').filter({ hasText: 'Анна' }).click();
			await capture(page, 'new-selected-nokb', width, theme, { warning: ['Анна'], test: null });
			await page
				.locator('button[aria-pressed]')
				.first()
				.evaluate((e) => {
					e.style.setProperty('transition', 'none', 'important');
					e.style.minWidth = '2000px';
				});
			assert.ok((await measure(page)).escaped.length > 0, 'containment positive control must detect an escaped card');
			await page
				.locator('button[aria-pressed]')
				.first()
				.evaluate((e) => {
					e.style.removeProperty('min-width');
					e.getBoundingClientRect();
					e.style.removeProperty('transition');
				});
			assert.deepEqual((await measure(page)).escaped, [], 'containment positive control must restore cleanly');
			const warningLink = page.getByRole('link', { name: 'Профиль: Анна', exact: true });
			await page.locator('#team-name').focus();
			for (let i = 0; i < 12 && !(await warningLink.evaluate((e) => e === document.activeElement)); i++)
				await page.keyboard.press('Tab');
			assert.equal(
				await warningLink.evaluate(
					(e) => e === document.activeElement && e.matches(':focus-visible') && getComputedStyle(e).boxShadow !== 'none'
				),
				true,
				'knowledge link keyboard focus'
			);
			await warningLink.click();
			await page.getByRole('dialog').waitFor();
			await page.getByRole('dialog').getByRole('button').first().click();
			assert.ok(
				page.url().endsWith('/dashboard/teams/new'),
				'existing unsaved-navigation guard protects selected-member links'
			);
			state.pending = '/api/teams';
			await page.getByRole('button', { name: 'Создать', exact: true }).click();
			await waitPending(state);
			await capture(page, 'new-create-loading', width, theme, { warning: ['Анна'], test: null });
			state.release();
			await page.getByText('Не удалось сохранить команду. Попробуйте ещё раз', { exact: true }).waitFor();
			await capture(page, 'new-create-error', width, theme, { warning: ['Анна'], test: null });
			await page.close();

			state = fixture(ASSISTANTS, TEAM);
			state.pending = '/api/teams/templates/template-0/apply';
			page = await open(context, state, '/dashboard/teams/new');
			await page.getByRole('button').filter({ hasText: 'Клиника' }).click();
			await waitPending(state);
			await capture(page, 'new-template-loading', width, theme, { test: null });
			state.release();
			await page.getByText('Не удалось сохранить команду. Попробуйте ещё раз', { exact: true }).waitFor();
			await capture(page, 'new-template-error', width, theme, { test: null });
			await page.close();

			state = fixture(ASSISTANTS, { ...TEAM, members: [], entry_assistant_id: null });
			page = await open(context, state, '/dashboard/teams/team');
			await capture(page, 'edit-empty', width, theme, { test: null, draft: false });
			await page.locator('button[aria-pressed]').filter({ hasText: 'Анна' }).click();
			await capture(page, 'edit-empty-draft', width, theme, { warning: ['Анна'], test: false, draft: true });
			await page.close();

			state = fixture(ASSISTANTS, TEAM);
			page = await open(context, state, '/dashboard/teams/team');
			await capture(page, 'edit-saved-nokb', width, theme, {
				warning: ['Анна', 'Вера'],
				test: true,
				draft: false,
				entry: 'Анна'
			});
			await page.getByRole('button', { name: 'Тестировать', exact: true }).click();
			await capture(page, 'edit-test-phone', width, theme, { warning: ['Анна', 'Вера'], entry: 'Анна' });
			await page.getByRole('radio', { name: 'Браузер', exact: true }).click();
			await page.getByText('Соединяем…', { exact: true }).waitFor();
			await capture(page, 'edit-test-connecting', width, theme, { warning: ['Анна', 'Вера'], entry: 'Анна' });
			assert.ok(playgroundSocket, 'browser test must reach the playground socket');
			const correction = {
				type: 'transcript',
				speaker: 'assistant',
				text: 'Расскажу о наших услугах…',
				sequence: 4,
				replaces_open_turn: true
			};
			for (const frame of [
				{ type: 'session.started' },
				{ type: 'transcript', speaker: 'assistant', text: 'Расскажу о наших услугах', sequence: 4 },
				{ type: 'transcript', speaker: 'user', text: 'Сначала уточните цену', sequence: 5 },
				{ type: 'handoff', assistant: 'Борис' },
				{ type: 'transcript', speaker: 'assistant', text: 'Лицензия стоит 3200 рублей', sequence: 7 },
				correction,
				correction
			])
				playgroundSocket.send(JSON.stringify(frame));
			await page.getByText(correction.text, { exact: true }).waitFor();
			assert.equal(await page.getByText(correction.text, { exact: true }).count(), 1);
			assert.equal(await page.getByText('Лицензия стоит 3200 рублей', { exact: true }).count(), 1);
			const transcriptText = await page.locator('body').innerText();
			assert.ok(transcriptText.indexOf(correction.text) < transcriptText.indexOf('Сначала уточните цену'));
			assert.ok(transcriptText.indexOf('Сначала уточните цену') < transcriptText.indexOf('Лицензия стоит 3200 рублей'));
			await capture(page, 'edit-test-interrupted-history', width, theme, { warning: ['Анна', 'Вера'], entry: 'Анна' });
			await page.getByRole('button', { name: 'Кто начнёт разговор', exact: true }).click();
			const entryOption = await page.getByRole('option', { name: 'Борис', exact: true }).evaluate((element) => ({
				height: element.getBoundingClientRect().height,
				minHeight: getComputedStyle(element).minHeight,
				coarse: matchMedia('(pointer: coarse)').matches
			}));
			assert.ok(entryOption.height >= 44, JSON.stringify(entryOption));
			await page.getByRole('option', { name: 'Борис', exact: true }).click();
			await capture(page, 'edit-entry-draft', width, theme, {
				warning: ['Анна', 'Вера'],
				test: false,
				draft: true,
				entry: 'Борис'
			});
			assert.equal(await page.getByText('Протестируйте команду', { exact: true }).count(), 0);
			state.pending = '/api/teams/team';
			await page.getByRole('button', { name: 'Сохранить', exact: true }).click();
			await waitPending(state);
			await capture(page, 'edit-save-loading', width, theme, {
				warning: ['Анна', 'Вера'],
				test: false,
				draft: true,
				entry: 'Борис'
			});
			state.release();
			await page.getByText('Не удалось сохранить команду. Попробуйте ещё раз', { exact: true }).waitFor();
			await capture(page, 'edit-save-error', width, theme, {
				warning: ['Анна', 'Вера'],
				test: false,
				draft: true,
				entry: 'Борис'
			});
			await page.getByRole('button', { name: 'Кто начнёт разговор', exact: true }).click();
			await page.getByRole('option', { name: 'Анна', exact: true }).click();
			await page.locator('button[aria-pressed]').filter({ hasText: 'Вера' }).click();
			await capture(page, 'edit-membership-draft', width, theme, {
				warning: ['Анна'],
				test: false,
				draft: true,
				entry: 'Анна'
			});
			await page.close();

			const documented = ASSISTANTS.map((a) => ({ ...a, knowledge_documents: [DOCUMENT] }));
			state = fixture(documented, { ...TEAM, members: documented });
			page = await open(context, state, '/dashboard/teams/team');
			await capture(page, 'edit-files-selected', width, theme, { test: true, draft: false, entry: 'Анна' });
			await page.close();

			const stress = Array.from({ length: 7 }, (_, index) => ({
				...ASSISTANTS[0],
				id: `stress-${index}`,
				name: index === 0 ? LONG : `${LONG} ${index + 1}`,
				description: LONG
			}));
			state = fixture(stress, {
				...TEAM,
				name: `${LONG} — ${LONG}`,
				members: stress,
				entry_assistant_id: stress[0].id
			});
			page = await open(context, state, '/dashboard/teams/team');
			await capture(page, 'edit-stress', width, theme, {
				warning: stress.map((a) => a.name),
				test: true,
				draft: false,
				entry: LONG
			});
			await page.getByRole('button', { name: 'Кто начнёт разговор', exact: true }).click();
			const options = await page.getByRole('option').evaluateAll((elements) =>
				elements.map((element) => ({
					width: element.clientWidth,
					scrollWidth: element.scrollWidth,
					height: element.getBoundingClientRect().height
				}))
			);
			assert.equal(options.length, stress.length);
			assert.ok(options.every((option) => option.height >= 44 && option.scrollWidth <= option.width + 1));
			await page.screenshot({
				path: resolve(OUT, `entry-options-stress-${theme}-${width}.png`),
				animations: 'disabled'
			});
			await page.close();
			await context.close();
			console.log(`${width} ${theme}: ${report.cells.length} captures complete`);
		}
	assert.deepEqual(report.unexpectedRequests, []);
	assert.deepEqual(report.pageErrors, []);
} finally {
	writeFileSync(resolve(OUT, 'report.json'), JSON.stringify(report, null, 2));
	await browser.close();
}
