import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import * as api from '#lib/api/generated/index.js';
import type { LiveWhisperResponse } from '#lib/api/generated/index.js';
import WhisperComposer from '#lib/components/calls/whisper-composer.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';

const { permission, listeners } = vi.hoisted(() => ({
	permission: { role: 'owner' as string | null },
	listeners: new Map<string, (event: unknown) => void>()
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({
	auth: {
		get activeRole() {
			return permission.role;
		}
	}
}));
vi.mock('#lib/stores/websocket.svelte.js', () => ({
	liveWebSocket: {
		on: (type: string, callback: (event: unknown) => void) => {
			listeners.set(type, callback);
			return () => listeners.delete(type);
		}
	}
}));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	sendWhisper: vi.fn(),
	getCallWhisperAvailability: vi.fn()
}));
vi.mock('svelte-sonner', () => ({ toast: { error: vi.fn() } }));
let component: ReturnType<typeof mount> | undefined;
let target: HTMLDivElement;
let callId: ReturnType<typeof writable<string | null>>;

async function show(available = true) {
	vi.mocked(api.getCallWhisperAvailability).mockResolvedValue({ available });
	callId = writable<string | null>('call-a');
	const current = fromStore(callId);
	component = mount(WhisperComposer, {
		target,
		props: {
			get callId() {
				return current.current;
			}
		},
		intro: false
	});
	flushSync();
	if (permission.role === 'owner' || permission.role === 'admin')
		await vi.waitFor(() => expect(target.textContent).not.toContain(m.whisper_checking()));
}
function input(text: string) {
	const field = target.querySelector('input')!;
	field.value = text;
	field.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	return field;
}
function button(label: string) {
	return [...target.querySelectorAll('button')].find(
		(button) => button.getAttribute('aria-label') === label || button.textContent?.trim() === label
	)!;
}
beforeEach(() => {
	vi.clearAllMocks();
	listeners.clear();
	permission.role = 'owner';
	target = document.createElement('div');
	document.body.append(target);
	vi.mocked(api.sendWhisper).mockImplementation(async (options) => ({
		request_id: options!.body!.request_id,
		status: 'delivered'
	}));
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
});

it('preserves an unrelated draft when a preset is delivered, and clears only a delivered draft', async () => {
	await show();
	input('Мой черновик');
	button(m.whisper_presets_concise()).click();
	await vi.waitFor(() => expect(target.textContent).toContain(m.whisper_delivered()));
	expect(target.querySelector('input')?.value).toBe('Мой черновик');
	button(m.whisper_send()).click();
	await vi.waitFor(() => expect(target.querySelector('input')?.value).toBe(''));
	expect(api.sendWhisper).toHaveBeenCalledTimes(2);
});

it('keeps drafts scoped to a call while an older delivery completes', async () => {
	let complete!: (response: LiveWhisperResponse) => void;
	vi.mocked(api.sendWhisper).mockReturnValue(
		new Promise((resolve) => {
			complete = resolve;
		})
	);
	await show();
	input('Подсказка для первого звонка');
	button(m.whisper_send()).click();
	flushSync();
	callId.set('call-b');
	flushSync();
	expect(target.querySelector('input')?.value).toBe('');
	input('Черновик второго звонка');
	complete({ request_id: vi.mocked(api.sendWhisper).mock.calls[0][0]!.body!.request_id, status: 'delivered' });
	await vi.waitFor(() => expect(button(m.whisper_send()).disabled).toBe(false));
	expect(target.querySelector('input')?.value).toBe('Черновик второго звонка');
	callId.set('call-a');
	flushSync();
	expect(target.querySelector('input')?.value).toBe('');
	callId.set('call-b');
	flushSync();
	expect(target.querySelector('input')?.value).toBe('Черновик второго звонка');
});

it('retains failed or unknown delivery drafts and reuses the request identity on uncertain retry', async () => {
	await show();
	for (const status of ['failed', 'timeout', 'transport', 'wrong-id'] as const) {
		vi.mocked(api.sendWhisper).mockImplementation(async (options) => {
			if (status === 'transport') throw new Error('Не доставлено');
			return {
				request_id: status === 'wrong-id' ? 'other-request' : options!.body!.request_id,
				status: status === 'wrong-id' ? 'delivered' : status
			};
		});
		input('Не терять');
		button(m.whisper_send()).click();
		flushSync();
		await vi.waitFor(() => expect(button(m.whisper_send()).disabled).toBe(false));
		expect(target.querySelector('input')?.value).toBe('Не терять');
		expect(target.textContent).not.toContain(m.whisper_delivered());
	}
	expect(api.sendWhisper).toHaveBeenCalledTimes(4);
	expect(new Set(vi.mocked(api.sendWhisper).mock.calls.map(([options]) => options!.body!.request_id)).size).toBe(1);
	vi.mocked(api.sendWhisper).mockClear();
	const field = input('а'.repeat(501));
	expect(field.maxLength).toBe(500);
	field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
	flushSync();
	expect(api.sendWhisper).not.toHaveBeenCalled();
});

it('gates roles, missing call and unavailable owner; presets expose coarse-pointer targets', async () => {
	for (const role of ['owner', 'admin', 'member', 'viewer', null]) {
		permission.role = role;
		await show();
		expect(Boolean(target.querySelector('input'))).toBe(role === 'owner' || role === 'admin');
		await unmount(component!);
		component = undefined;
		target.replaceChildren();
	}
	permission.role = 'owner';
	await show(false);
	expect([...target.querySelectorAll('button')].every((button) => button.disabled)).toBe(true);
	listeners.get('whisper_availability')?.({ call_id: 'call-a', available: true });
	flushSync();
	expect(button(m.whisper_presets_concise()).disabled).toBe(false);
	expect(button(m.whisper_presets_concise()).classList.contains('pointer-coarse:min-h-11')).toBe(true);
	callId.set(null);
	flushSync();
	expect([...target.querySelectorAll('button')].every((button) => button.disabled)).toBe(true);
});

it('a late availability probe cannot undo a newer owner event', async () => {
	await show();
	let complete!: (result: { available: boolean }) => void;
	vi.mocked(api.getCallWhisperAvailability).mockReturnValue(
		new Promise((resolve) => {
			complete = resolve;
		})
	);
	listeners.get('reconnected')?.({});
	listeners.get('whisper_availability')?.({ call_id: 'call-a', available: false });
	complete({ available: true });
	await Promise.resolve();
	flushSync();
	expect(button(m.whisper_presets_concise()).disabled).toBe(true);
	expect(api.getCallWhisperAvailability).toHaveBeenCalledTimes(2);
});
