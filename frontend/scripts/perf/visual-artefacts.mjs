#!/usr/bin/env node
// Frame-time distribution + long-task + RAF-jitter diagnostic. Mean
// scroll-FPS hides jank that p95/max expose.
import { chromium } from 'playwright';

const BASE = process.env.PERF_BASE_URL ?? 'http://127.0.0.1:4174';
const ROUTES = ['/', '/partners', '/solutions/restaurants', '/pricing', '/platform'];

function pct(arr, p) {
	if (arr.length === 0) return null;
	const sorted = [...arr].sort((a, b) => a - b);
	const idx = Math.floor((sorted.length - 1) * p);
	return sorted[idx];
}

async function frameStatsDuringScroll(page, distancePx, durationMs) {
	return await page.evaluate(
		async ({ distance, duration }) => {
			const frameTimes = [];
			let lastFrame = performance.now();
			let firstFrame = lastFrame;

			const longTasks = [];
			const lt = new PerformanceObserver((list) => {
				for (const e of list.getEntries()) longTasks.push({ start: e.startTime, dur: e.duration });
			});
			try {
				lt.observe({ type: 'longtask', buffered: true });
			} catch {
				/* longtask unsupported */
			}

			const layoutShifts = [];
			const ls = new PerformanceObserver((list) => {
				for (const e of list.getEntries()) if (!e.hadRecentInput) layoutShifts.push(e.value);
			});
			try {
				ls.observe({ type: 'layout-shift', buffered: true });
			} catch {
				/* unsupported */
			}

			await new Promise((resolve) => {
				const startY = window.scrollY;
				const targetY = Math.min(startY + distance, document.body.scrollHeight - innerHeight);
				const startTs = performance.now();
				function tick(now) {
					const delta = now - lastFrame;
					if (frameTimes.length > 0 || delta < 50) frameTimes.push(delta);
					lastFrame = now;
					const t = Math.min((now - startTs) / duration, 1);
					window.scrollTo(0, startY + (targetY - startY) * (1 - Math.pow(1 - t, 3)));
					if (t < 1) requestAnimationFrame(tick);
					else setTimeout(resolve, 100);
				}
				requestAnimationFrame(tick);
			});

			lt.disconnect();
			ls.disconnect();

			return {
				frameTimes,
				longTasks: longTasks.map((t) => Math.round(t.dur)),
				clsDuringScroll: +layoutShifts.reduce((s, v) => s + v, 0).toFixed(4),
				wallClock: Math.round(lastFrame - firstFrame)
			};
		},
		{ distance: distancePx, duration: durationMs }
	);
}

async function rafJitterAtIdle(page, durationMs) {
	return await page.evaluate(async (duration) => {
		const frameTimes = [];
		await new Promise((resolve) => {
			let lastFrame = performance.now();
			const startTs = lastFrame;
			function tick(now) {
				frameTimes.push(now - lastFrame);
				lastFrame = now;
				if (now - startTs < duration) requestAnimationFrame(tick);
				else resolve();
			}
			requestAnimationFrame(tick);
		});
		return frameTimes.slice(1);
	}, durationMs);
}

async function themeToggleLatency(page) {
	// Russian aria-labels: 'Ночь' in light mode, 'День' in dark.
	return await page.evaluate(async () => {
		const btn = document.querySelector('header button[aria-label="Ночь"], header button[aria-label="День"]');
		if (!btn) return { error: 'theme-button-not-found' };
		const beforeClass = document.documentElement.className;
		const t0 = performance.now();
		btn.click();
		// Two RAFs covers class swap + paint.
		await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
		const t1 = performance.now();
		const afterClass = document.documentElement.className;
		const themeChanged = beforeClass !== afterClass;
		await new Promise((r) => setTimeout(r, 200));
		const lateShifts = (performance.getEntriesByType('layout-shift') ?? [])
			.filter((e) => !e.hadRecentInput && e.startTime >= t0)
			.reduce((s, e) => s + e.value, 0);
		return {
			latencyMs: Math.round((t1 - t0) * 10) / 10,
			themeChanged,
			clsAfterToggle: +lateShifts.toFixed(4)
		};
	});
}

