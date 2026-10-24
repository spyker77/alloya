import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import * as api from '#lib/api/generated/index.js';
import AddNumberWizard from '#lib/components/phone-numbers/AddNumberWizard.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as shared from '#lib/i18n/messages-shared.js';

vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	rentalCatalog: vi.fn(),
	rentalRegions: vi.fn(),
	rentalNumbers: vi.fn(),
	rentPhoneNumber: vi.fn(),
	balanceRunway: vi.fn()
}));

const mounted: Record<string, unknown>[] = [];

function dialog(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

function purchaseButton(): HTMLButtonElement | undefined {
	return [...document.querySelectorAll<HTMLButtonElement>('button[type="submit"]')].find((button) =>
		button.textContent?.includes(m.settings_phonerental_confirm({ amount: '300' }))
	);
}

beforeEach(() => {
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	vi.mocked(api.rentalCatalog).mockResolvedValue({
		country_code: 'RU',
		categories: [
			{
				name: 'def-regular',
				title: 'DEF REGULAR',
				monthly_fee_minor: 30_000,
				setup_fee_minor: 0,
				requires_regulation: false
			}
		]
	} as never);
	vi.mocked(api.rentalRegions).mockResolvedValue([
		{ region_id: '77', name: 'Москва', monthly_fee_minor: 30_000, setup_fee_minor: 0 }
	] as never);
	vi.mocked(api.rentalNumbers).mockResolvedValue([
		{ id: 'code-1', phone_number: '+74950000001', monthly_fee_minor: 30_000, setup_fee_minor: 0 }
	] as never);
	vi.mocked(api.balanceRunway).mockResolvedValue({
		balance_minor: 100_000,
		monthly_burn_minor: 0,
		months_remaining: null,
		days_remaining: null
	} as never);
	vi.mocked(api.rentPhoneNumber).mockReturnValue(new Promise(() => {}) as never);
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

describe('a number purchase in flight', () => {
	it('keeps the wizard open until the purchase answers, so a retry cannot buy a second number', async () => {
		const onClose = vi.fn();
		const target = document.createElement('div');
		document.body.append(target);
		mounted.push(
			mount(AddNumberWizard, {
				target,
				props: { open: true, initialStep: 'rental', assistants: [], onAttached: vi.fn(), onClose },
				intro: false
			})
		);
		flushSync();
		await vi.waitFor(() => expect(purchaseButton()?.disabled).toBe(false));

		purchaseButton()!.click();
		flushSync();
		await vi.waitFor(() => expect(api.rentPhoneNumber).toHaveBeenCalledTimes(1));
		document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		[...dialog()!.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === shared.common_close())
			?.click();
		flushSync();

		expect(onClose).not.toHaveBeenCalled();
		expect(dialog()).not.toBeNull();
		expect([...dialog()!.querySelectorAll('button')].map((button) => button.getAttribute('aria-label'))).not.toContain(
			m.settings_addnumber_back()
		);
	});
});
