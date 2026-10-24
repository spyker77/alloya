import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const fixture = JSON.parse(process.env.IDENTITY_E2E_FIXTURE ?? 'null');
if (!fixture) throw new Error('IDENTITY_E2E_FIXTURE is required; run `make e2e-identity`.');

const errors = [];
const DESTINATION = '/dashboard/calls?page=1#history';
const JOINED_COPY = 'Вы присоединились к рабочему пространству. Перенаправление...';
const EXPIRED_INVITE_COPY = 'Недействительный, просроченный или израсходованный код приглашения';
let phaseName = 'browser-launch';
let lastPage;
let passed = false;
console.log(`PHASE ${phaseName}`);
const browser = await chromium.launch({ channel: 'chrome' });
const deadline = setTimeout(async () => {
	console.error(`IDENTITY_DEADLINE ${JSON.stringify({ phase: phaseName, budgetMs: 180_000 })}`);
	await browser.close();
}, 180_000);

function progress(name) {
	phaseName = name;
	console.log(`PHASE ${name}`);
}

async function inspect(promise) {
	let timer;
	try {
		return await Promise.race([
			promise,
			new Promise((_, reject) => {
				timer = setTimeout(() => reject(new Error('InspectionTimeout')), 3000);
			})
		]);
	} finally {
		clearTimeout(timer);
	}
}

async function diagnoseFailure() {
	const dom =
		lastPage && !lastPage.isClosed()
			? await inspect(
					lastPage.locator('body').evaluate((body) => ({
						readyState: document.readyState,
						forms: body.querySelectorAll('form').length,
						disabledFieldsets: body.querySelectorAll('fieldset:disabled').length,
						disabledControls: body.querySelectorAll('input:disabled, button:disabled').length
					}))
				).catch(() => null)
			: null;
	console.error(
		'IDENTITY_FAILURE',
		JSON.stringify({ phase: phaseName, path: lastPage && new URL(lastPage.url()).pathname, dom })
	);
}

function localPath(page) {
	const url = new URL(page.url());
	return `${url.pathname}${url.search}${url.hash}`;
}

