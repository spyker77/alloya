#!/usr/bin/env node
/**
 * Capture fresh screenshots for the marketing platform page (`/platform`).
 *
 * Each shot has a deliberately different aspect ratio so that on the
 * platform page — where they alternate left/right at `lg:grid-cols-2`
 * with `class="h-auto w-full"` — the column heights vary, producing a
 * mild parallax effect when the user scrolls.
 *
 * Hard rule: keep every dimension under 2000px. The Anthropic chat
 * surface flatly rejects images ≥2000px in any axis with a non-recoverable
 * error during many-image requests, and we don't want a stale build of
 * the marketing page to bring that down on someone reviewing a PR.
 *
 * This package lives outside the main `frontend/` lockfile because
 * Playwright pulls a 92 MB Chromium bundle and platform-specific native
 * deps that broke `npm ci` in the production Docker build.
 *
 * First-time setup (once per machine):
 *   cd frontend/scripts/marketing-screenshots
 *   npm install
 *   npx playwright install chromium
 *
 * Then any time you want to refresh the marketing assets:
 *   make up && make seed                    # from repo root
 *   cd frontend/scripts/marketing-screenshots
 *   npm run capture
 *
 * Caddy proxies http://localhost (port 80) to the SvelteKit app, so the
 * BASE URL doesn't include a port.
 */
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { mkdirSync, statSync, unlinkSync, readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const __dirname = dirname(fileURLToPath(import.meta.url));
// __dirname is .../frontend/scripts/marketing-screenshots; the platform
// images live at .../frontend/static/images/platform.
const OUT_DIR = join(__dirname, '..', '..', 'static', 'images', 'platform');
mkdirSync(OUT_DIR, { recursive: true });

const BASE = process.env.PLATFORM_BASE || 'http://localhost';
const EMAIL = process.env.DEMO_EMAIL || 'demo@alloya.ru';
const PASSWORD = process.env.DEMO_PASSWORD || 'DemoPass0+';

// Each shot defines its own viewport so the rendered layout matches the
// breakpoint we want to advertise (1280–1600 desktop sizes), and a
// `clipHeight` that crops the screenshot to the part we actually want
// shown — the full viewport screenshot would otherwise include the page
// footer or empty whitespace below the fold for short pages.
//
// Aspect ratios are spread across 16:9 / 3:2 / 1:1 / 4:5 / 4:7 so the
// column heights differ noticeably on the marketing grid and the eye is
// drawn down through alternating heights.
const SHOTS = [
	// Wide landscape — the dashboard's "command-centre" feel.
	{
		name: 'analytics',
		url: '/dashboard',
		viewport: { width: 1600, height: 1100 },
		clipHeight: 1100
	},
	// Slightly different landscape so the next row breaks the pattern.
	{
		name: 'assistants',
		url: '/dashboard/assistants',
		viewport: { width: 1500, height: 1000 },
		clipHeight: 1000
	},
	// Tall portrait — knowledge base with a long document list.
	{
		name: 'knowledge',
		url: '/dashboard/knowledge',
		viewport: { width: 1280, height: 1100 },
		clipHeight: 1100
	},
	// Tall portrait — the call-detail page is long but cropped just
	// past the recording waveform; the bottom 600px were always empty.
	{
		name: 'call-detail',
		url: '/dashboard/calls', // resolved at runtime to the first call's detail page
		viewport: { width: 1100, height: 1320 },
		clipHeight: 1320,
		resolveCallDetail: true
	},
	// Short wide — live monitoring with a fake in-progress call injected
	// via a mocked WebSocket (see ``installLiveCallMock``). Without the
	// mock the page renders an empty state, which is realistic but a
	// terrible marketing screenshot.
	{
		name: 'live-monitoring',
		url: '/dashboard/live',
		viewport: { width: 1500, height: 700 },
		clipHeight: 700,
		mockLiveCall: true
	},
	// Medium portrait — campaigns list.
	{
		name: 'campaigns',
		url: '/dashboard/campaigns',
		viewport: { width: 1380, height: 1100 },
		clipHeight: 1100
	},
	// Medium portrait — compliance settings tab.
	{
		name: 'security',
		url: '/dashboard/settings?tab=compliance',
		viewport: { width: 1200, height: 900 },
		clipHeight: 900
	},
	// Wide landscape — provider grid.
	{
		name: 'integrations',
		url: '/dashboard/integrations',
		viewport: { width: 1600, height: 950 },
		clipHeight: 950
	}
];

/**
 * Quality floor for individual captures. A WebP under 5 KB is almost
 * certainly a blank/error page — reasonable dashboard pages produce
 * 20–80 KB at our settings. We fail the run rather than silently ship
 * an empty marketing image.
 */
const MIN_FILE_SIZE_BYTES = 5_000;

async function login(page) {
	await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
	await page.fill('input[type=email]', EMAIL);
	await page.fill('input[type=password]', PASSWORD);
	await page.click('button[type=submit]');
	await page.waitForURL(`${BASE}/dashboard`, { timeout: 15000 });
	// The dashboard does a few cascading API calls after route mount; wait
	// for the chart to draw before we return.
	await page.waitForLoadState('networkidle');
}

/**
 * Pin app preferences via localStorage before any page mounts.
 *
 * - ``theme`` drives the dashboard / website's `<html class="dark">`
 *   toggle, so this is what makes the screenshot light vs dark. We also
 *   flip the playwright context's `colorScheme` so prefers-color-scheme
 *   media queries (e.g. for fonts and a few illustration tweaks) match.
 * - ``sidebar-collapsed=true`` keeps the dashboard chrome out of the way,
 *   giving each screenshot ~200 extra pixels of usable content width and
 *   avoiding cramped wraps like the "Длительность" label on call-detail.
 */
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
	const href = await page.$eval('a[href^="/dashboard/calls/"]', (el) => el.getAttribute('href'));
	return href; // already starts with /dashboard/calls/<uuid>
}

