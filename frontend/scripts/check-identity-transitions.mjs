#!/usr/bin/env node
// Manual, local-only browser E2E. Fixture setup/cleanup is owned by `make e2e-identity`.
import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const fixture = JSON.parse(process.env.IDENTITY_E2E_FIXTURE ?? 'null');
if (!fixture) throw new Error('IDENTITY_E2E_FIXTURE is required; run `make e2e-identity`.');

const browser = await chromium.launch();
const errors = [];

function watch(page) {
	page.on('console', (message) => {
		if (message.type() === 'error') errors.push(`console: ${message.text()}`);
	});
	page.on('requestfailed', (request) => errors.push(`request: ${request.method()} ${request.url()}`));
}

function workspaceId(token) {
	const payload = token.split('.')[1].replaceAll('-', '+').replaceAll('_', '/');
	return JSON.parse(Buffer.from(payload, 'base64url').toString('utf8')).active_workspace_id ?? null;
}

async function login(page, email, invite) {
	await page.goto(`${fixture.base_url}/login${invite ? `?invite=${invite}` : ''}`);
	await page.getByLabel('Почта').fill(email);
	await page.getByLabel('Пароль').fill(fixture.password);
	await page.getByRole('button', { name: 'Войти', exact: true }).click();
}

try {
	const context = await browser.newContext();
	const page = await context.newPage();
	watch(page);

	// Logged-out link: both paths preserve the invitation instead of losing it at auth.
	await page.goto(`${fixture.base_url}/join?invite=${fixture.valid_invite}`);
	await page.getByText('Войдите или создайте профиль, чтобы принять приглашение').waitFor();
	assert.equal(
		await page.getByRole('link', { name: 'Войти', exact: true }).getAttribute('href'),
		`/login?invite=${fixture.valid_invite}`
	);
	assert.equal(
		await page.getByRole('link', { name: 'Зарегистрироваться', exact: true }).getAttribute('href'),
		`/register?invite=${fixture.valid_invite}`
	);

	// Expired invite: visible error, no redirect and no silent workspace switch.
	// Exercise this before joining the target workspace: an existing member may
	// safely use even an exhausted link to select a workspace they already own.
	await login(page, fixture.email, fixture.expired_invite);
	await page.getByText(/код приглашения/i).waitFor({ timeout: 15_000 });
	assert.match(page.url(), /\/join\?invite=/);
	const beforeJoiningToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.ok(beforeJoiningToken);
	const originalWorkspaceId = workspaceId(beforeJoiningToken);
	assert.ok(originalWorkspaceId);

	// Existing account: login accepts the invite and lands in the invited workspace.
	await page.goto(`${fixture.base_url}/join?invite=${fixture.valid_invite}`);
	await page.getByText('Вы присоединились к рабочему пространству').waitFor({ timeout: 15_000 });
	await page.waitForURL('**/dashboard', { timeout: 15_000 });
	const firstToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.ok(firstToken);
	const invitedWorkspaceId = workspaceId(firstToken);
	assert.ok(invitedWorkspaceId);
	assert.notEqual(invitedWorkspaceId, originalWorkspaceId);

	// Already-member retry: succeeds idempotently even though the one-use invite is exhausted.
	await page.goto(`${fixture.base_url}/join?invite=${fixture.valid_invite}`);
	await page.getByText('Вы присоединились к рабочему пространству').waitFor({ timeout: 15_000 });
	await page.waitForURL('**/dashboard', { timeout: 15_000 });
	const replayToken = await page.evaluate(() => localStorage.getItem('token'));
	assert.equal(workspaceId(replayToken), invitedWorkspaceId);

	await context.close();

	// A valid identity with zero memberships reaches recovery onboarding, not a login brick.
	const zeroContext = await browser.newContext();
	const zeroPage = await zeroContext.newPage();
	watch(zeroPage);
	await login(zeroPage, fixture.zero_membership_email);
	await zeroPage.waitForURL('**/onboarding', { timeout: 15_000 });
	await zeroPage.getByRole('heading', { name: 'Создать рабочее пространство' }).waitFor();
	await zeroPage.getByLabel('Код приглашения').waitFor();
	await zeroContext.close();

	assert.deepEqual(errors, []);
	console.log('PASS  logged-out, existing-account, already-member, expired-invite, zero-membership onboarding');
} finally {
	await browser.close();
}
