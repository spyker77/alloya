import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { PNG } from 'pngjs';
import { chromium } from 'playwright';

const BASE = process.env.AUDIT_BASE ?? 'http://localhost:5173';
const OUT = resolve(process.env.AUDIT_OUT ?? '../output/edge-audit');
const SCALE = 4;
const SIZE = { width: 320, height: 96 };
const CONTROL_NOTE =
	'control = the dark ring that shipped on 2026-09-17, drawn inline: the detector must see two lines at its top';
const MARGIN = 12;
const LINE_CONTRAST = 0.02;
const SHIPPED_DARK_RING = 'inset 0 1px 0 0 oklch(100% 0 0 / 0.05), 0 0 0 1px oklch(100% 0 0 / 0.1)';
const PROBES = {
	card: 'bg-card text-card-foreground border border-surface-border shadow-soft-sm rounded-xl',
	segmented: 'bg-card border border-surface-border shadow-soft-sm rounded-lg',
	glass: 'glass border border-surface-border shadow-soft-lg rounded-3xl',
	frosted: 'glass-frosted border border-surface-border shadow-soft rounded-2xl',
	dialog: 'glass border-border shadow-soft-lg rounded-xl border',
	tooltip: 'glass text-popover-foreground border-border shadow-soft-lg rounded-sm border'
};

function luminance(png, x, y) {
	const index = (png.width * y + x) << 2;
	return (0.2126 * png.data[index] + 0.7152 * png.data[index + 1] + 0.0722 * png.data[index + 2]) / 255;
}

function band(profile, start) {
	const values = profile.slice(start, start + SCALE);
	return values.reduce((sum, value) => sum + value, 0) / values.length;
}

function isStep(near, far, further) {
	const step = Math.abs(near - far);
	return step > LINE_CONTRAST && step > 2 * Math.abs(far - further);
}

function lines(profile) {
	const edge = MARGIN * SCALE;
	const outerFar = band(profile, edge - 3 * SCALE);
	const outer = band(profile, edge - 2 * SCALE);
	const ring = band(profile, edge - SCALE);
	const border = band(profile, edge);
	const inset = band(profile, edge + SCALE);
	const inner = band(profile, edge + 2 * SCALE);
	const innerFar = band(profile, edge + 3 * SCALE);
	const hasRing = isStep(ring, outer, outerFar) && Math.abs(ring - border) > LINE_CONTRAST;
	const hasBorder = isStep(border, inner, innerFar);
	const hasInset = isStep(inset, inner, innerFar) && Math.abs(inset - border) > LINE_CONTRAST;
	return Number(hasRing) + Number(hasBorder) + Number(hasInset);
}

function edgeCounts(png) {
	const midX = Math.round(png.width / 2);
	const midY = Math.round(png.height / 2);
	const span = MARGIN * SCALE * 2;
	const column = (from, step) => Array.from({ length: span }, (_, i) => luminance(png, midX, from + i * step));
	const row = (from, step) => Array.from({ length: span }, (_, i) => luminance(png, from + i * step, midY));
	return {
		top: lines(column(0, 1)),
		bottom: lines(column(png.height - 1, -1)),
		left: lines(row(0, 1)),
		right: lines(row(png.width - 1, -1))
	};
}

mkdirSync(OUT, { recursive: true });
console.log(CONTROL_NOTE);
const browser = await chromium.launch({ headless: true });
const failures = [];
for (const scheme of ['light', 'dark']) {
	const context = await browser.newContext({
		viewport: { width: 900, height: 1000 },
		deviceScaleFactor: SCALE,
		colorScheme: scheme
	});
	const page = await context.newPage();
	await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
	await page.evaluate(
		({ probes, size, margin, shippedRing }) => {
			const backdrop = document.createElement('div');
			backdrop.className = 'bg-background';
			backdrop.style.cssText = 'position:fixed;inset:0;z-index:9998';
			document.body.appendChild(backdrop);
			let top = 24;
			for (const [name, className] of Object.entries(probes)) {
				const element = document.createElement('div');
				element.id = `edge-probe-${name}`;
				element.className = className;
				element.style.cssText = `position:fixed;left:${margin * 2}px;top:${top}px;width:${size.width}px;height:${size.height}px;z-index:9999`;
				if (name === 'control') element.style.boxShadow = shippedRing;
				document.body.appendChild(element);
				top += size.height + margin * 2;
			}
		},
		{ probes: { ...PROBES, control: 'bg-card rounded-xl' }, size: SIZE, margin: MARGIN, shippedRing: SHIPPED_DARK_RING }
	);
	for (const name of [...Object.keys(PROBES), 'control']) {
		const box = await page.locator(`#edge-probe-${name}`).boundingBox();
		const clip = {
			x: box.x - MARGIN,
			y: box.y - MARGIN,
			width: box.width + MARGIN * 2,
			height: box.height + MARGIN * 2
		};
		const buffer = await page.screenshot({ clip });
		writeFileSync(resolve(OUT, `${scheme}-${name}.png`), buffer);
		const counts = edgeCounts(PNG.sync.read(buffer));
		const values = Object.values(counts);
		const control = name === 'control';
		const ok = control
			? scheme === 'light' || (counts.top === 2 && counts.left === 1 && counts.right === 1)
			: values.every((count) => count === values[0]) && values[0] <= 1;
		console.log(
			`${scheme.padEnd(5)} ${name.padEnd(10)} top=${counts.top} right=${counts.right} bottom=${counts.bottom} left=${counts.left} ${ok ? 'PASS' : 'FAIL'}`
		);
		if (!ok) failures.push(`${scheme} ${name}: ${JSON.stringify(counts)}`);
	}
	await context.close();
}
await browser.close();
console.log(`captures in ${OUT}`);
assert.deepEqual(failures, [], `edges drawn more than once or unevenly:\n${failures.join('\n')}`);