/**
 * Inject a mock WebSocket that hijacks the live-monitoring connection.
 *
 * The live page subscribes to ``/api/live/ws?token=…`` and renders state
 * driven entirely by ``call_started`` / ``transcript_update`` / ``call_ended``
 * events — there's no DB query that would let us seed an in-progress call
 * the normal way. Instead we replace ``window.WebSocket`` for that single
 * URL pattern, fire a synthetic ``call_started`` event, and let the page
 * render exactly as it would for a real call.
 *
 * Other WebSockets on the page (notifications, etc.) are passed through
 * to the real implementation untouched.
 *
 * Must be invoked via ``page.addInitScript`` BEFORE the page navigates,
 * since the original ``window.WebSocket`` is captured at construction time
 * by the SvelteKit runtime.
 */
async function installLiveCallMock(page) {
	await page.addInitScript(() => {
		const RealWebSocket = window.WebSocket;
		// Capture timestamps in the page context so the times shown on the
		// rendered card are realistic relative to the screenshot moment.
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
					{
						speaker: 'caller',
						message: 'Здравствуйте, у меня вопрос по бронированию столика на пятницу.'
					},
					{
						speaker: 'assistant',
						message: 'Конечно, помогу с бронированием. На какое время и сколько гостей?'
					},
					{
						speaker: 'caller',
						message: 'На восемь вечера, нас будет четверо.'
					},
					{
						speaker: 'assistant',
						message: 'Принято — пятница, 20:00, столик на четверых. Оформляю бронь.'
					}
				]
			}
		};

		// Drop-in replacement for the WebSocket constructor. Real WS is
		// only bypassed for the live endpoint; everything else (including
		// reconnect heartbeats on other channels) goes through unchanged.
		window.WebSocket = function (url, protocols) {
			if (typeof url === 'string' && url.includes('/api/live/ws')) {
				const fake = {
					url,
					readyState: 0, // CONNECTING; flipped to OPEN after the handshake delay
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
				// Mimic the WS open + initial server hello sequence with a
				// short delay so the page's "connecting" state has a chance
				// to render before flipping to "Подключено".
				setTimeout(() => {
					fake.readyState = 1;
					fake.onopen?.({});
					fake.onmessage?.({ data: JSON.stringify(fakeCallStartedEvent) });
				}, 100);
				return fake;
			}
			return new RealWebSocket(url, protocols);
		};
		// Preserve the constants the page might check on the constructor.
		window.WebSocket.CONNECTING = 0;
		window.WebSocket.OPEN = 1;
		window.WebSocket.CLOSING = 2;
		window.WebSocket.CLOSED = 3;
	});
}

