/**
 * Upload demo knowledge base documents via the dashboard UI.
 *
 * Usage:  node scripts/upload-demo-knowledge.mjs
 */

import { chromium } from 'playwright';
import path from 'path';

const BASE_URL = 'http://localhost';
const DEMO_DIR = '/tmp/demo-knowledge';

const FILES = [
	'FAQ.md',
	'Company-Policy.md',
	'Pricing-Plans.md',
	'Product-Catalog.md',
	'Opening-Hours.txt',
	'Appointment-Booking.md'
];

async function run() {
	const browser = await chromium.launch({ headless: true });
	const context = await browser.newContext({
		viewport: { width: 1280, height: 800 },
		colorScheme: 'dark',
		deviceScaleFactor: 2,
		locale: 'en-US'
	});
	const page = await context.newPage();

	// ── Login ──────────────────────────────────────────────────────────────────
	console.log('🔑 Logging in…');
	await page.goto(`${BASE_URL}/login`, { waitUntil: 'networkidle' });
	await page.fill('input[type="email"], input[name="email"]', 'demo@alloya.ru');
	await page.fill('input[type="password"], input[name="password"]', 'DemoPass0+');
	await page.click('button[type="submit"]');
	await page.waitForURL('**/dashboard**', { timeout: 15000 });
	console.log('✅ Logged in');

	// ── Navigate to Knowledge page ────────────────────────────────────────────
	await page.goto(`${BASE_URL}/dashboard/knowledge`, { waitUntil: 'networkidle' });
	await page.waitForTimeout(1000);
	console.log('📚 On Knowledge page');

	// ── Upload files one by one via the file input ────────────────────────────
	for (const filename of FILES) {
		const filePath = path.join(DEMO_DIR, filename);
		console.log(`📤 Uploading: ${filename}`);

		// Find the file input (it may be hidden, attached to the drop zone)
		const fileInput = page.locator('input[type="file"]');

		if ((await fileInput.count()) > 0) {
			await fileInput.first().setInputFiles(filePath);
			// Wait for upload to complete
			await page.waitForTimeout(2000);
			console.log(`   ✅ Uploaded ${filename}`);
		} else {
			console.log(`   ⚠️  No file input found, trying drop zone approach`);
			// Try dispatching files to the drop zone
			const dropZone = page.locator('[class*="drop"], [class*="upload"], [class*="dashed"]').first();
			if ((await dropZone.count()) > 0) {
				const dataTransfer = await page.evaluateHandle(() => new DataTransfer());
				await dropZone.dispatchEvent('drop', { dataTransfer });
			}
		}
	}

	// Wait for all uploads to process
	console.log('\n⏳ Waiting for processing…');
	await page.waitForTimeout(5000);

	// Verify uploads
	await page.goto(`${BASE_URL}/dashboard/knowledge`, { waitUntil: 'networkidle' });
	await page.waitForTimeout(2000);

	// Take a screenshot to verify
	const mainEl = await page.$('main');
	if (mainEl) {
		await mainEl.screenshot({ path: '/tmp/demo-knowledge/verification.png' });
		console.log('📸 Verification screenshot saved');
	}

	await browser.close();
	console.log('\n🎉 Done!');
}

run().catch((err) => {
	console.error('❌ Error:', err);
	process.exit(1);
});
