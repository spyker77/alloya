import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import PageHero from '#lib/components/website/PageHero.svelte';

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it.each(['description', 'aside'] as const)(
	'uses the explicit %s treatment without changing the hero text',
	(subtitleVariant) => {
		const title = 'Наймите ИИ-сотрудника.';
		const subtitle = '*без собеседований';
		component = mount(PageHero, {
			target: document.body,
			props: { title, subtitle, subtitleVariant }
		});
		flushSync();

		expect(document.querySelectorAll('h1')).toHaveLength(1);
		expect(document.querySelector('h1')?.textContent?.trim()).toBe(title);
		expect(document.querySelector('section')?.getAttribute('aria-label')).toBe(title);
		const line = document.querySelector('p')!;
		expect(line.textContent?.trim()).toBe(subtitle);
		expect(line.classList.contains('italic')).toBe(subtitleVariant === 'aside');
		expect(line.classList.contains('font-serif')).toBe(subtitleVariant === 'aside');
		expect(line.classList.contains('text-muted-foreground')).toBe(subtitleVariant === 'description');
	}
);

it('keeps existing heroes ordinary by default and reserves no subtitle space when empty', async () => {
	component = mount(PageHero, {
		target: document.body,
		props: { title: 'Title', subtitle: 'Description' }
	});
	flushSync();
	expect(document.querySelector('p')?.classList.contains('italic')).toBe(false);
	await unmount(component);
	component = mount(PageHero, {
		target: document.body,
		props: { title: 'Title', subtitle: '' }
	});
	flushSync();
	expect(document.querySelector('p')).toBeNull();
});