async function captureOne(page, shot, themeName) {
	await page.setViewportSize(shot.viewport);

	if (shot.mockLiveCall) {
		await installLiveCallMock(page);
	}

	const target = shot.resolveCallDetail ? await resolveFirstCallId(page) : shot.url;
	await page.goto(`${BASE}${target}`, { waitUntil: 'networkidle' });
	// Small extra settle for animations / lazy-loaded charts. The live
	// page also needs a beat for the synthetic call_started event to
	// land and Svelte to render the panels.
	await page.waitForTimeout(shot.mockLiveCall ? 1500 : 800);
	// Playwright only writes PNG/JPEG; route through `cwebp` (Homebrew)
	// for the final WebP. PNG → cwebp -q 85 keeps the screenshots crisp
	// without ballooning bundle size; the originals were 38–268 KB and
	// we want to stay roughly in that envelope.
	const tmpPng = join(OUT_DIR, `${shot.name}-${themeName}.png`);
	const out = join(OUT_DIR, `${shot.name}-${themeName}.webp`);
	await page.screenshot({
		path: tmpPng,
		type: 'png',
		clip: {
			x: 0,
			y: 0,
			width: shot.viewport.width,
			height: shot.clipHeight
		}
	});
	execFileSync('cwebp', ['-q', '85', '-quiet', tmpPng, '-o', out]);
	unlinkSync(tmpPng);

	// Post-capture validation — every shot must end with a sensibly-
	// sized WebP whose dimensions match what we asked for. Catches
	// silent failures (page errored, mock didn't fire, cwebp glitched)
	// that would otherwise ship as broken marketing assets.
	const stat = statSync(out);
	if (stat.size < MIN_FILE_SIZE_BYTES) {
		throw new Error(`output ${out} is ${stat.size} bytes (< ${MIN_FILE_SIZE_BYTES}); likely a blank capture`);
	}
	const dims = readWebpDimensions(out);
	if (dims.width !== shot.viewport.width || dims.height !== shot.clipHeight) {
		throw new Error(
			`output ${out} is ${dims.width}×${dims.height}, expected ${shot.viewport.width}×${shot.clipHeight}`
		);
	}
	console.log(`✓ ${shot.name}-${themeName}.webp  ${dims.width}×${dims.height}  ${(stat.size / 1024).toFixed(1)} KB`);
}

/**
 * Read width/height from a VP8/VP8L/VP8X WebP container without pulling
 * in `sharp` or shelling out to ImageMagick. Three encoders, three
 * different fixed offsets — see https://developers.google.com/speed/webp/docs/riff_container.
 */
function readWebpDimensions(path) {
	const buf = readFileSync(path);
	const fourcc = buf.subarray(12, 16).toString('ascii');
	if (fourcc === 'VP8 ') {
		// Lossy: width/height live at offset 26, 14-bit little-endian.
		return {
			width: buf.readUInt16LE(26) & 0x3fff,
			height: buf.readUInt16LE(28) & 0x3fff
		};
	}
	if (fourcc === 'VP8L') {
		// Lossless: 14-bit width-1 / height-1 packed into bytes 21–24.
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
		// Extended: 24-bit width-1 / height-1 at offset 24.
		return {
			width: 1 + buf.readUIntLE(24, 3),
			height: 1 + buf.readUIntLE(27, 3)
		};
	}
	throw new Error(`unknown WebP variant ${fourcc} in ${path}`);
}

/**
 * Capture every shot in both themes. We use one browser process and a
 * fresh context per theme — sharing a single context across themes would
 * mean toggling the dashboard's runtime theme store and waiting for the
 * dark-class transition, while a fresh context just pins localStorage
 * and the prefers-color-scheme signal at construction time, which is
 * deterministic and a few seconds faster.
 */
async function captureTheme(browser, themeName) {
	const context = await browser.newContext({
		// Pin the prefers-color-scheme media query so it agrees with the
		// localStorage `theme` we set in `configureAppPrefs`. The two
		// signals usually match in production (the user's `system`
		// preference resolves to whatever the OS says); pinning both
		// keeps font + illustration choices consistent in the screenshot.
		colorScheme: themeName,
		// 1× DPR — keeps file sizes manageable and dimensions predictable.
		// The platform page renders these images at ≤640px wide anyway.
		deviceScaleFactor: 1
	});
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
