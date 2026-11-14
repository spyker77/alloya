import { afterEach, expect, it, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { toast } from 'svelte-sonner';
import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';
import { CONTACTS } from '#lib/identity.js';
import { METRIKA_ID } from '#lib/utils/metrika.js';
import * as m from '#lib/i18n/messages-website.js';
import * as shared from '#lib/i18n/messages-shared.js';

let component: ReturnType<typeof mount> | undefined;

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.innerHTML = '';
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	delete (window as Window & { ym?: unknown }).ym;
});

it('offers an inbound call and copies the same number without collecting or sending a destination', async () => {
	const writeText = vi.fn().mockResolvedValue(undefined);
	writeText.mockRejectedValueOnce(new Error('Clipboard unavailable'));
	const error = vi.spyOn(toast, 'error').mockImplementation(() => 'copy-error');
	vi.stubGlobal('navigator', { clipboard: { writeText } });
	const ym = vi.fn();
	(window as Window & { ym?: unknown }).ym = ym;
	const request = vi.fn();
	vi.stubGlobal('fetch', request);
	component = mount(LiveDemoCall, { target: document.body });
	await tick();
	const call = document.querySelector('a')!;
	expect(call.getAttribute('href')).toBe(`tel:${CONTACTS.DEMO_PHONE}`);
	expect(call.textContent?.trim()).toBe(m.website_demo_phone_label());
	expect(document.body.textContent).toContain('+7 901 129-71-61');
	expect(call.getAttribute('aria-label')).toContain(m.website_demo_phone_label());
	expect(document.querySelector('input, form')).toBeNull();
	const copy = document.querySelector<HTMLButtonElement>('button')!;
	const copyLabel = `${m.website_demo_copy_number()}: +7 901 129-71-61`;
	expect(copy.getAttribute('aria-label')).toBe(copyLabel);
	expect(copy.textContent).toContain('+7 901 129-71-61');
	expect(copy.querySelector('svg')).toBeNull();
	copy.click();
	await tick();
	await tick();
	expect(error).toHaveBeenCalledExactlyOnceWith(shared.errors_copy_failed());
	expect(copy.getAttribute('aria-label')).toBe(copyLabel);
	expect(document.querySelector('[role="status"]')?.textContent).toBe('');
	copy.click();
	await tick();
	await tick();
	expect(writeText.mock.calls).toEqual([[CONTACTS.DEMO_PHONE], [CONTACTS.DEMO_PHONE]]);
	expect(copy.getAttribute('aria-label')).toBe(copyLabel);
	expect(copy.textContent?.trim()).toBe('+7 901 129-71-61');
	expect(copy.querySelector('svg')).not.toBeNull();
	expect(document.querySelector('[role="status"]')?.textContent).toBe(shared.common_copied());
	expect(request).not.toHaveBeenCalled();
	expect(ym).not.toHaveBeenCalled();
	document.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	copy.focus();
	await tick();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	copy.blur();
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }));
	copy.focus();
	await tick();
	await vi.waitFor(() =>
		expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe(shared.common_copied())
	);
});

it('tracks only telephone-link intent without claiming an accepted request or conversation', async () => {
	const ym = vi.fn();
	(window as Window & { ym?: unknown }).ym = ym;
	component = mount(LiveDemoCall, { target: document.body });
	await tick();
	expect(ym).not.toHaveBeenCalled();
	const call = document.querySelector('a')!;
	call.addEventListener('click', (event) => event.preventDefault());
	call.click();
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_phone_click']]);
	ym.mockImplementation(() => {
		throw new Error('Tracker unavailable');
	});
	expect(() => call.click()).not.toThrow();
	expect(call.getAttribute('href')).toBe(`tel:${CONTACTS.DEMO_PHONE}`);
});
