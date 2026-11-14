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
	attachByocForwarding: vi.fn(),
	attachByocSip: vi.fn(),
	balanceRunway: vi.fn()
}));

const mounted: Record<string, unknown>[] = [];
const available = [
	{ id: 'code-1', phone_number: '+74950000001', monthly_fee_minor: 30_000, setup_fee_minor: 0 },
	{ id: 'code-2', phone_number: '+74950000002', monthly_fee_minor: 30_000, setup_fee_minor: 0 }
];

function dialog(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

function purchaseButton(): HTMLButtonElement | undefined {
	return [...document.querySelectorAll<HTMLButtonElement>('button[type="submit"]')].find((button) =>
		button.textContent?.includes(m.settings_phonerental_confirm({ amount: '300' }))
	);
}

function openWizard(initialStep: 'rental' | 'forwarding' | 'sip', onClose = vi.fn()) {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(
		mount(AddNumberWizard, {
			target,
			props: { open: true, initialStep, assistants: [], onAttached: vi.fn(), onClose },
			intro: false
		})
	);
	flushSync();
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
	vi.mocked(api.rentalNumbers).mockResolvedValue(available);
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
	it('buys the selected number after inventory refresh and keeps the wizard open until the purchase answers', async () => {
		const onClose = vi.fn();
		openWizard('rental', onClose);
		await vi.waitFor(() => expect(purchaseButton()?.disabled).toBe(false));

		dialog()!.querySelectorAll<HTMLButtonElement>('button[aria-pressed]')[1].click();
		const refresh = Promise.withResolvers<typeof available>();
		vi.mocked(api.rentalNumbers).mockReturnValueOnce(refresh.promise);
		dialog()!.querySelector<HTMLButtonElement>(`[aria-label="${m.settings_phonerental_refresh()}"]`)!.click();
		flushSync();
		dialog()!.querySelector('form')!.requestSubmit();
		expect(api.rentPhoneNumber).not.toHaveBeenCalled();
		refresh.resolve(available);
		await vi.waitFor(() => expect(purchaseButton()?.disabled).toBe(false));

		purchaseButton()!.click();
		flushSync();
		await vi.waitFor(() => expect(api.rentPhoneNumber).toHaveBeenCalledTimes(1));
		document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		[...dialog()!.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === shared.common_close())
			?.click();
		flushSync();

		expect(vi.mocked(api.rentPhoneNumber).mock.calls[0][0].body.number_code).toBe('code-2');
		expect(onClose).not.toHaveBeenCalled();
		expect(dialog()).not.toBeNull();
		expect([...dialog()!.querySelectorAll('button')].map((button) => button.getAttribute('aria-label'))).not.toContain(
			m.settings_addnumber_back()
		);
	});
});

it('withdraws the previous top-up warning while the rental quote is refreshing', async () => {
	vi.mocked(api.rentalNumbers).mockResolvedValueOnce([{ ...available[0], monthly_fee_minor: 150_000 }]);
	openWizard('rental');
	const topup = () => dialog()?.querySelector('a[href="/dashboard/settings?tab=billing"]');
	await vi.waitFor(() => expect(topup()).toBeTruthy());
	const refresh = Promise.withResolvers<typeof available>();
	vi.mocked(api.rentalNumbers).mockReturnValueOnce(refresh.promise);
	dialog()!.querySelector<HTMLButtonElement>(`[aria-label="${m.settings_phonerental_refresh()}"]`)!.click();
	flushSync();
	expect(topup()).toBeNull();
	refresh.resolve(available);
	await vi.waitFor(() => expect(purchaseButton()?.disabled).toBe(false));
	expect(topup()).toBeNull();
});

it('retries a failed forwarding region lookup in place and uses the original marketed number', async () => {
	vi.mocked(api.rentalRegions).mockRejectedValueOnce(new Error('Regions unavailable'));
	vi.mocked(api.attachByocForwarding).mockReturnValue(new Promise(() => {}));
	openWizard('forwarding');
	const form = dialog()!.querySelector('form')!;
	const marketed = form.querySelector<HTMLInputElement>('#fwdMarketedNumber')!;
	marketed.value = '9991112233';
	marketed.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	const retryButton = () =>
		[...form.querySelectorAll('button')].find((b) => b.textContent?.trim() === shared.common_retry());
	await vi.waitFor(() => expect(retryButton()).toBeDefined());
	expect(form.querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(true);
	retryButton()!.click();
	await vi.waitFor(() => expect(form.querySelector<HTMLButtonElement>('button[type=submit]')!.disabled).toBe(false));
	form.requestSubmit();
	expect(api.attachByocForwarding).toHaveBeenCalledWith(
		expect.objectContaining({
			body: expect.objectContaining({
				marketed_number: '+79991112233',
				category_name: 'def-regular',
				region_id: '77',
				number_code: 'code-1'
			})
		})
	);
});

it('connects an outbound trunk with the carrier details alone', () => {
	vi.mocked(api.attachByocSip).mockReturnValue(new Promise(() => {}));
	openWizard('sip');
	const form = dialog()!.querySelector('form')!;
	const submit = form.querySelector<HTMLButtonElement>('button[type=submit]')!;
	expect(form.querySelector('#byocAssistantId')).toBeNull();
	expect(submit.disabled).toBe(true);
	for (const [id, value] of [
		['byocPhoneNumber', '+74951234567'],
		['byocSipUri', 'sip:trunk.example.org']
	]) {
		const field = form.querySelector<HTMLInputElement>(`#${id}`)!;
		field.value = value;
		field.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		expect(submit.disabled).toBe(id === 'byocPhoneNumber');
	}
	const uri = form.querySelector<HTMLInputElement>('#byocSipUri')!;
	const transport = form.querySelector<HTMLButtonElement>('#byocSipTransport')!;
	for (const [scheme, label, locked] of [
		['sips', 'TLS', true],
		['sip', 'UDP', false],
		['sips', 'TLS', true]
	] as const) {
		uri.value = scheme + ':trunk.example.org';
		uri.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		expect(transport.textContent?.trim()).toBe(label);
		expect(transport.disabled).toBe(locked);
	}
	form.requestSubmit();
	expect(api.attachByocSip).toHaveBeenCalledWith({
		body: { phone_number: '+74951234567', sip_uri: 'sips:trunk.example.org', sip_transport: 'tls' },
		throwOnError: true
	});
});
