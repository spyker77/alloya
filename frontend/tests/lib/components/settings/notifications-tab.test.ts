import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { toast } from 'svelte-sonner';
import NotificationsTab from '#lib/components/settings/NotificationsTab.svelte';

const api = vi.hoisted(() => ({
	listChannelCatalog: vi.fn(),
	listMyBindings: vi.fn(),
	startEnrollment: vi.fn(),
	disableChannel: vi.fn()
}));
const push = vi.hoisted(() => ({
	loadForSettings: vi.fn(),
	enable: vi.fn(),
	current: 'unsupported',
	state: { busy: false, devices: [] }
}));
vi.mock('#lib/api/generated/index.js', async (original) => ({ ...(await original<object>()), ...api }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { state: { user: { email: 'test@example.com' } } } }));
vi.mock('#lib/stores/push.svelte.js', () => ({ push }));

let component: ReturnType<typeof mount> | undefined;
let state: string;

function binding() {
	return { id: 'telegram-binding', kind: 'telegram', status: state, destination: '', last_error: null };
}

async function settle() {
	await vi.advanceTimersByTimeAsync(0);
	flushSync();
	await tick();
}

async function show() {
	component = mount(NotificationsTab, { target: document.body });
	await settle();
}

function button(label: string) {
	const element = [...document.querySelectorAll('button')].find((node) => node.textContent?.trim() === label);
	expect(element, label).toBeTruthy();
	return element!;
}

beforeEach(() => {
	vi.useFakeTimers();
	vi.resetAllMocks();
	push.current = 'unsupported';
	state = 'pending';
	api.listChannelCatalog.mockResolvedValue({
		items: [
			{
				kind: 'telegram',
				name_i18n_key: 'notifications_channel_telegram_name',
				description_i18n_key: 'notifications_channel_telegram_description',
				enrollment: 'bot_deep_link'
			}
		]
	});
	api.listMyBindings.mockImplementation(async () => ({ items: [binding()] }));
	api.startEnrollment.mockImplementation(async () => {
		state = 'pending';
		return {
			deep_link: 'https://t.me/alloya_test_bot?start=new-token',
			bot_username: 'alloya_test_bot',
			expires_in_seconds: 900
		};
	});
	vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
});

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	vi.restoreAllMocks();
	vi.useRealTimers();
});

it('offers a fresh link after reload and expires it using authoritative server state', async () => {
	await show();
	button('Продолжить').click();
	await settle();
	expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
	state = 'expired';
	await vi.advanceTimersByTimeAsync(5000);
	await settle();
	expect(document.body.textContent).toContain('Ссылка истекла');
	expect(document.querySelector('a[href*="start="]')).toBeNull();
	button('Подключить снова').click();
	await settle();
	expect(api.startEnrollment).toHaveBeenCalledTimes(2);
	expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
});

it('surfaces failed push enrollment and keeps the enable action available for retry', async () => {
	push.current = 'off';
	state = 'error';
	push.enable.mockRejectedValueOnce(new Error('Subscription failed')).mockImplementation(async () => {
		state = 'active';
		return 'on';
	});
	api.listMyBindings.mockImplementation(async () => ({ items: [{ ...binding(), kind: 'push' }] }));
	api.listChannelCatalog.mockResolvedValue({
		items: [
			{
				kind: 'push',
				name_i18n_key: 'notifications_channel_push_name',
				description_i18n_key: 'notifications_channel_push_description',
				enrollment: 'browser'
			}
		]
	});
	const error = vi.spyOn(toast, 'error').mockImplementation(() => 'push-error');
	await show();
	document.querySelector<HTMLButtonElement>('[role=switch][aria-label="Push-уведомления на этом устройстве"]')!.click();
	await settle();
	expect(error).toHaveBeenCalledExactlyOnceWith('Не удалось начать подключение. Попробуйте ещё раз.');
	expect(document.body.textContent).toContain('Ошибка');
	document.querySelector<HTMLButtonElement>('[role=switch][aria-label="Push-уведомления на этом устройстве"]')!.click();
	await settle();
	expect(push.enable).toHaveBeenCalledTimes(2);
	expect(error).toHaveBeenCalledTimes(1);
	expect(document.body.textContent).not.toContain('Ошибка');
});

it.each([false, true])('supersedes an older channel refresh after enabling push, old first: %s', async (oldFirst) => {
	push.current = 'off';
	push.enable.mockResolvedValue('on');
	const stale = Promise.withResolvers<{ items: object[] }>();
	const fresh = Promise.withResolvers<{ items: object[] }>();
	const initial = {
		items: [binding(), { id: 'push-binding', kind: 'push', status: 'disabled', destination: '', last_error: null }]
	};
	api.listChannelCatalog.mockResolvedValue({
		items: [
			{
				kind: 'telegram',
				name_i18n_key: 'notifications_channel_telegram_name',
				description_i18n_key: 'notifications_channel_telegram_description',
				enrollment: 'bot_deep_link'
			},
			{
				kind: 'push',
				name_i18n_key: 'notifications_channel_push_name',
				description_i18n_key: 'notifications_channel_push_description',
				enrollment: 'browser'
			}
		]
	});
	api.listMyBindings
		.mockResolvedValueOnce(initial)
		.mockReturnValueOnce(stale.promise)
		.mockReturnValueOnce(fresh.promise);
	await show();
	window.dispatchEvent(new Event('focus'));
	await settle();
	document.querySelector<HTMLButtonElement>('[role=switch][aria-label="Push-уведомления на этом устройстве"]')!.click();
	await settle();
	expect(api.listMyBindings).toHaveBeenCalledTimes(3);
	if (oldFirst) {
		stale.resolve(initial);
		await settle();
	}
	fresh.resolve({
		items: [
			{ ...binding(), status: 'active' },
			{ ...initial.items[1], status: 'active' }
		]
	});
	await settle();
	expect(document.body.textContent).toContain('Активно');
	if (!oldFirst) {
		stale.resolve(initial);
		await settle();
		expect(document.body.textContent).toContain('Активно');
	}
});

