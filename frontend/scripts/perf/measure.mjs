#!/usr/bin/env node
// Real-browser CWV + scroll-FPS measurement against a prod server. Output
// to .perf/<timestamp>-<git-sha>.json. See README for setup.
import { chromium } from 'playwright';
import { execSync } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

const BASE = process.env.PERF_BASE_URL ?? 'http://127.0.0.1:4174';
const OUT_DIR = resolve(process.cwd(), '.perf');
mkdirSync(OUT_DIR, { recursive: true });

const ROUTES = ['/', '/partners', '/solutions/restaurants', '/pricing', '/platform'];
const FORMS = [
	{ name: 'desktop', viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
	{ name: 'mobile', viewport: { width: 375, height: 812 }, deviceScaleFactor: 2 }
];

const gitSha = (() => {
	try {
		return execSync('git rev-parse --short HEAD', { stdio: ['ignore', 'pipe', 'ignore'] })
			.toString()
			.trim();
	} catch {
		return 'nogit';
	}
})();

function pageCollectorSource(scrollDistancePx) {
	return `(${async (scrollDistance) => {
		const out = { lcp: null, fcp: null, cls: 0, lcpEl: null, longTasks: [], inp: null };
		const lcpObs = new PerformanceObserver((l) => {
			const last = l.getEntries().slice(-1)[0];
			if (last) {
				out.lcp = last.startTime;
				if (last.element)
					out.lcpEl = {
						tag: last.element.tagName,
						id: last.element.id || null,
						cls: last.element.className?.toString().slice(0, 80) || null,
						text: (last.element.innerText || '').slice(0, 80)
					};
			}
		});
		lcpObs.observe({ type: 'largest-contentful-paint', buffered: true });
		new PerformanceObserver((l) => {
			const e = l.getEntries().find((p) => p.name === 'first-contentful-paint');
			if (e) out.fcp = e.startTime;
		}).observe({ type: 'paint', buffered: true });
		new PerformanceObserver((l) => {
			for (const e of l.getEntries()) if (!e.hadRecentInput) out.cls += e.value;
		}).observe({ type: 'layout-shift', buffered: true });
		new PerformanceObserver((l) => {
			for (const e of l.getEntries())
				out.longTasks.push({ start: Math.round(e.startTime), dur: Math.round(e.duration) });
		}).observe({ type: 'longtask', buffered: true });

		// Wait for LCP to stabilise (2.5s heuristic — page is settled by then for static prerender).
		await new Promise((r) => setTimeout(r, 2500));

		let rafCount = 0;
		let firstFrame = 0;
		let lastFrame = 0;
		await new Promise((resolve) => {
			let done = false;
			const startY = window.scrollY;
			const targetY = Math.min(startY + scrollDistance, document.body.scrollHeight - innerHeight);
			const startTs = performance.now();
			const duration = 1000;
			function tick(now) {
				if (!firstFrame) firstFrame = now;
				lastFrame = now;
				rafCount++;
				const t = Math.min((now - startTs) / duration, 1);
				const y = startY + (targetY - startY) * (1 - Math.pow(1 - t, 3));
				window.scrollTo(0, y);
				if (t < 1) requestAnimationFrame(tick);
				else if (!done) {
					done = true;
					setTimeout(resolve, 100);
				}
			}
			requestAnimationFrame(tick);
		});
		const elapsed = lastFrame - firstFrame;
		out.scrollFps = elapsed > 0 ? Math.round((rafCount * 1000) / elapsed) : null;

		out.viewTransitionRule = (() => {
			for (const ss of document.styleSheets) {
				try {
					for (const r of ss.cssRules) if (r.cssText && r.cssText.includes('@view-transition')) return r.cssText;
				} catch {
					/* unreadable cross-origin sheet; skip */
				}
			}
			return null;
		})();

		return out;
	}})(${scrollDistancePx})`;
}

async function measureRoute(browser, form, route) {
	const ctx = await browser.newContext({
		viewport: form.viewport,
		deviceScaleFactor: form.deviceScaleFactor,
		userAgent:
			form.name === 'mobile'
				? 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1'
				: undefined,
		// Honour a moderate throttle so numbers approximate a real device, not localhost.
		// Playwright doesn't natively throttle CPU; network throttling via CDP below.
		ignoreHTTPSErrors: true
	});
	const page = await ctx.newPage();

	const requests = [];
	page.on('response', async (resp) => {
		try {
			const req = resp.request();
			requests.push({
				url: resp.url().replace(BASE, ''),
				type: req.resourceType(),
				status: resp.status(),
				size: Number((await resp.headerValue('content-length')) ?? 0)
			});
		} catch {
			/* response may be aborted before headers settle; skip */
		}
	});

	// Mobile: emulate Slow 4G + 4× CPU via CDP for parity with Lighthouse mobile.
	if (form.name === 'mobile') {
		const cdp = await ctx.newCDPSession(page);
		await cdp.send('Network.emulateNetworkConditions', {
			offline: false,
			downloadThroughput: (1.6 * 1024 * 1024) / 8,
			uploadThroughput: (750 * 1024) / 8,
			latency: 150
		});
		await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
	}

	const t0 = Date.now();
	await page.goto(`${BASE}${route}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
	const navTime = Date.now() - t0;

	const collected = await page.evaluate(pageCollectorSource(form.viewport.height * 2));
	const totalKb = Math.round(requests.reduce((s, r) => s + r.size, 0) / 1024);
	const byType = requests.reduce((acc, r) => {
		acc[r.type] = acc[r.type] || { n: 0, kb: 0 };
		acc[r.type].n++;
		acc[r.type].kb += r.size / 1024;
		return acc;
	}, {});
	for (const k of Object.keys(byType)) byType[k].kb = Math.round(byType[k].kb);

	await ctx.close();

	return {
		route,
		form: form.name,
		nav_ms: navTime,
		fcp_ms: collected.fcp ? Math.round(collected.fcp) : null,
		lcp_ms: collected.lcp ? Math.round(collected.lcp) : null,
		lcp_element: collected.lcpEl,
		cls: +collected.cls.toFixed(4),
		scroll_fps: collected.scrollFps,
		long_tasks: collected.longTasks.length,
		long_tasks_total_ms: collected.longTasks.reduce((s, t) => s + t.dur, 0),
		view_transition_rule: collected.viewTransitionRule,
		total_kb: totalKb,
		requests: requests.length,
		by_type: byType
	};
}

async function main() {
	// Default to standard headless (Playwright 1.59 doesn't accept the
	// 'shell' string here, only boolean). For deeper rigor (visible RAF,
	// VT firing) set PERF_HEADLESS=false to launch a visible window.
	const headless = process.env.PERF_HEADLESS !== 'false';
	const browser = await chromium.launch({ headless });
	const all = [];
	for (const form of FORMS) {
		for (const route of ROUTES) {
			process.stderr.write(`[perf] ${form.name.padEnd(7)} ${route}\n`);
			try {
				all.push(await measureRoute(browser, form, route));
			} catch (e) {
				all.push({ route, form: form.name, error: String(e?.message ?? e) });
			}
		}
	}
	await browser.close();

	const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
	const outFile = resolve(OUT_DIR, `${stamp}-${gitSha}.json`);
	writeFileSync(outFile, JSON.stringify({ stamp, gitSha, base: BASE, runs: all }, null, 2));
	process.stderr.write(`\n[perf] wrote ${outFile}\n`);

	console.log('\nroute                                form     fcp   lcp   cls   fps  totKB  reqs  lcpEl');
	for (const r of all) {
		if (r.error) {
			console.log(`${r.route.padEnd(36)} ${r.form.padEnd(8)} ERROR ${r.error.slice(0, 60)}`);
			continue;
		}
		const el = r.lcp_element
			? `${r.lcp_element.tag}${r.lcp_element.id ? '#' + r.lcp_element.id : ''}${r.lcp_element.cls ? '.' + r.lcp_element.cls.split(' ')[0] : ''}`
			: '—';
		console.log(
			`${r.route.padEnd(36)} ${r.form.padEnd(8)} ${String(r.fcp_ms ?? '—').padStart(5)} ${String(r.lcp_ms ?? '—').padStart(5)} ${String(r.cls).padStart(6)} ${String(r.scroll_fps ?? '—').padStart(4)} ${String(r.total_kb).padStart(6)} ${String(r.requests).padStart(5)}  ${el.slice(0, 40)}`
		);
	}
}

main().catch((e) => {
	console.error(e);
	process.exit(1);
});
