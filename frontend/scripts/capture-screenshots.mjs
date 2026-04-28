/**
 * Capture dashboard screenshots for the platform marketing page.
 *
 * Usage:  node scripts/capture-screenshots.mjs
 *
 * Prerequisites:
 *   - npx playwright install chromium
 *   - The app must be running at http://localhost
 *   - Run upload-demo-knowledge.mjs first for the knowledge screenshot
 *
 * Note: live-monitoring screenshot requires an active call.
 *       Run check_meter_reading.py first, then use capture-live.mjs.
 */

import { chromium } from 'playwright';
import { execSync } from 'child_process';
import { mkdirSync, unlinkSync, readdirSync } from 'fs';
import path from 'path';

const BASE_URL = 'http://localhost';
const OUT_DIR = path.resolve('static/images/platform');
const VIEWPORT = { width: 1280, height: 800 };

// Ensure output directory exists
mkdirSync(OUT_DIR, { recursive: true });

// Call detail page for the "Understand every conversation" section.
// Update this ID when demo data changes.
const CALL_DETAIL_ID = '21d10a48-bca2-47c5-8bda-468711c7cd27';

const SHOTS = [
	{
		// Dashboard overview — KPIs, charts, sentiment, recent calls
		name: 'analytics',
		url: '/dashboard',
		waitFor: 'main'
	},
	{
		// Role selection grid — "A specialist for every job"
		// Captures from top of main down to the bottom of the role-selection card,
		// trimming before the "About your assistant" form below.
		name: 'assistants',
		url: '/dashboard/assistants/new',
		waitFor: 'main',
		clipToSelector: 'main',
		clipBottomAfter: 'Выберите роль',
		clipBottomPadding: 16
	},
	{
		// Knowledge base with uploaded documents
		name: 'knowledge',
		url: '/dashboard/knowledge',
		waitFor: 'main'
	},
	{
		// Call detail view — transcript, sentiment, summary, audio
		name: 'call-detail',
		url: `/dashboard/calls/${CALL_DETAIL_ID}`,
		waitFor: 'main'
	},
	// Live monitoring is captured separately via capture-live.mjs (needs active call).
	// Do NOT add it here — the empty-state screenshot is misleading.
	{
		// Campaign management
		name: 'campaigns',
		url: '/dashboard/campaigns',
		waitFor: 'main'
	},
	// Integrations screenshot is a Swagger UI capture (light-themed, /docs).
	// Captured separately — do NOT add a /dashboard/integrations entry here.
	{
		// API key management
		name: 'security',
		url: '/dashboard/settings',
		waitFor: 'main',
		actions: async (page) => {
			const apiKeysTab = page.locator('button, a, [role="tab"]').filter({ hasText: /API/i });
			if ((await apiKeysTab.count()) > 0) {
				await apiKeysTab.first().click();
				await page.waitForTimeout(1000);
			}
		}
	}
];