async function imagePopIn(page) {
	return await page.evaluate(async () => {
		const imgs = [...document.querySelectorAll('img[loading="lazy"]')];
		const before = imgs.filter((i) => i.complete).length;
		window.scrollTo(0, document.body.scrollHeight);
		await new Promise((r) => setTimeout(r, 800));
		const after = imgs.filter((i) => i.complete).length;
		const ls = performance.getEntriesByType('layout-shift') ?? [];
		const lateShifts = ls.filter((e) => !e.hadRecentInput).reduce((s, e) => s + e.value, 0);
		return {
			lazyImagesTotal: imgs.length,
			loadedBeforeScroll: before,
			loadedAfterScroll: after,
			clsTotal: +lateShifts.toFixed(4)
		};
	});
}

async function measureRoute(browser, route) {
	const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
	const page = await ctx.newPage();
	await page.goto(`${BASE}${route}`, { waitUntil: 'load', timeout: 30_000 });
	await page.waitForTimeout(800);

	const scroll = await frameStatsDuringScroll(page, 1800, 1500);
	const idleJitter = route === '/' ? await rafJitterAtIdle(page, 2000) : null;
	const theme = await themeToggleLatency(page);
	const imgs = route === '/platform' ? await imagePopIn(page) : null;

	await ctx.close();

	const ft = scroll.frameTimes;
	return {
		route,
		scroll_frames_total: ft.length,
		scroll_frame_p50_ms: pct(ft, 0.5)?.toFixed(1),
		scroll_frame_p95_ms: pct(ft, 0.95)?.toFixed(1),
		scroll_frame_max_ms: ft.length ? Math.max(...ft).toFixed(1) : null,
		scroll_jank_frames_pct: ft.length ? +((ft.filter((d) => d > 16.7).length / ft.length) * 100).toFixed(1) : null,
		scroll_severe_jank_frames: ft.filter((d) => d > 50).length,
		scroll_long_tasks_count: scroll.longTasks.length,
		scroll_long_tasks_total_ms: scroll.longTasks.reduce((s, t) => s + t, 0),
		scroll_cls: scroll.clsDuringScroll,
		idle_raf_p50_ms: idleJitter ? pct(idleJitter, 0.5)?.toFixed(1) : null,
		idle_raf_p95_ms: idleJitter ? pct(idleJitter, 0.95)?.toFixed(1) : null,
		idle_raf_max_ms: idleJitter ? Math.max(...idleJitter).toFixed(1) : null,
		idle_raf_above_18ms_pct: idleJitter
			? +((idleJitter.filter((d) => d > 18).length / idleJitter.length) * 100).toFixed(1)
			: null,
		theme_toggle_ms: theme.latencyMs ?? theme.error,
		image_pop_in: imgs ?? null
	};
}

async function main() {
	const browser = await chromium.launch({ headless: true });
	const all = [];
	for (const route of ROUTES) {
		process.stderr.write(`[artefacts] ${route}\n`);
		try {
			all.push(await measureRoute(browser, route));
		} catch (e) {
			all.push({ route, error: String(e?.message ?? e) });
		}
	}
	await browser.close();

	console.log(
		'\nroute                              p50    p95    max  jank%  sev  longT  cls    rafP95  rafMax  themeMS'
	);
	for (const r of all) {
		if (r.error) {
			console.log(`${r.route.padEnd(34)} ERROR ${r.error.slice(0, 60)}`);
			continue;
		}
		console.log(
			`${r.route.padEnd(34)}  ${String(r.scroll_frame_p50_ms).padStart(5)}  ${String(r.scroll_frame_p95_ms).padStart(5)}  ${String(r.scroll_frame_max_ms).padStart(5)}  ${String(r.scroll_jank_frames_pct).padStart(4)}%  ${String(r.scroll_severe_jank_frames).padStart(3)}  ${String(r.scroll_long_tasks_total_ms).padStart(4)}  ${String(r.scroll_cls).padStart(6)}  ${String(r.idle_raf_p95_ms ?? '—').padStart(6)}  ${String(r.idle_raf_max_ms ?? '—').padStart(6)}  ${String(r.theme_toggle_ms).padStart(6)}`
		);
		if (r.image_pop_in) {
			console.log(`  /platform image pop-in: ${JSON.stringify(r.image_pop_in)}`);
		}
	}
}

main().catch((e) => {
	console.error(e);
	process.exit(1);
});
