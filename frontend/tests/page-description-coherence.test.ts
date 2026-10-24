import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { PageHeader } from '#lib/components/ui/page-header/index.js';

let component: ReturnType<typeof mount> | undefined;
afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it.each([undefined, 'Профиль ассистента на момент звонка.'])(
	'keeps descriptions optional and renders useful context when supplied',
	(description) => {
		component = mount(PageHeader, { target: document.body, props: { title: 'Ассистент', description } });
		flushSync();
		expect(document.querySelector('h1')?.textContent).toBe('Ассистент');
		if (description) expect(document.querySelector('p')?.textContent).toBe(description);
		else expect(document.querySelector('p')).toBeNull();
	}
);