async function run() {
	const browser = await chromium.launch({ headless: true });
	const context = await browser.newContext({
		viewport: VIEWPORT,
		colorScheme: 'dark',
		deviceScaleFactor: 2,
		locale: 'ru-RU'
	});

	const page = await context.newPage();

	// ── Login ──────────────────────────────────────────────────────────────────
	console.log('🔑 Logging in…');
	await page.goto(`${BASE_URL}/login`, { waitUntil: 'networkidle' });

	await page.fill('input[type="email"], input[name="email"]', 'demo@alloya.ru');
	await page.fill('input[type="password"], input[name="password"]', 'DemoPass0+');
	await page.click('button[type="submit"]');

	await page.waitForURL('**/dashboard**', { timeout: 15000 });
	console.log('✅ Logged in, on dashboard');

	// ── Capture each screenshot ───────────────────────────────────────────────
	for (const shot of SHOTS) {
		console.log(`📸 Capturing: ${shot.name}`);

		await page.goto(`${BASE_URL}${shot.url}`, { waitUntil: 'networkidle' });

		// Wait for content
		if (shot.waitFor) {
			try {
				await page.waitForSelector(shot.waitFor, { timeout: 8000 });
			} catch {
				console.log(`   ⚠️  Selector "${shot.waitFor}" not found, proceeding anyway`);
			}
		}

		// Run custom actions
		if (shot.actions) {
			await shot.actions(page);
		}

		// Wait for animations / lazy loading
		await page.waitForTimeout(1500);

		const pngPath = path.join(OUT_DIR, `${shot.name}.png`);

		if (shot.clipBottomAfter) {
			// Capture from top of clipToSelector down to the bottom of the section
			// that contains the given heading text. Finds the heading, walks up to its
			// nearest large container, and clips at that container's bottom edge.
			const container = await page.$(shot.clipToSelector || 'main');
			if (container) {
				// First measure to know how tall the viewport needs to be
				const sectionBottom = await page.evaluate((text) => {
					const headings = document.querySelectorAll('h1, h2, h3, h4');
					for (const h of headings) {
						if (h.textContent.trim().startsWith(text)) {
							// Walk up to find the section card container
							let el = h.parentElement;
							for (let i = 0; i < 8; i++) {
								if (el && el.getBoundingClientRect().height > 400) {
									return el.getBoundingClientRect().bottom;
								}
								el = el?.parentElement;
							}
							// Fallback: use the heading's parent
							return h.parentElement?.getBoundingClientRect().bottom ?? null;
						}
					}
					return null;
				}, shot.clipBottomAfter);

				if (sectionBottom !== null) {
					const padding = shot.clipBottomPadding ?? 16;
					const neededHeight = Math.ceil(sectionBottom + padding) + 10;
					if (neededHeight > VIEWPORT.height) {
						await page.setViewportSize({ width: VIEWPORT.width, height: neededHeight });
						await page.waitForTimeout(500);
					}

					// Re-measure after resize
					const box = await container.boundingBox();
					const newBottom = await page.evaluate((text) => {
						const headings = document.querySelectorAll('h1, h2, h3, h4');
						for (const h of headings) {
							if (h.textContent.trim().startsWith(text)) {
								let el = h.parentElement;
								for (let i = 0; i < 8; i++) {
									if (el && el.getBoundingClientRect().height > 400) {
										return el.getBoundingClientRect().bottom;
									}
									el = el?.parentElement;
								}
								return h.parentElement?.getBoundingClientRect().bottom ?? null;
							}
						}
						return null;
					}, shot.clipBottomAfter);

					const clipHeight = (newBottom ?? sectionBottom) - box.y + padding;
					await page.screenshot({
						path: pngPath,
						clip: {
							x: box.x,
							y: box.y,
							width: box.width,
							height: Math.max(clipHeight, 200)
						}
					});

					await page.setViewportSize(VIEWPORT);
				} else {
					await page.screenshot({ path: pngPath, fullPage: false });
				}
			} else {
				await page.screenshot({ path: pngPath, fullPage: false });
			}
		} else {
			// Capture the full <main> element (standard approach)
			const mainEl = await page.$('main');
			if (mainEl) {
				await mainEl.screenshot({ path: pngPath });
			} else {
				await page.screenshot({
					path: pngPath,
					clip: { x: 256, y: 0, width: VIEWPORT.width - 256, height: VIEWPORT.height }
				});
			}
		}

		console.log(`   ✅ Saved ${pngPath}`);
	}

	await browser.close();

	// ── Convert PNG → WebP ────────────────────────────────────────────────────
	console.log('\n🔄 Converting to WebP…');
	for (const shot of SHOTS) {
		const pngPath = path.join(OUT_DIR, `${shot.name}.png`);
		const webpPath = path.join(OUT_DIR, `${shot.name}.webp`);
		try {
			execSync(`cwebp -q 85 "${pngPath}" -o "${webpPath}"`, { stdio: 'pipe' });
			console.log(`   ✅ ${shot.name}.webp`);
		} catch {
			try {
				execSync(`npx --yes sharp-cli --input "${pngPath}" --output "${webpPath}" -- webp --quality 85`, {
					stdio: 'pipe'
				});
				console.log(`   ✅ ${shot.name}.webp (via sharp)`);
			} catch {
				console.log(`   ⚠️  WebP conversion failed for ${shot.name}, keeping PNG`);
			}
		}
	}

	// Clean up PNG files
	console.log('\n🧹 Cleaning up PNGs…');
	for (const shot of SHOTS) {
		const pngPath = path.join(OUT_DIR, `${shot.name}.png`);
		try {
			unlinkSync(pngPath);
		} catch {
			/* ignore */
		}
	}

	console.log('\n🎉 Done! Screenshots saved to', OUT_DIR);
	const files = readdirSync(OUT_DIR);
	files.forEach((f) => console.log(`   ${f}`));
}

run().catch((err) => {
	console.error('❌ Error:', err);
	process.exit(1);
});
