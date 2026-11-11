import { expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import ComplianceTab from '#lib/components/settings/ComplianceTab.svelte';
import type { ErasureResponse } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';

const search = vi.hoisted(() => vi.fn());
const erase = vi.hoisted(() => vi.fn());
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<object>()),
	exportDataByPhone: search,
	eraseDataByPhone: erase
}));

it('keeps a repeated search visible and associates late results with the requested phone', async () => {
	const target = document.createElement('div');
	document.body.append(target);
	const component = mount(ComplianceTab, { target });
	try {
		const phone = target.querySelector<HTMLInputElement>('input[type=tel]')!;
		const button = [...target.querySelectorAll('button')].find((node) => node.textContent?.trim() === 'Поиск')!;
		function enter(number: string) {
			phone.value = number;
			phone.dispatchEvent(new Event('input', { bubbles: true }));
			flushSync();
		}
		const result = { phone_number: '+79991112233', total_calls: 2, calls: [] };
		const repeat = Promise.withResolvers<typeof result>();
		search.mockResolvedValueOnce(result).mockReturnValueOnce(repeat.promise);
		enter('9991112233');
		expect(button.disabled).toBe(false);
		button.click();
		await vi.waitFor(() => expect(target.textContent).toContain(result.phone_number));
		expect(search).toHaveBeenCalledWith(expect.objectContaining({ query: { phone_number: result.phone_number } }));
		button.click();
		flushSync();
		expect(target.textContent).toContain(result.phone_number);
		enter('9991112244');
		expect(target.textContent).not.toContain(result.phone_number);
		repeat.resolve(result);
		await vi.waitFor(() => expect(button.disabled).toBe(false));
		expect(target.textContent).not.toContain(result.phone_number);
	} finally {
		await unmount(component);
		target.remove();
	}
});

it.each([m.settings_compliance_search(), m.settings_compliance_exportbutton()])(
	'serializes erasure with the pending %s read for the same phone',
	async (label) => {
		const target = document.createElement('div');
		document.body.append(target);
		const component = mount(ComplianceTab, { target });
		const phone = '+79991112233';
		const read = Promise.withResolvers<{ phone_number: string; total_calls: number; calls: never[] }>();
		const write = Promise.withResolvers<ErasureResponse>();
		search.mockReturnValueOnce(read.promise);
		erase.mockReturnValueOnce(write.promise);
		const button = (text: string) =>
			[...document.querySelectorAll('button')].find((el) => el.textContent?.trim() === text)!;
		function enter(input: HTMLInputElement) {
			input.value = phone;
			input.dispatchEvent(new Event('input', { bubbles: true }));
			flushSync();
		}
		try {
			enter(target.querySelector<HTMLInputElement>('input[type=tel]')!);
			button(label).click();
			flushSync();
			const eraseButton = button(m.settings_compliance_erasebutton());
			expect(eraseButton.disabled).toBe(true);
			read.resolve({ phone_number: phone, total_calls: 0, calls: [] });
			await vi.waitFor(() => expect(eraseButton.disabled).toBe(false));
			eraseButton.click();
			flushSync();
			enter(document.querySelector<HTMLInputElement>('[role=dialog] input')!);
			button(m.settings_compliance_confirmerase()).click();
			flushSync();
			expect(erase).toHaveBeenCalledWith(expect.objectContaining({ body: { phone_number: phone } }));
			expect(button(m.settings_compliance_search()).disabled).toBe(true);
			expect(button(m.settings_compliance_exportbutton()).disabled).toBe(true);
			write.resolve({
				phone_number: phone,
				calls_deleted: 0,
				recordings_deleted: 0,
				recordings_deferred: 0,
				campaigns_scrubbed: 0
			});
			await vi.waitFor(() => expect(target.textContent).toContain(m.settings_compliance_eraseresult()));
			expect(target.textContent).not.toContain(m.settings_compliance_searchresult({ count: 0, phone }));
			expect(button(label).disabled).toBe(false);
		} finally {
			await unmount(component);
			target.remove();
			search.mockReset();
			erase.mockReset();
		}
	}
);