async function watch(page, javaScriptEnabled) {
	page.setDefaultTimeout(15_000);
	lastPage = page;
	const cdp = await page.context().newCDPSession(page);
	const requests = new Map();
	const consoles = [];
	let phase = { name: 'initial', allowed: {} };
	let documentLoader;
	function record(id) {
		if (!requests.has(id)) requests.set(id, {});
		return requests.get(id);
	}
	cdp.on('Network.requestWillBeSent', ({ requestId, request, type, loaderId }) => {
		if (type === 'Document') documentLoader = loaderId;
		const item = record(requestId);
		const url = new URL(request.url);
		const api = url.origin === new URL(fixture.base_url).origin && ['Fetch', 'XHR'].includes(type);
		Object.assign(item, {
			url: request.url,
			path: url.pathname,
			method: request.method,
			phase: phase.name,
			type,
			loaderId
		});
		item.kind = api && (!url.search || request.method === 'GET') && phase.allowed[`${request.method} ${url.pathname}`];
		item.disabledScript =
			!javaScriptEnabled &&
			phase.name === 'ssr-auth-readiness' &&
			url.origin === new URL(fixture.base_url).origin &&
			!url.search &&
			/^\/_app\/immutable\/.+\.js$/.test(url.pathname) &&
			type === 'Script' &&
			request.method === 'GET';
		if (item.kind === 'invite') {
			item.post = inspect(cdp.send('Network.getRequestPostData', { requestId }))
				.then(({ postData, base64Encoded }) => {
					const body = JSON.parse(base64Encoded ? Buffer.from(postData, 'base64').toString() : postData);
					item.joinBodyMatches = body?.code === fixture.expired_invite && Object.keys(body).length === 1;
				})
				.catch((error) => {
					item.inspectionError = error.name;
				});
		}
	});
	cdp.on('Network.requestWillBeSentExtraInfo', ({ requestId, headers }) => {
		const item = record(requestId);
		const normalized = Object.fromEntries(Object.entries(headers).map(([key, value]) => [key.toLowerCase(), value]));
		item.credentialsAbsent =
			!normalized.authorization &&
			!normalized['x-api-key'] &&
			!/(?:^|;\s*)refresh_token=/.test(normalized.cookie ?? '');
		item.authorizedJson = Boolean(normalized.authorization) && normalized['content-type'] === 'application/json';
	});
	cdp.on('Network.responseReceived', ({ requestId, response }) => {
		record(requestId).status = response.status;
	});
	cdp.on('Network.responseReceivedExtraInfo', ({ requestId, headers }) => {
		const cookie = Object.entries(headers).find(([key]) => key.toLowerCase() === 'set-cookie')?.[1] ?? '';
		record(requestId).cookieDeleted = cookie
			.split('\n')
			.some(
				(value) =>
					/^refresh_token=(?:""|);/i.test(value) &&
					/;\s*max-age=0(?:;|$)/i.test(value) &&
					/;\s*path=\/api\/auth(?:;|$)/i.test(value)
			);
	});
	cdp.on('Network.loadingFinished', ({ requestId }) => {
		const item = record(requestId);
		if (!((item.kind === 'invite' && item.status === 400) || (item.kind === 'anonymous' && item.status === 401)))
			return;
		item.body = inspect(cdp.send('Network.getResponseBody', { requestId }))
			.then(({ body, base64Encoded }) => {
				const error = JSON.parse(base64Encoded ? Buffer.from(body, 'base64').toString() : body)?.error;
				item.bodyMatches =
					item.kind === 'invite'
						? error?.code === 'bad_request' && error.message === EXPIRED_INVITE_COPY
						: error?.code === 'unauthorized' && error.message === 'Требуется авторизация';
			})
			.catch((error) => {
				item.inspectionError = error.name;
			});
	});
	cdp.on('Network.loadingFailed', ({ requestId, errorText, blockedReason }) => {
		record(requestId).failure = blockedReason || errorText;
	});
	page.on('console', (message) => {
		if (message.type() === 'error') consoles.push({ text: message.text(), url: message.location().url });
	});
	page.on('pageerror', (error) => errors.push(`pageerror: ${phase.name} ${error.message}`));
	await cdp.send('Network.enable', { maxPostDataSize: 65_536 });
	return {
		phase(name, allowed) {
			phase = { name, allowed };
			progress(name);
		},
		async expire() {
			const candidates = [];
			for (const [requestId, item] of requests) {
				if (
					item.loaderId !== documentLoader ||
					item.type !== 'Script' ||
					!item.path.startsWith('/_app/immutable/chunks/')
				)
					continue;
				const { body, base64Encoded } = await inspect(cdp.send('Network.getResponseBody', { requestId }));
				const source = base64Encoded ? Buffer.from(body, 'base64').toString() : body;
				if (/\bretryInit\s*:/.test(source) && /\bexpire\s*:/.test(source)) candidates.push(item.url);
			}
			assert.equal(candidates.length, 1, 'Find the served auth owner, not a separate test store');
			await page.evaluate(async (url) => {
				const owners = Object.values(await import(url)).filter(
					(value) => value?.state?.status === 'authenticated' && typeof value.expire === 'function'
				);
				if (owners.length !== 1) throw new Error('Expected one authenticated served auth store');
				owners[0].expire();
				if (owners[0].state.status !== 'expired') throw new Error('Auth store did not expire');
			}, candidates[0]);
		},
		async loggedOut() {
			await assertAnonymous(page);
			const refresh = await page.request.post(`${fixture.base_url}/api/auth/refresh`, { timeout: 15_000 });
			assert.equal(refresh.status(), 401);
			assert.deepEqual((await refresh.json()).error, {
				code: 'unauthorized',
				message: 'Токен обновления не предоставлен'
			});
			assert.equal((await page.request.get(`${fixture.base_url}/api/users/me`, { timeout: 15_000 })).status(), 401);
			const logouts = [...requests.values()].filter((item) => item.kind === 'logout');
			assert.equal(logouts.length, 1);
			assert.ok(logouts[0].status === 204 && logouts[0].cookieDeleted);
			logouts[0].logoutVerified = true;
			console.log('LOGOUT_BROWSER_CONTRACT', phase.name, '204; cookie/storage cleared; anonymous refresh + route 401');
		},
		async finish() {
			await Promise.all([...requests.values()].flatMap((item) => [item.post, item.body]));
			for (const item of requests.values()) {
				item.expected =
					{
						invite: item.status === 400 && item.authorizedJson && item.joinBodyMatches && item.bodyMatches,
						anonymous: item.status === 401 && item.credentialsAbsent && item.bodyMatches,
						refresh: item.status === 401 && item.credentialsAbsent,
						logout: item.logoutVerified
					}[item.kind] === true;
				const identity = `${item.phase} ${item.method} ${item.path}`;
				if ((item.status >= 400 || item.kind === 'logout') && !item.responseChecked) {
					item.responseChecked = true;
					const evidence =
						item.kind === 'refresh'
							? 'no-credentials; body-unverified'
							: (item.inspectionError ?? 'body/cookie-checked');
					console.log('HTTP', identity, item.status, item.expected ? 'expected' : 'unexpected', evidence);
					if (!item.expected) errors.push(`http: ${identity} ${item.status}`);
				}
				if (item.failure && !item.failureChecked) {
					item.failureChecked = true;
					if (!(
						(item.logoutVerified && item.failure === 'net::ERR_ABORTED') ||
						(item.disabledScript && item.failure === 'csp')
					))
						errors.push(`request: ${identity} ${item.failure}`);
				}
			}
			for (const message of consoles.splice(0)) {
				const status = /^Failed to load resource: the server responded with a status of (\d{3}) \([^)]+\)$/.exec(
					message.text
				);
				const matched =
					status &&
					[...requests.values()].find(
						(item) => !item.consoleMatched && item.url === message.url && item.status === Number(status[1])
					);
				if (matched) matched.consoleMatched = true;
				if (!matched?.expected)
					errors.push(
						`console: ${phase.name} ${message.url ? new URL(message.url).pathname : '<no location>'} ${message.text}`
					);
			}
		}
	};
}

