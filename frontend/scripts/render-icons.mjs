import { chromium } from 'playwright';
import { readFileSync, writeFileSync } from 'node:fs';

const svg = readFileSync(new URL('../static/favicon.svg', import.meta.url), 'utf8');
const browser = await chromium.launch();
const page = await browser.newPage();
const render = async (size, pad, fill, out) => {
	await page.setViewportSize({ width: size, height: size });
	const inner = Math.round(size * (1 - 2 * pad));
	await page.setContent(
		`<body style="margin:0;background:${fill};width:${size}px;height:${size}px;display:grid;place-items:center">
			<div style="width:${inner}px;height:${inner}px">${svg.replace('<svg', '<svg width="100%" height="100%"')}</div>
		</body>`
	);
	writeFileSync(
		new URL(`../static/${out}`, import.meta.url),
		await page.screenshot({ omitBackground: fill === 'transparent' })
	);
};
await render(192, 0, 'transparent', 'icon-192.png');
await render(512, 0, 'transparent', 'icon-512.png');
await render(192, 0.2, '#f9f8f9', 'icon-192-maskable.png');
await render(512, 0.2, '#f9f8f9', 'icon-512-maskable.png');
await browser.close();
