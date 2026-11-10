import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import RolePage from '../../../../../src/routes/(website)/assistants/[role]/+page.svelte';
import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
import { websiteRoleMessages } from '#lib/i18n/lookups-website.js';
import * as shared from '#lib/i18n/messages-shared.js';
import * as m from '#lib/i18n/messages-website.js';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/assistants/support') } }));

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it.each(ASSISTANT_ROLES)('$slug leads with its benefit while preserving search metadata and trial actions', (role) => {
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(RolePage, { target, props: { data: { role } } });
	flushSync();

	const messages = websiteRoleMessages(role.i18nKey);
	const title = `${messages.metaTitle()} · ${shared.meta_titlesuffix()}`;
	expect(messages.metaTitle()).not.toBe(messages.name());
	expect(document.title).toBe(title);
	expect(target.querySelector('h1')?.textContent).toBe(messages.aboutTitle());
	const actions = target.querySelector('[data-action-layout="adaptive"]')!;
	const links = [...actions.querySelectorAll('a')];
	expect(links.map((link) => link.getAttribute('href'))).toEqual(['/register', '/pricing']);
	expect(links.map((link) => link.textContent?.trim())).toEqual([
		m.website_pricing_alt_cta_register(),
		m.website_cta_primary()
	]);
	for (const selector of ['meta[property="og:title"]', 'meta[name="twitter:title"]']) {
		expect(document.querySelector(selector)?.getAttribute('content')).toBe(title);
	}
	for (const selector of [
		'meta[name="description"]',
		'meta[property="og:description"]',
		'meta[name="twitter:description"]'
	]) {
		expect(document.querySelector(selector)?.getAttribute('content')).toBe(messages.metaDescription());
	}
});
