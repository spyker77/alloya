import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import Technology from '../../../../src/routes/(website)/technology/+page.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/technology') } }));

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it('qualifies September measurements as a previous runtime and excludes them from current metadata claims', () => {
	component = mount(Technology, { target: document.body });
	flushSync();
	const benchmark = [...document.querySelectorAll('section')].find((section) => section.textContent?.includes('546'));
	expect(benchmark).toBeDefined();
	expect(benchmark!.textContent).toContain('предыдущей версии');
	expect(benchmark!.textContent).toContain('не описывают скорость и качество текущей версии');
	expect(benchmark!.textContent).toContain('26 сентября 2026');
	expect(benchmark!.textContent).toContain('0,7');
	expect(benchmark!.textContent).toContain('1,2');
	for (const selector of [
		'meta[name="description"]',
		'meta[property="og:description"]',
		'meta[name="twitter:description"]'
	]) {
		const description = document.head.querySelector(selector)?.getAttribute('content');
		expect(description).toBeTruthy();
		expect(description).not.toMatch(/0,7|1,2|реже отвечает|раньше/);
	}
});
