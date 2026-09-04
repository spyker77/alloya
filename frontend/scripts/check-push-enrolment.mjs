import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const BASE = process.env.BASE ?? 'http://localhost:5173';
const EMAIL = process.env.EMAIL ?? 'demo@alloya.ru';
const PASSWORD = process.env.PASSWORD ?? 'DemoPass0+';
const ENDPOINT = `https://push.example/check-${Date.now()}`;

const browser = await chromium.launch();
const context = await browser.newContext();
await context.addInitScript((endpoint) => {
	const fake = {
		endpoint,
		expirationTime: null,
		toJSON: () => ({ endpoint, keys: { p256dh: 'BFakeP256dh', auth: 'fakeauth' } }),
		unsubscribe: async () => true
	};
	Object.defineProperty(Notification, 'permission', { get: () => 'granted' });
	Notification.requestPermission = async () => 'granted';
	let current = null;
	const proto = PushManager.prototype;
	proto.getSubscription = async () => current;
	proto.subscribe = async () => (current = fake);
}, ENDPOINT);
const page = await context.newPage();
const api = [];
page.on('response', (response) => {
	if (response.url().includes('/api/notifications/push/'))
		api.push(`${response.request().method()} ${new URL(response.url()).pathname} ${response.status()}`);
});

try {
	await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
	await page
		.waitForFunction(
			() =>
				document.body.dataset.hydrated === 'true' ||
				!!document.querySelector('[data-sveltekit-hydrated], form[novalidate]'),
			null,
			{ timeout: 15000 }
		)
		.catch(() => undefined);
	await page.waitForTimeout(500);
	await page.getByLabel('Почта').fill(EMAIL);
	await page.getByRole('textbox', { name: 'Пароль', exact: true }).fill(PASSWORD);
	await page.getByRole('button', { name: 'Войти', exact: true }).click();
	await page.waitForURL(/dashboard/);
	await page.goto(`${BASE}/dashboard/settings`);
	await page
		.getByRole('tab', { name: 'Уведомления' })
		.click()
		.catch(async () => page.getByText('Уведомления', { exact: true }).first().click());
	await page.getByText('Уведомления на устройство').first().waitFor();

	const enable = page.getByRole('button', { name: 'Включить на этом устройстве' });
	await enable.waitFor();
	await enable.click();
	await page.getByText('это устройство').waitFor({ timeout: 10000 });
	assert.ok(
		api.some((line) => line.startsWith('GET /api/notifications/push/public-key 200')),
		api.join('\n')
	);
	assert.ok(
		api.some((line) => line.startsWith('PUT /api/notifications/push/subscriptions 204')),
		api.join('\n')
	);

	const disable = page.getByRole('button', { name: 'Отключить на этом устройстве' });
	await disable.waitFor();
	await disable.click();
	await page.getByRole('button', { name: 'Включить на этом устройстве' }).waitFor({ timeout: 10000 });
	assert.ok(
		api.some((line) => line.startsWith('DELETE /api/notifications/push/subscriptions 204')),
		api.join('\n')
	);
	console.log('push enrolment OK:\n' + api.join('\n'));
} finally {
	await browser.close();
}
