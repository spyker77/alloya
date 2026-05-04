#!/usr/bin/env node
// One-time setup: `npx playwright install chromium`.
// Run via `npm run capture-marketing` with the app on PLATFORM_BASE.
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { mkdirSync, statSync, unlinkSync, readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const __dirname = dirname(fileURLToPath(import.meta.url));
const OUT_DIR = join(__dirname, '..', 'static', 'images', 'platform');
mkdirSync(OUT_DIR, { recursive: true });

const BASE = process.env.PLATFORM_BASE || 'http://localhost';
const EMAIL = process.env.DEMO_EMAIL || 'demo@alloya.ru';
const PASSWORD = process.env.DEMO_PASSWORD || 'DemoPass0+';

// 1280 = 2× the 640 px CSS render box on /platform — sharp on Retina, sane bytes.
const MAX_OUTPUT_DIM = 1280;
// Below this size = blank/error capture; fail loudly rather than ship broken assets.
const MIN_FILE_SIZE_BYTES = 5_000;

// Aspect ratios spread across 16:9 / 3:2 / 4:5 / 4:7 so column heights vary on the marketing grid.
const SHOTS = [
	{ name: 'analytics', url: '/dashboard', viewport: { width: 1600, height: 1100 }, clipHeight: 1100 },
	{ name: 'assistants', url: '/dashboard/assistants', viewport: { width: 1500, height: 1000 }, clipHeight: 1000 },
	{ name: 'knowledge', url: '/dashboard/knowledge', viewport: { width: 1280, height: 1100 }, clipHeight: 1100 },
	{
		name: 'call-detail',
		url: '/dashboard/calls',
		viewport: { width: 1100, height: 1320 },
		clipHeight: 1320,
		resolveCallDetail: true
	},
	{
		name: 'live-monitoring',
		url: '/dashboard/live',
		viewport: { width: 1500, height: 700 },
		clipHeight: 700,
		mockLiveCall: true
	},
	{ name: 'campaigns', url: '/dashboard/campaigns', viewport: { width: 1380, height: 1100 }, clipHeight: 1100 },
	{
		name: 'security',
		url: '/dashboard/settings?tab=compliance',
		viewport: { width: 1200, height: 900 },
		clipHeight: 900
	},
	{ name: 'integrations', url: '/dashboard/integrations', viewport: { width: 1600, height: 950 }, clipHeight: 950 }
];

async function login(page) {
	await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
	await page.fill('input[type=email]', EMAIL);
	await page.fill('input[type=password]', PASSWORD);
	await page.click('button[type=submit]');
	await page.waitForURL(`${BASE}/dashboard`, { timeout: 15000 });
	await page.waitForLoadState('networkidle');
}

async function configureAppPrefs(context, themeName) {
	await context.addInitScript(`
		try {
			localStorage.setItem('theme', ${JSON.stringify(themeName)});
			localStorage.setItem('sidebar-collapsed', 'true');
		} catch (_) {}
	`);
}

async function resolveFirstCallId(page) {
	await page.goto(`${BASE}/dashboard/calls`, { waitUntil: 'networkidle' });
	return await page.$eval('a[href^="/dashboard/calls/"]', (el) => el.getAttribute('href'));
}

// /dashboard/live renders only when a WS feeds it events; mock the constructor
// for the live endpoint so we get a populated screenshot without a real call.
async function installLiveCallMock(page) {
	await page.addInitScript(() => {
		const RealWebSocket = window.WebSocket;
		const startedAt = new Date(Date.now() - 2 * 60 * 1000).toISOString();
		const nowIso = new Date().toISOString();

		const fakeCallStartedEvent = {
			type: 'call_started',
			call_id: 'demo-live-001',
			timestamp: nowIso,
			data: {
				called_number: '+74951234567',
				direction: 'incoming',
				status: 'processing',
				started_at: startedAt,
				messages: [
					{ speaker: 'caller', message: 'Здравствуйте, у меня вопрос по бронированию столика на пятницу.' },
					{ speaker: 'assistant', message: 'Конечно, помогу с бронированием. На какое время и сколько гостей?' },
					{ speaker: 'caller', message: 'На восемь вечера, нас будет четверо.' },
					{ speaker: 'assistant', message: 'Принято — пятница, 20:00, столик на четверых. Оформляю бронь.' }
				]
			}
		};

		window.WebSocket = function (url, protocols) {
			if (typeof url === 'string' && url.includes('/api/live/ws')) {
				const fake = {
					url,
					readyState: 0,
					send() {},
					close() {
						this.readyState = 3;
						this.onclose?.({ code: 1000, reason: 'demo' });
					},
					addEventListener(event, handler) {
						this[`on${event}`] = handler;
					},
					removeEventListener(event) {
						this[`on${event}`] = null;
					}
				};
				setTimeout(() => {
					fake.readyState = 1;
					fake.onopen?.({});
					fake.onmessage?.({ data: JSON.stringify(fakeCallStartedEvent) });
				}, 100);
				return fake;
			}
			return new RealWebSocket(url, protocols);
		};
		window.WebSocket.CONNECTING = 0;
		window.WebSocket.OPEN = 1;
		window.WebSocket.CLOSING = 2;
		window.WebSocket.CLOSED = 3;
	});
}

async function captureOne(page, shot, themeName) {
	await page.setViewportSize(shot.viewport);
	if (shot.mockLiveCall) await installLiveCallMock(page);

	const target = shot.resolveCallDetail ? await resolveFirstCallId(page) : shot.url;
	await page.goto(`${BASE}${target}`, { waitUntil: 'networkidle' });
	await page.waitForTimeout(shot.mockLiveCall ? 1500 : 800);

	const tmpPng = join(OUT_DIR, `${shot.name}-${themeName}.png`);
	const out = join(OUT_DIR, `${shot.name}-${themeName}.webp`);
	await page.screenshot({
		path: tmpPng,
		type: 'png',
		clip: { x: 0, y: 0, width: shot.viewport.width, height: shot.clipHeight }
	});

	// `cwebp -resize W 0` preserves aspect (the `0` means "scale to width"); pick
	// which axis to constrain based on whether the capture is wider or taller.
	const captureMax = Math.max(shot.viewport.width, shot.clipHeight);
	const resizeArgs =
		captureMax > MAX_OUTPUT_DIM
			? shot.viewport.width >= shot.clipHeight
				? ['-resize', String(MAX_OUTPUT_DIM), '0']
				: ['-resize', '0', String(MAX_OUTPUT_DIM)]
			: [];
	execFileSync('cwebp', ['-q', '85', '-quiet', ...resizeArgs, tmpPng, '-o', out]);
	unlinkSync(tmpPng);

	const scale = captureMax > MAX_OUTPUT_DIM ? MAX_OUTPUT_DIM / captureMax : 1;
	const expectedW = Math.round(shot.viewport.width * scale);
	const expectedH = Math.round(shot.clipHeight * scale);

	const stat = statSync(out);
	if (stat.size < MIN_FILE_SIZE_BYTES) {
		throw new Error(`output ${out} is ${stat.size} bytes (< ${MIN_FILE_SIZE_BYTES}); likely a blank capture`);
	}
	const dims = readWebpDimensions(out);
	// 1-pixel rounding drift between our math and cwebp's is fine.
	if (Math.abs(dims.width - expectedW) > 1 || Math.abs(dims.height - expectedH) > 1) {
		throw new Error(`output ${out} is ${dims.width}×${dims.height}, expected ${expectedW}×${expectedH}`);
	}
	console.log(`✓ ${shot.name}-${themeName}.webp  ${dims.width}×${dims.height}  ${(stat.size / 1024).toFixed(1)} KB`);
}

// VP8/VP8L/VP8X each store dimensions at a different fixed offset.
// See https://developers.google.com/speed/webp/docs/riff_container.
function readWebpDimensions(path) {
	const buf = readFileSync(path);
	const fourcc = buf.subarray(12, 16).toString('ascii');
	if (fourcc === 'VP8 ') {
		return {
			width: buf.readUInt16LE(26) & 0x3fff,
			height: buf.readUInt16LE(28) & 0x3fff
		};
	}
	if (fourcc === 'VP8L') {
		const b0 = buf[21];
		const b1 = buf[22];
		const b2 = buf[23];
		const b3 = buf[24];
		return {
			width: 1 + (((b1 & 0x3f) << 8) | b0),
			height: (1 + ((b3 << 10) | (b2 << 2) | ((b1 & 0xc0) >> 6))) & 0x3fff
		};
	}
	if (fourcc === 'VP8X') {
		return {
			width: 1 + buf.readUIntLE(24, 3),
			height: 1 + buf.readUIntLE(27, 3)
		};
	}
	throw new Error(`unknown WebP variant ${fourcc} in ${path}`);
}

async function captureTheme(browser, themeName) {
	const context = await browser.newContext({ colorScheme: themeName, deviceScaleFactor: 1 });
	await configureAppPrefs(context, themeName);
	const page = await context.newPage();

	console.log(`\n[${themeName}] logging in as ${EMAIL}…`);
	await login(page);
	console.log(`[${themeName}] capturing screenshots:`);

	for (const shot of SHOTS) {
		try {
			await captureOne(page, shot, themeName);
		} catch (err) {
			console.error(`✗ ${shot.name}-${themeName}: ${err.message}`);
			process.exitCode = 1;
		}
	}

	await context.close();
}

(async () => {
	const browser = await chromium.launch();
	for (const themeName of ['dark', 'light']) {
		await captureTheme(browser, themeName);
	}
	await browser.close();
})();
