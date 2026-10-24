import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import CtaSection from '#lib/components/website/CtaSection.svelte';
import * as m from '#lib/i18n/messages-website.js';

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it('keeps pricing and trial destinations in one responsive action group with primary action first', () => {
	component = mount(CtaSection, {
		target: document.body,
		props: { title: m.website_cta_title(), subtitle: m.website_cta_subtitle(), primaryHref: '/pricing' }
	});
	flushSync();
	expect(document.querySelector('section')?.classList.contains('overflow-hidden')).toBe(false);

	const group = document.querySelector('[data-action-layout="adaptive"]')!;
	const links = [...group.querySelectorAll('a')];
	expect(links.map((link) => link.getAttribute('href'))).toEqual(['/pricing', '/register']);
	expect(links.map((link) => link.textContent?.trim())).toEqual([
		m.website_cta_primary(),
		m.website_pricing_alt_cta_register()
	]);
});

it('does not invent a primary action when a section has no action destination', () => {
	component = mount(CtaSection, {
		target: document.body,
		props: { title: m.website_cta_title(), subtitle: m.website_cta_subtitle() }
	});
	flushSync();
	expect(document.querySelector('[data-action-layout]')).toBeNull();
	expect(document.querySelector('a')).toBeNull();
});