it('refreshes on return, coalesces events, exposes errors and stops polling after activation', async () => {
	await show();
	api.listMyBindings.mockRejectedValueOnce(new Error('offline'));
	window.dispatchEvent(new Event('focus'));
	await settle();
	expect(document.body.textContent).toContain('Не удалось проверить подключение');
	state = 'active';
	window.dispatchEvent(new Event('focus'));
	window.dispatchEvent(new Event('online'));
	document.dispatchEvent(new Event('visibilitychange'));
	await settle();
	expect(api.listMyBindings).toHaveBeenCalledTimes(3);
	expect(document.body.textContent).toContain('Активно');
	expect(document.body.textContent).not.toContain('Не удалось проверить подключение');
	await vi.advanceTimersByTimeAsync(10000);
	expect(api.listMyBindings).toHaveBeenCalledTimes(3);
});

it.each([
	['expired', false],
	['expired', true],
	['error', false],
	['error', true]
] as const)(
	'ignores an older %s poll, including when it arrives before the fresh status: %s',
	async (verdict, oldFirst) => {
		await show();
		const oldPoll = Promise.withResolvers<{ items: ReturnType<typeof binding>[] }>();
		const freshPoll = Promise.withResolvers<{ items: ReturnType<typeof binding>[] }>();
		api.listMyBindings.mockReturnValueOnce(oldPoll.promise).mockReturnValueOnce(freshPoll.promise);
		window.dispatchEvent(new Event('focus'));
		await settle();
		button('Продолжить').click();
		await settle();
		expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
		const completeOldPoll = () => {
			if (verdict === 'error') oldPoll.reject(new Error('offline'));
			else oldPoll.resolve({ items: [{ ...binding(), status: verdict }] });
		};
		if (oldFirst) completeOldPoll();
		else freshPoll.resolve({ items: [binding()] });
		await settle();
		expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
		if (oldFirst) freshPoll.resolve({ items: [binding()] });
		else completeOldPoll();
		await settle();
		expect(document.body.textContent).toContain('Ждём подтверждения');
		expect(document.body.textContent).not.toContain('Не удалось проверить подключение');
		expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
	}
);

it('does not poll during an enrollment write and refreshes after a failed write', async () => {
	await show();
	const enrollment = Promise.withResolvers<never>();
	api.startEnrollment.mockReturnValueOnce(enrollment.promise);
	button('Продолжить').click();
	await settle();
	expect(button('Отмена').disabled).toBe(true);
	window.dispatchEvent(new Event('focus'));
	await vi.advanceTimersByTimeAsync(5000);
	expect(api.listMyBindings).toHaveBeenCalledTimes(1);
	state = 'expired';
	enrollment.reject(new Error('offline'));
	await settle();
	expect(api.listMyBindings).toHaveBeenCalledTimes(2);
	expect(document.body.textContent).toContain('Ссылка истекла');
	expect(button('Подключить снова').disabled).toBe(false);
});

it('does not restart polling when a write completes after leaving settings', async () => {
	await show();
	const enrollment = Promise.withResolvers<{ deep_link: string; bot_username: string; expires_in_seconds: number }>();
	api.startEnrollment.mockReturnValueOnce(enrollment.promise);
	button('Продолжить').click();
	await settle();
	await unmount(component!);
	component = undefined;
	enrollment.resolve({
		deep_link: 'https://t.me/alloya_test_bot?start=new-token',
		bot_username: 'alloya_test_bot',
		expires_in_seconds: 900
	});
	await settle();
	await vi.advanceTimersByTimeAsync(10000);
	expect(api.listMyBindings).toHaveBeenCalledTimes(1);
});

it('keeps a successfully renewed link usable when the following status check fails', async () => {
	state = 'expired';
	await show();
	api.listMyBindings.mockRejectedValueOnce(new Error('offline'));
	button('Подключить снова').click();
	await settle();
	expect(document.querySelector('a[href*="start=new-token"]')).not.toBeNull();
	expect(document.body.textContent).toContain('Ждём подтверждения');
	expect(document.body.textContent).toContain('Не удалось проверить подключение');
	state = 'active';
	await vi.advanceTimersByTimeAsync(5000);
	await settle();
	expect(document.body.textContent).toContain('Активно');
	expect(document.querySelector('a[href*="start="]')).toBeNull();
});

it('cannot restore a disabled connection from an older status response', async () => {
	await show();
	button('Продолжить').click();
	await settle();
	const oldPoll = Promise.withResolvers<{ items: ReturnType<typeof binding>[] }>();
	api.listMyBindings.mockReturnValueOnce(oldPoll.promise);
	window.dispatchEvent(new Event('focus'));
	await settle();
	api.disableChannel.mockImplementationOnce(async () => {
		state = 'disabled';
	});
	button('Отмена').click();
	await settle();
	expect(button('Подключить')).toBeTruthy();
	oldPoll.resolve({ items: [{ ...binding(), status: 'pending' }] });
	await settle();
	expect(button('Подключить')).toBeTruthy();
	expect(document.querySelector('a[href*="start="]')).toBeNull();
});
