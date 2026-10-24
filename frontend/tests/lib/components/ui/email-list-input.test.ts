import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { EmailListInput } from '#lib/components/ui/email-list-input/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';

const mounted: ReturnType<typeof mount>[] = [];

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
});

it('bounds recipients without losing the draft and lets removal free a slot', () => {
	const emails = fromStore(writable(['one@example.com', 'two@example.com']));
	const component = mount(EmailListInput, {
		target: document.body,
		props: {
			get emails() {
				return emails.current;
			},
			onchange: (value) => (emails.current = value),
			maxEmails: 2,
			draft: ' three@EXAMPLE.com '
		}
	});
	mounted.push(component);
	flushSync();
	expect(component.validate()).toBe(false);
	flushSync();
	expect(document.querySelector('[role="alert"]')?.textContent).toBe(
		m.assistants_form_transcriptemaillimit({ count: 2 })
	);
	expect(document.querySelector<HTMLInputElement>('input')!.value.trim()).toBe('three@EXAMPLE.com');
	for (const chip of document.querySelectorAll('li')) expect(chip.classList.contains('rounded-full')).toBe(true);
	document.querySelector<HTMLButtonElement>('li button')!.click();
	flushSync();
	expect(component.validate()).toBe(true);
	flushSync();
	expect(emails.current).toEqual(['two@example.com', 'three@example.com']);
	expect(document.querySelector<HTMLInputElement>('input')!.value).toBe('');
	expect(document.querySelector('[role="alert"]')).toBeNull();
});

it('keeps independent errors associated with their own controls', () => {
	for (const draft of ['invalid', 'one@example.com,two@example.com']) {
		const component = mount(EmailListInput, {
			target: document.body,
			props: { emails: [], onchange: () => {}, draft }
		});
		mounted.push(component);
		flushSync();
		expect(component.validate()).toBe(false);
		flushSync();
	}
	const inputs = [...document.querySelectorAll('input')];
	const errorIds = inputs.map((input) => input.getAttribute('aria-describedby'));
	expect(new Set(errorIds).size).toBe(2);
	for (const [index, input] of inputs.entries()) {
		expect(input.getAttribute('aria-invalid')).toBe('true');
		expect(document.getElementById(errorIds[index]!)?.textContent).toBe(m.assistants_form_transcriptemailinvalid());
	}
});