function workspaceId(token) {
	const payload = token.split('.')[1].replaceAll('-', '+').replaceAll('_', '/');
	return JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')).active_workspace_id ?? null;
}

async function submitLogin(page, email) {
	await page.getByLabel('Электронная почта', { exact: true }).fill(email);
	await page.getByLabel('Пароль', { exact: true }).fill(fixture.password);
	await page.getByRole('button', { name: 'Войти', exact: true }).click();
}

async function assertDestination(page, destination) {
	await page.waitForURL((url) => `${url.pathname}${url.search}${url.hash}` === destination, { timeout: 15_000 });
	assert.equal(new URL(page.url()).origin, new URL(fixture.base_url).origin);
}

async function assertAnonymous(page) {
	assert.equal(await page.evaluate(() => Boolean(localStorage.getItem('token'))), false);
	assert.equal(
		(await page.context().cookies(`${fixture.base_url}/api/auth/refresh`)).some(
			(cookie) => cookie.name === 'refresh_token'
		),
		false
	);
}

try {
	progress('ssr-context-and-page-create');
	const ssrContext = await browser.newContext({ javaScriptEnabled: false, viewport: { width: 390, height: 844 } });
	const ssrPage = await ssrContext.newPage();
	const ssrWatch = await watch(ssrPage, false);
	ssrWatch.phase('ssr-auth-readiness', {});
	await ssrPage.goto(`${fixture.base_url}/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	const ssrGuard = await ssrPage.locator('form').evaluate((form) => {
		const fieldset = form.closest('fieldset');
		const controls = [...form.querySelectorAll('input, button')];
		return {
			disabled: fieldset?.disabled,
			controlsDisabled: controls.length > 0 && controls.every((control) => control.matches(':disabled')),
			minWidth: fieldset && getComputedStyle(fieldset).minWidth,
			padding: fieldset && getComputedStyle(fieldset).padding,
			overflow: document.documentElement.scrollWidth > innerWidth
		};
	});
	assert.deepEqual(ssrGuard, {
		disabled: true,
		controlsDisabled: true,
		minWidth: '0px',
		padding: '0px',
		overflow: false
	});
	await ssrWatch.finish();
	await ssrContext.close();
	await ssrWatch.finish();
	progress('invite-context-and-page-create');
	const context = await browser.newContext();
	const page = await context.newPage();
	const pageWatch = await watch(page, true);
	pageWatch.phase('logged-out-invite', {});

	await page.goto(
		`${fixture.base_url}/join?invite=${fixture.valid_invite}&returnTo=${encodeURIComponent(DESTINATION)}`
	);
	await page.getByText('Войдите или создайте профиль, чтобы принять приглашение', { exact: true }).waitFor();
	assert.equal(
		await page.getByRole('link', { name: 'Войти', exact: true }).getAttribute('href'),
		`/login?invite=${fixture.valid_invite}&returnTo=${encodeURIComponent(DESTINATION)}`
	);
	assert.equal(
		await page.getByRole('link', { name: 'Зарегистрироваться', exact: true }).getAttribute('href'),
		`/register?invite=${fixture.valid_invite}&returnTo=${encodeURIComponent(DESTINATION)}`
	);

	pageWatch.phase('expired-invite', { 'POST /api/workspace/join': 'invite' });
	await page.goto(
		`${fixture.base_url}/login?invite=${fixture.expired_invite}&returnTo=${encodeURIComponent(DESTINATION)}`
	);
	await submitLogin(page, fixture.email);
	await page.getByText(EXPIRED_INVITE_COPY, { exact: true }).waitFor({ timeout: 15_000 });
	assert.match(page.url(), /\/join\?invite=/);
	assert.equal(new URL(page.url()).searchParams.get('returnTo'), DESTINATION);
	assert.equal(
		await page.getByRole('link', { name: 'Назад на главную', exact: true }).getAttribute('href'),
		DESTINATION
	);
	const beforeJoiningToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.ok(beforeJoiningToken);
	const originalWorkspaceId = workspaceId(beforeJoiningToken);
	assert.ok(originalWorkspaceId);

	pageWatch.phase('valid-invite', {});
	await page.goto(
		`${fixture.base_url}/join?invite=${fixture.valid_invite}&returnTo=${encodeURIComponent(DESTINATION)}`
	);
	await page.getByText(JOINED_COPY, { exact: true }).waitFor({ timeout: 15_000 });
	await assertDestination(page, DESTINATION);
	const firstToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.ok(firstToken);
	const invitedWorkspaceId = workspaceId(firstToken);
	assert.ok(invitedWorkspaceId);
	assert.notEqual(invitedWorkspaceId, originalWorkspaceId);

	pageWatch.phase('already-member-replay', {});
	await page.goto(`${fixture.base_url}/join?invite=${fixture.valid_invite}`);
	await page.getByText(JOINED_COPY, { exact: true }).waitFor({ timeout: 15_000 });
	await page.waitForURL('**/dashboard', { timeout: 15_000 });
	const replayToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.equal(workspaceId(replayToken), invitedWorkspaceId);
	const profileResponse = await page.request.get(`${fixture.base_url}/api/users/me`, {
		headers: { Authorization: `Bearer ${replayToken}` }
	});
	assert.ok(profileResponse.ok());
	const profile = await profileResponse.json();
	const invitedWorkspace = profile.memberships.find(
		(membership) => membership.workspace.id === invitedWorkspaceId
	).workspace;
	const callsResponse = await page.request.get(`${fixture.base_url}/api/calls?page=1&page_size=1`, {
		headers: { Authorization: `Bearer ${replayToken}` }
	});
	assert.ok(callsResponse.ok());
	const call = (await callsResponse.json()).items[0];
	assert.ok(call?.id, 'The invited workspace needs a seeded call for the deep-link control');
	const callDestination = `/dashboard/calls/${call.id}?t=12#transcript`;

	await pageWatch.finish();
	await context.close();
	await pageWatch.finish();

	progress('mobile-context-and-page-create');
	const mobileContext = await browser.newContext({
		viewport: { width: 390, height: 844 },
		isMobile: true,
		hasTouch: true
	});
	const mobilePage = await mobileContext.newPage();
	const mobileWatch = await watch(mobilePage, true);
	mobileWatch.phase('anonymous-call-entry', {
		[`GET /api/calls/${call.id}`]: 'anonymous',
		'POST /api/auth/refresh': 'refresh'
	});
	await mobilePage.goto(`${fixture.base_url}${callDestination}`);
	await mobilePage.getByLabel('Электронная почта', { exact: true }).waitFor();
	assert.equal(new URL(mobilePage.url()).searchParams.get('returnTo'), callDestination);
	await assertAnonymous(mobilePage);
	mobileWatch.phase('mobile-login-choice', {});
	await submitLogin(mobilePage, fixture.email);
	await mobilePage.getByRole('heading', { name: 'Выберите рабочее пространство', exact: true }).waitFor();
	assert.equal(new URL(mobilePage.url()).pathname, '/login');
	assert.equal(await mobilePage.evaluate(() => document.documentElement.scrollWidth > innerWidth), false);
	await mobilePage.getByRole('button', { name: invitedWorkspace.name, exact: true }).click();
	await assertDestination(mobilePage, callDestination);
	assert.equal(workspaceId(await mobilePage.evaluate(() => localStorage.getItem('token'))), invitedWorkspaceId);
	mobileWatch.phase('shallow-settings-tab', {});
	const settingsEntry = '/dashboard/settings?source=identity-e2e#members';
	const settingsDestination = '/dashboard/settings?source=identity-e2e&tab=team#members';
	await mobilePage.goto(`${fixture.base_url}${settingsEntry}`);
	await mobilePage.getByRole('tab', { name: 'Профиль', exact: true, selected: true }).waitFor();
	let workspaceReloads = 0;
	const countWorkspaceLoads = (request) => {
		if (new URL(request.url()).pathname === '/api/workspace') workspaceReloads++;
	};
	mobilePage.on('request', countWorkspaceLoads);
	const historyLength = await mobilePage.evaluate(() => history.length);
	await mobilePage.getByRole('tab', { name: 'Участники', exact: true }).click();
	await assertDestination(mobilePage, settingsDestination);
	await mobilePage.getByRole('tab', { name: 'Участники', exact: true, selected: true }).waitFor();
	await mobilePage.getByText(fixture.email, { exact: true }).filter({ visible: true }).waitFor();
	assert.equal(await mobilePage.evaluate(() => history.length), historyLength);
	assert.equal(workspaceReloads, 0, 'Tab switching must not rerun the settings route loader');
	mobilePage.off('request', countWorkspaceLoads);
	mobileWatch.phase('shallow-settings-expiry', {});
	await mobileContext.clearCookies({ name: 'refresh_token' });
	await mobileWatch.expire();
	await mobilePage.getByLabel('Электронная почта', { exact: true }).waitFor();
	const expiredUrl = new URL(mobilePage.url());
	assert.equal(expiredUrl.pathname, '/login');
	assert.equal(expiredUrl.searchParams.get('expired'), '1');
	assert.equal(expiredUrl.searchParams.get('returnTo'), settingsDestination);
	await mobilePage.getByText('Сессия истекла. Войдите снова.', { exact: true }).waitFor();
	await assertAnonymous(mobilePage);
	mobileWatch.phase('shallow-settings-return', {});
	await submitLogin(mobilePage, fixture.email);
	await mobilePage.getByRole('heading', { name: 'Выберите рабочее пространство', exact: true }).waitFor();
	await mobilePage.getByRole('button', { name: invitedWorkspace.name, exact: true }).click();
	await assertDestination(mobilePage, settingsDestination);
	await mobilePage.getByRole('tab', { name: 'Участники', exact: true, selected: true }).waitFor();
	await mobilePage.getByText(fixture.email, { exact: true }).filter({ visible: true }).waitFor();
	assert.equal(workspaceId(await mobilePage.evaluate(() => localStorage.getItem('token'))), invitedWorkspaceId);
	mobileWatch.phase('explicit-logout', { 'POST /api/auth/logout': 'logout' });
	await mobilePage.goto(`${fixture.base_url}/dashboard/settings`);
	await mobilePage.getByRole('button', { name: 'Выйти', exact: true }).click();
	await mobilePage.waitForURL('**/login');
	assert.equal(localPath(mobilePage), '/login');
	await mobileWatch.loggedOut();
	mobileWatch.phase('anonymous-list-entry', {
		'GET /api/calls': 'anonymous',
		'GET /api/assistants': 'anonymous',
		'GET /api/analytics/summary': 'anonymous',
		'POST /api/auth/refresh': 'refresh'
	});
	await mobilePage.goto(`${fixture.base_url}${DESTINATION}`);
	await mobilePage.getByLabel('Электронная почта', { exact: true }).waitFor();
	assert.equal(new URL(mobilePage.url()).searchParams.get('returnTo'), DESTINATION);
	for (const [index, hostile] of [
		'https://example.invalid/dashboard',
		'//example.invalid/dashboard',
		'/dashboard/../login',
		'/dashboard/%252e%252e/login',
		'/dashboard/%5cevil',
		'/dashboard?x=%0a'
	].entries()) {
		mobileWatch.phase(`hostile-return-${index + 1}`, {});
		await mobilePage.goto(`${fixture.base_url}/login?returnTo=${encodeURIComponent(hostile)}`);
		await submitLogin(mobilePage, fixture.email);
		await mobilePage.getByRole('heading', { name: 'Выберите рабочее пространство', exact: true }).waitFor();
		await mobilePage.getByRole('button', { name: invitedWorkspace.name, exact: true }).click();
		await assertDestination(mobilePage, '/dashboard');
	}
	progress('mobile-response-drain');
	await mobileWatch.finish();
	await mobileContext.close();
	await mobileWatch.finish();

	progress('zero-membership-context-and-page-create');
	const zeroContext = await browser.newContext({
		viewport: { width: 390, height: 844 },
		isMobile: true,
		hasTouch: true
	});
	const zeroPage = await zeroContext.newPage();
	const zeroWatch = await watch(zeroPage, true);
	zeroWatch.phase('zero-membership-onboarding', { 'POST /api/auth/logout': 'logout' });
	await zeroPage.goto(`${fixture.base_url}/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	await submitLogin(zeroPage, fixture.zero_membership_email);
	await zeroPage.waitForURL((url) => url.pathname === '/onboarding', { timeout: 15_000 });
	assert.equal(new URL(zeroPage.url()).searchParams.get('returnTo'), DESTINATION);
	await zeroPage.getByRole('heading', { name: 'Создать рабочее пространство', exact: true }).waitFor();
	await zeroPage.getByLabel('Код приглашения', { exact: true }).waitFor();
	await zeroPage.getByRole('button', { name: 'Выйти', exact: true }).click();
	await zeroPage.waitForURL('**/login');
	assert.equal(localPath(zeroPage), '/login');
	await zeroWatch.loggedOut();
	await zeroWatch.finish();
	await zeroContext.close();
	await zeroWatch.finish();

	assert.deepEqual(errors, []);
	console.log(
		'PASS  invitations, mobile call deep link + workspace choice, shallow settings expiry + return, logout, hostile return controls, zero-membership onboarding'
	);
	passed = true;
} finally {
	clearTimeout(deadline);
	try {
		if (!passed) await diagnoseFailure();
	} finally {
		await browser.close();
	}
}
