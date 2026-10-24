import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import FounderCard from '#lib/components/website/FounderCard.svelte';
import * as m from '#lib/i18n/messages-website.js';

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it('keeps a named, keyboard-focusable contact link through the shared icon button', () => {
	component = mount(FounderCard, {
		target: document.body,
		props: {
			name: m.website_about_founder2_name(),
			role: m.website_about_founder2_role(),
			bio: m.website_about_founder2_bio(),
			initials: 'ES',
			telegram: 'https://t.me/example'
		}
	});
	flushSync();

	expect(document.querySelector('h2')?.textContent).toBe(m.website_about_founder2_name());
	const link = document.querySelector('a')!;
	expect(link.getAttribute('href')).toBe('https://t.me/example');
	expect(link.getAttribute('aria-label')).toBe(m.website_foundertelegram({ name: m.website_about_founder2_name() }));
	expect(link.getAttribute('rel')).toBe('noopener noreferrer');
	expect(link.classList.contains('h-11')).toBe(true);
	expect(link.classList.contains('w-11')).toBe(true);
	link.focus();
	expect(document.activeElement).toBe(link);
});

it('does not show a contact control when no contact was supplied', () => {
	component = mount(FounderCard, {
		target: document.body,
		props: {
			name: m.website_about_founder2_name(),
			role: m.website_about_founder2_role(),
			bio: m.website_about_founder2_bio(),
			initials: 'ES'
		}
	});
	flushSync();
	expect(document.querySelector('a')).toBeNull();
});
