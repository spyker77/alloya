import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import type { AssistantConfigSnapshot, CallResponse, MessageResponse, UserResponse } from '#lib/api/generated/index.js';
import * as api from '#lib/api/generated/index.js';
import CallDetail from '../../../../../src/routes/dashboard/calls/[id]/+page.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import * as mShared from '#lib/i18n/messages-shared.js';
import { callStatusLabel } from '#lib/i18n/lookups-dashboard.js';
import { AudioPlayerFake } from '../../../../lib/components/ui/audio-player-fake';
import { createMockUser } from '../../../../setup';

const { listeners, routeState, mockAuth } = vi.hoisted(() => ({
	listeners: new Map<string, (event: unknown) => void>(),
	mockAuth: { activeRole: 'owner', state: { user: null as UserResponse | null } },
	routeState: { value: null as { current: { params: { id: string }; url: URL; state?: App.PageState } } | null }
}));
vi.mock('$app/state', () => ({
	page: {
		get params() {
			return routeState.value!.current.params;
		},
		get url() {
			return routeState.value!.current.url;
		},
		get state() {
			return routeState.value!.current.state ?? {};
		}
	}
}));
vi.mock('wavesurfer.js', async () => ({
	default: (await import('../../../../lib/components/ui/audio-player-fake')).AudioPlayerFake
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: mockAuth }));
vi.mock('#lib/stores/websocket.svelte.js', () => ({
	liveWebSocket: {
		status: 'connected',
		on: (type: string, callback: (event: unknown) => void) => {
			listeners.set(type, callback);
			return () => listeners.delete(type);
		},
		send: vi.fn().mockReturnValue(false)
	}
}));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	getCall: vi.fn(),
	getAssistant: vi.fn(),
	getCallRecording: vi.fn(),
	getCallWhisperAvailability: vi.fn()
}));
vi.mock('svelte-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const DATE = '2026-09-10T00:00:00Z';
const config: AssistantConfigSnapshot = {
	workspace_id: 'workspace',
	assistant_id: 'sales',
	name: 'Продажи',
	raw_system_prompt: 'Исторические инструкции',
	voice: 'denis',
	recording_enabled: false
};
function message(sequence: number, content: string, kind: MessageResponse['kind'] = 'speech'): MessageResponse {
	return {
		speaker: kind === 'handoff' ? 'system' : 'assistant',
		kind,
		sequence,
		content,
		created_at: DATE,
		updated_at: DATE,
		audio_offset_ms: sequence * 1000
	};
}
function fixture(patch: Partial<CallResponse> = {}): CallResponse {
	return {
		id: 'call',
		direction: 'outgoing',
		called_number: '+79991234567',
		outgoing_number: '+79997654321',
		status: 'processing',
		call_sid: null,
		scheduled_at: null,
		started_at: DATE,
		ended_at: null,
		end_call_reason: null,
		summary: null,
		sentiment: null,
		sentiment_score: null,
		mood_curve: null,
		outcome: null,
		outcome_summary: null,
		outcome_extracted_data: null,
		recording_peaks: null,
		recording_duration: null,
		duration: 0,
		billed_cost: null,
		currency: 'RUB',
		messages: [],
		error: null,
		assistant_id: null,
		team_id: null,
		assistant_config: null,
		assistant_config_history: null,
		created_at: DATE,
		updated_at: DATE,
		transfer: null,
		latency: null,
		...patch
	};
}
let component: ReturnType<typeof CallDetail> | undefined;
let route: ReturnType<typeof writable<{ params: { id: string }; url: URL; state?: App.PageState }>>;
let target: HTMLDivElement;

function contents() {
	return [...target.querySelectorAll('[data-message-index]')].map((row) => row.textContent?.trim());
}
const scrollDescriptor = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTo');
const scrollIntoViewDescriptor = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollIntoView');
async function show(call: CallResponse) {
	vi.mocked(api.getCall).mockResolvedValue(call);
	component = mount(CallDetail, { target, props: {}, intro: false });
	flushSync();
	await vi.waitFor(() =>
		expect(
			target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]') ||
				target.querySelector('[aria-label="' + m.audioplayer_playerlabel() + '"]') ||
				target.textContent?.includes(m.calls_details_nomessages()) ||
				target.textContent?.includes(m.calls_details_contact())
		).toBeTruthy()
	);
	flushSync();
}
function emit(type: string, event: Record<string, unknown>) {
	listeners.get(type)?.({ type, call_id: 'call', timestamp: DATE, ...event });
	flushSync();
}
beforeEach(() => {
	listeners.clear();
	mockAuth.state.user = null;
	AudioPlayerFake.instances = [];
	route = writable({ params: { id: 'call' }, url: new URL('http://localhost/dashboard/calls/call') });
	routeState.value = fromStore(route);
	target = document.createElement('div');
	document.body.append(target);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	Object.defineProperty(Element.prototype, 'scrollTo', { configurable: true, value: vi.fn() });
	Object.defineProperty(Element.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
	vi.mocked(api.getAssistant).mockRejectedValue(new Error('Profile unavailable'));
	vi.mocked(api.getCallWhisperAvailability).mockResolvedValue({ available: true });
	vi.mocked(api.getCallRecording).mockResolvedValue({ url: 'https://media.example/recording.mp3' });
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	if (scrollDescriptor) Object.defineProperty(Element.prototype, 'scrollTo', scrollDescriptor);
	else Reflect.deleteProperty(Element.prototype, 'scrollTo');
	if (scrollIntoViewDescriptor) Object.defineProperty(Element.prototype, 'scrollIntoView', scrollIntoViewDescriptor);
	else Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
});

it('offers workspace choice only for multi-membership call-load failures without changing the error', async () => {
	const url = new URL('http://localhost/dashboard/calls/call?t=1000#transcript');
	route.set({ params: { id: 'call' }, url });
	for (const count of [0, 1, 2]) {
		mockAuth.state.user = createMockUser({
			memberships: Array.from({ length: count }, () => createMockUser().memberships[0])
		});
		vi.mocked(api.getCall).mockRejectedValueOnce(new Error('Звонок не найден'));
		component = mount(CallDetail, { target, props: {}, intro: false });
		await vi.waitFor(() => expect(target.textContent).toContain('Звонок не найден'));
		const recovery = [...target.querySelectorAll('a')].find(
			(link) => link.textContent?.trim() === 'Выбрать рабочее пространство'
		);
		if (count > 1) {
			expect(recovery).toBeDefined();
			const destination = new URL(recovery!.href);
			expect(destination.pathname).toBe('/login');
			expect(destination.searchParams.get('returnTo')).toBe('/dashboard/calls/call?t=1000#transcript');
		} else expect(recovery).toBeUndefined();
		await unmount(component);
		component = undefined;
	}
	await show(fixture({ status: 'completed', error: 'Ошибка во время звонка' }));
	expect(target.textContent).not.toContain('Выбрать рабочее пространство');
});

it.each([
	['dial_rejected', 'Вызов отклонён', m.calls_details_dial_rejected_hint()],
	['sip_trunk_failure', 'Сбой SIP-соединения', m.calls_details_sip_trunk_failure_hint()],
	['busy', 'Занято', null],
	['no_answer', 'Нет ответа', null]
] as const)('shows %s once with only the relevant next step', async (end_call_reason, label, hint) => {
	await show(fixture({ status: 'completed', started_at: null, end_call_reason, outcome: 'no_connection' }));
	expect(target.textContent?.split(label)).toHaveLength(2);
	expect(target.textContent).not.toContain(m.calls_details_conversation());
	expect(target.textContent).not.toContain(m.calls_status_completed());
	for (const text of [m.calls_details_dial_rejected_hint(), m.calls_details_sip_trunk_failure_hint()]) {
		expect(target.textContent?.includes(text)).toBe(text === hint);
	}
});

it('keeps the refusal visible when the final call refresh fails', async () => {
	await show(fixture({ started_at: null }));
	vi.mocked(api.getCall).mockRejectedValueOnce(new Error('Offline'));
	emit('call_ended', { data: { status: 'completed', outcome: 'no_connection', end_call_reason: 'dial_rejected' } });
	expect(target.textContent).toContain('Вызов отклонён');
	expect(target.textContent).not.toContain(m.calls_status_completed());
	expect(target.textContent).not.toContain(m.calls_details_nomessages());
});

it('uses native back only for its own list origin and keeps fallback and modified-click links', async () => {
	const back = vi.spyOn(history, 'back').mockImplementation(() => {});
	const url = new URL('http://localhost/dashboard/calls/call');
	await show(fixture({ status: 'completed' }));
	let intercepted = false;
	target.addEventListener('click', (event) => {
		intercepted = event.defaultPrevented;
		event.preventDefault();
	});
	const link = () => target.querySelector<HTMLAnchorElement>(`[aria-label="${mShared.common_goback()}"]`)!;
	for (const state of [
		{},
		{ callsListOrigin: { callId: 'other', href: '/dashboard/calls?search=test' } },
		{ callsListOrigin: { callId: 'call', href: 'https://other.example/dashboard/calls' } }
	]) {
		route.set({ params: { id: 'call' }, url, state });
		flushSync();
		expect(link().getAttribute('href')).toBe('/dashboard/calls');
		const event = new MouseEvent('click', { bubbles: true, cancelable: true });
		link().dispatchEvent(event);
		expect(intercepted).toBe(false);
		expect(back).not.toHaveBeenCalled();
	}
	const href = '/dashboard/calls?sentiment=negative&page=2&page_size=50';
	route.set({ params: { id: 'call' }, url, state: { callsListOrigin: { callId: 'call', href } } });
	flushSync();
	expect(link().getAttribute('href')).toBe(href);
	for (const init of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }]) {
		const event = new MouseEvent('click', { bubbles: true, cancelable: true, ...init });
		link().dispatchEvent(event);
		expect(intercepted).toBe(false);
		expect(back).not.toHaveBeenCalled();
	}
	const event = new MouseEvent('click', { bubbles: true, cancelable: true });
	link().dispatchEvent(event);
	expect(intercepted).toBe(true);
	expect(back).toHaveBeenCalledTimes(1);
});

it.each([
	{ duration: null, enabled: false, downloadable: false },
	{ duration: null, enabled: true, downloadable: false },
	{ duration: 0, enabled: false, downloadable: true },
	{ duration: 65, enabled: false, downloadable: true },
	{ duration: 65, enabled: true, downloadable: true }
])('offers audio download only for a saved recording: %j', async ({ duration, enabled, downloadable }) => {
	await show(
		fixture({
			status: 'completed',
			recording_duration: duration,
			assistant_config: { ...config, recording_enabled: enabled }
		})
	);
	const download = [...target.querySelectorAll('button')].find(
		(button) => button.textContent?.trim() === m.calls_details_downloadaudio()
	);
	expect(!!download).toBe(downloadable);
	if (!downloadable) expect(api.getCallRecording).not.toHaveBeenCalled();
});

it('restores a captured playback position before or after ready without autoplay', async () => {
	const recorded = fixture({ status: 'completed', recording_peaks: [0.2, 0.8], recording_duration: 65 });
	await show(recorded);
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
	const original = AudioPlayerFake.instances[0];
	original.emit('ready');
	original.seekTo(24 / 65);
	flushSync();
	const saved = component!.snapshot.capture();
	expect(saved).toEqual({ callId: 'call', position: 24 });
	await unmount(component!);
	component = undefined;
	expect(original.destroy).toHaveBeenCalled();
	for (const phase of ['before-ready', 'after-ready']) {
		AudioPlayerFake.instances = [];
		await show(recorded);
		await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
		const player = AudioPlayerFake.instances[0];
		if (phase === 'after-ready') {
			player.emit('ready');
			flushSync();
		}
		component!.snapshot.restore(saved);
		flushSync();
		if (phase === 'before-ready') {
			expect(player.seekTo).not.toHaveBeenCalled();
			player.emit('ready');
			flushSync();
		}
		expect(player.position).toBe(24);
		expect(player.playPause).not.toHaveBeenCalled();
		await unmount(component!);
		component = undefined;
	}
});

it('gives an explicit transcript deep link precedence over a saved playback position', async () => {
	route.set({ params: { id: 'call' }, url: new URL('http://localhost/dashboard/calls/call?t=1000') });
	await show(
		fixture({
			status: 'completed',
			recording_peaks: [0.2],
			recording_duration: 65,
			messages: [message(1, 'Момент поиска')]
		})
	);
	component!.snapshot.restore({ callId: 'call', position: 24 });
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
	const player = AudioPlayerFake.instances[0];
	player.emit('ready');
	flushSync();
	expect(player.position).toBe(1);
	expect(player.playPause).not.toHaveBeenCalled();
});

it('resets reused call detail and ignores a snapshot belonging to another call', async () => {
	const recorded = fixture({ status: 'completed', recording_peaks: [0.2], recording_duration: 65 });
	await show(recorded);
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
	const first = AudioPlayerFake.instances[0];
	first.emit('ready');
	first.seekTo(24 / 65);
	flushSync();
	const saved = component!.snapshot.capture();
	vi.mocked(api.getCall).mockResolvedValue({ ...recorded, id: 'next' });
	route.set({ params: { id: 'next' }, url: new URL('http://localhost/dashboard/calls/next') });
	flushSync();
	component!.snapshot.restore(saved);
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(2));
	const second = AudioPlayerFake.instances[1];
	second.emit('ready');
	flushSync();
	expect(first.destroy).toHaveBeenCalled();
	expect(second.position).toBe(0);
	expect(second.playPause).not.toHaveBeenCalled();
	expect(component!.snapshot.capture()).toEqual({ callId: 'next', position: 0 });
});

it('ignores an earlier call fetch completing after navigation to another call', async () => {
	let resolve!: (value: CallResponse) => void;
	vi.mocked(api.getCall).mockReturnValueOnce(
		new Promise((done) => {
			resolve = done;
		})
	);
	component = mount(CallDetail, { target, props: {}, intro: false });
	await vi.waitFor(() => expect(api.getCall).toHaveBeenCalled());
	const recorded = fixture({ id: 'next', status: 'completed', recording_peaks: [0.2], recording_duration: 65 });
	vi.mocked(api.getCall).mockResolvedValue(recorded);
	route.set({ params: { id: 'next' }, url: new URL('http://localhost/dashboard/calls/next') });
	flushSync();
	await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
	resolve({ ...recorded, id: 'call' });
	await new Promise((done) => setTimeout(done, 0));
	flushSync();
	expect(component!.snapshot.capture()).toEqual({ callId: 'next', position: 0 });
	expect(AudioPlayerFake.instances).toHaveLength(1);
	expect(vi.mocked(api.getCallRecording).mock.calls.map(([options]) => options?.path.call_id)).toEqual(['next']);
});

it('receives post-call analysis after initially loading a completed call and unsubscribes only on unmount', async () => {
	await show(fixture({ status: 'completed' }));
	const analyzed = fixture({
		status: 'completed',
		summary: 'Клиент согласовал встречу после звонка',
		messages: [message(0, 'Здравствуйте'), { ...message(5, 'Спасибо'), speaker: 'caller' }],
		mood_curve: [{ caller_turn_index: 0, score: 0.5 }],
		updated_at: '2026-09-10T00:00:01Z'
	});
	vi.mocked(api.getCall).mockResolvedValue(analyzed);
	emit('call_ended', { data: { status: analyzed.status, summary: analyzed.summary } });
	expect(target.textContent).toContain(analyzed.summary);
	await vi.waitFor(() => expect(api.getCall).toHaveBeenCalledTimes(2));
	flushSync();
	expect(target.textContent).toContain(analyzed.summary);
	expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).toBeNull();
	expect(target.querySelector('[role="slider"] path[fill="none"]')).not.toBeNull();
	expect(target.textContent).toContain('Оценки настроения по репликам собеседника: 1');
	expect(listeners.has('transcript_update')).toBe(true);
	await unmount(component!);
	component = undefined;
	expect(listeners.size).toBe(0);
});

it('merges a stale end refresh without rolling back a newer live correction', async () => {
	const initial = fixture({ messages: [message(4, 'Исходный ответ')] });
	await show(initial);
	let resolve!: (value: CallResponse) => void;
	vi.mocked(api.getCall).mockReturnValueOnce(new Promise((done) => (resolve = done)));
	emit('call_ended', { data: { status: 'completed' } });
	expect(api.getCall).toHaveBeenCalledTimes(2);
	emit('transcript_update', {
		message: {
			speaker: 'assistant',
			kind: 'speech',
			sequence: 4,
			message: 'Свежая правка после завершения',
			updated_at: '2026-09-10T00:00:00.123501Z',
			replaces_open_turn: true
		}
	});
	expect(contents()).toEqual(['Свежая правка после завершения']);
	resolve({
		...initial,
		status: 'completed',
		messages: [{ ...message(4, 'Устаревший ответ из REST'), updated_at: '2026-09-10T00:00:00.123500Z' }]
	});
	await new Promise((done) => setTimeout(done, 0));
	flushSync();
	expect(contents()).toEqual(['Свежая правка после завершения']);
});

it.each(['before', 'after', 'after-failure'])(
	'keeps late analysis when an older terminal refresh resolves %s the analyzed refresh',
	async (order) => {
		const terminal = fixture({ status: 'completed', updated_at: '2026-09-10T00:00:00.123400Z' });
		await show(terminal);
		let resolveOld!: (value: CallResponse) => void;
		let resolveAnalyzed!: (value: CallResponse) => void;
		let rejectAnalyzed!: (reason: Error) => void;
		vi.mocked(api.getCall)
			.mockReturnValueOnce(new Promise((done) => (resolveOld = done)))
			.mockReturnValueOnce(
				new Promise((done, reject) => {
					resolveAnalyzed = done;
					rejectAnalyzed = reject;
				})
			);
		emit('call_ended', { data: { status: 'completed' } });
		const eventSummary = 'Анализ завершён: встреча согласована';
		const analyzed = fixture({
			status: 'completed',
			summary: eventSummary + '. Дополненный итог из REST',
			updated_at: '2026-09-10T00:00:00.123500Z'
		});
		emit('call_ended', { data: { status: 'completed', summary: eventSummary } });
		expect(api.getCall).toHaveBeenCalledTimes(3);
		expect(target.textContent).toContain(eventSummary);
		let expectedSummary = eventSummary;
		const oldResponse = () => resolveOld({ ...terminal, messages: [message(0, 'Поздняя сохранённая реплика')] });
		const analyzedResponse = () => {
			if (order === 'after-failure') rejectAnalyzed(new Error('Refresh unavailable'));
			else {
				expectedSummary = analyzed.summary!;
				resolveAnalyzed(analyzed);
			}
		};
		const responses = order === 'before' ? [oldResponse, analyzedResponse] : [analyzedResponse, oldResponse];
		for (const resolve of responses) {
			resolve();
			await new Promise((done) => setTimeout(done, 0));
			flushSync();
			expect(target.textContent).toContain(expectedSummary);
		}
		expect(contents()).toEqual(['Поздняя сохранённая реплика']);
	}
);

it.each(['next', 'call'])('ignores a disposed end refresh after navigating to %s', async (destination) => {
	await show(fixture());
	let resolve!: (value: CallResponse) => void;
	vi.mocked(api.getCall).mockReturnValueOnce(new Promise((done) => (resolve = done)));
	emit('call_ended', { data: { status: 'completed' } });
	expect(api.getCall).toHaveBeenCalledTimes(2);
	for (const id of destination === 'next' ? ['next'] : ['next', 'call']) {
		vi.mocked(api.getCall).mockResolvedValue(fixture({ id, messages: [message(0, 'Текущий экран ' + id)] }));
		route.set({ params: { id }, url: new URL('http://localhost/dashboard/calls/' + id) });
		flushSync();
		await vi.waitFor(() => expect(target.textContent).toContain('Текущий экран ' + id));
	}
	resolve(
		fixture({ status: 'completed', summary: 'Чужой устаревший результат', messages: [message(0, 'Старый экран')] })
	);
	await new Promise((done) => setTimeout(done, 0));
	flushSync();
	expect(component!.snapshot.capture()).toEqual({ callId: destination, position: 0 });
	expect(contents()).toEqual(['Текущий экран ' + destination]);
	expect(target.textContent).not.toContain('Чужой устаревший результат');
	expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).not.toBeNull();
});

it.each(['completed', 'cancelled', 'rejected', 'error'] as const)(
	'does not revive a %s call from queued starts or late nonterminal snapshots',
	async (status) => {
		let resolve!: (value: CallResponse) => void;
		vi.mocked(api.getCall).mockReturnValueOnce(new Promise((done) => (resolve = done)));
		component = mount(CallDetail, { target, props: {}, intro: false });
		flushSync();
		await vi.waitFor(() => expect(api.getCall).toHaveBeenCalled());
		expect(listeners.has('call_started')).toBe(true);
		emit('call_started', { data: { messages: [] } });
		resolve(fixture({ status, summary: 'Сохранённый итог' }));
		await vi.waitFor(() => expect(target.textContent).toContain('Сохранённый итог'));
		const assertTerminal = () => {
			expect(target.textContent).toContain(callStatusLabel(status));
			expect(target.textContent).toContain('Сохранённый итог');
			expect(target.textContent).not.toContain(m.calls_details_cancelcall());
			expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).toBeNull();
		};
		assertTerminal();
		expect(listeners.has('call_started')).toBe(true);
		emit('call_started', { data: { messages: [] } });
		assertTerminal();
		for (const nonterminal of ['scheduled', 'queued', 'processing'] as const) {
			emit('call_snapshot', {
				found: true,
				call: fixture({ status: nonterminal, messages: [message(0, 'Поздняя реплика')] })
			});
			assertTerminal();
			expect(target.textContent).toContain('Поздняя реплика');
		}
	}
);

it('amends an exact earlier reply after handoff and retains distinct same-text sequences', async () => {
	await show(
		fixture({
			messages: [message(4, 'Первый ответ'), message(5, 'Поддержка', 'handoff'), message(6, 'Ответ специалиста')]
		})
	);
	const amendment = {
		speaker: 'assistant',
		kind: 'speech',
		message: 'Первый ответ…',
		sequence: 4,
		updated_at: '2026-09-10T00:00:00.000001Z',
		replaces_open_turn: true
	};
	emit('transcript_update', { message: amendment });
	emit('transcript_update', { message: amendment });
	expect(contents()).toEqual(['Первый ответ…', 'Ответ специалиста']);
	for (const sequence of [7, 8])
		emit('transcript_update', { message: { speaker: 'assistant', kind: 'speech', message: 'Да', sequence } });
	expect(contents()).toEqual(['Первый ответ…', 'Ответ специалиста', 'Да', 'Да']);
});

it.each(['2026-09-10T00:00:00.123400Z', '2026-09-10T00:00:00.123500Z', null, 'invalid'])(
	'keeps a newer REST message after replaying a queued correction with revision %s',
	async (updated_at) => {
		let resolve!: (call: CallResponse) => void;
		vi.mocked(api.getCall).mockReturnValueOnce(new Promise((done) => (resolve = done)));
		component = mount(CallDetail, { target, props: {}, intro: false });
		flushSync();
		await vi.waitFor(() => expect(api.getCall).toHaveBeenCalled());
		expect(listeners.has('transcript_update')).toBe(true);
		emit('transcript_update', {
			message: {
				speaker: 'assistant',
				kind: 'speech',
				message: 'Устаревшая правка',
				sequence: 4,
				updated_at,
				replaces_open_turn: true
			}
		});
		resolve(
			fixture({
				messages: [
					{ ...message(4, 'Свежая правка из базы'), updated_at: '2026-09-10T00:00:00.123500Z' },
					message(5, 'Поддержка', 'handoff'),
					message(6, 'Ответ специалиста')
				]
			})
		);
		await vi.waitFor(() => expect(target.querySelectorAll('[data-message-index]')).toHaveLength(2));
		expect(contents()).toEqual(['Свежая правка из базы', 'Ответ специалиста']);
	}
);

it('accepts a newer microsecond correction and retains its revision against duplicate and older replay', async () => {
	await show(fixture({ messages: [{ ...message(4, 'Ответ из базы'), updated_at: '2026-09-10T00:00:00.123400Z' }] }));
	const correction = {
		speaker: 'assistant',
		kind: 'speech',
		message: 'Свежая правка',
		sequence: 4,
		updated_at: '2026-09-10T00:00:00.123500Z',
		replaces_open_turn: true
	};
	emit('transcript_update', { message: correction });
	expect(contents()).toEqual(['Свежая правка']);
	for (const updated_at of [correction.updated_at, '2026-09-10T00:00:00.123450Z', null]) {
		emit('transcript_update', { message: { ...correction, message: 'Не должна заменить', updated_at } });
		expect(contents()).toEqual(['Свежая правка']);
	}
	for (const updated_at of ['2026-09-10T00:00:00.123400Z', correction.updated_at]) {
		emit('call_snapshot', {
			found: true,
			call: fixture({ messages: [{ ...message(4, 'Устаревший снимок'), updated_at }] })
		});
		expect(contents()).toEqual(['Свежая правка']);
	}
	emit('transcript_update', { message: { ...correction, updated_at: '2026-09-10T00:00:00.123600Z' } });
	emit('transcript_update', {
		message: {
			...correction,
			message: 'Старая правка после одинакового текста',
			updated_at: '2026-09-10T00:00:00.123550Z'
		}
	});
	expect(contents()).toEqual(['Свежая правка']);
	emit('transcript_update', { message: { ...correction, sequence: 7, message: 'Новая реплика', updated_at: null } });
	expect(contents()).toEqual(['Свежая правка', 'Новая реплика']);
});

it('renders every A → B → A historical occurrence and opens its captured configuration', async () => {
	await show(
		fixture({
			assistant_config: config,
			assistant_config_history: [
				{ assistant_id: 'sales', name: 'Продажи', config, at: DATE },
				{ assistant_id: 'tech', name: 'Поддержка', config: { ...config, name: 'Поддержка' }, at: DATE },
				{
					assistant_id: 'sales',
					name: 'Продажи',
					config: { ...config, raw_system_prompt: 'Инструкции второго посещения' },
					at: DATE
				}
			]
		})
	);
	const buttons = [...target.querySelectorAll('button')].filter((button) => button.textContent?.includes('Продажи'));
	expect(buttons).toHaveLength(2);
	buttons[1].click();
	flushSync();
	expect(document.querySelector('[role="dialog"]')?.textContent).toContain('Инструкции второго посещения');
});

it('reconciles queued → processing → completed reconnect snapshots without a call_started event', async () => {
	await show(fixture({ status: 'queued', started_at: null }));
	expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).toBeNull();
	const active = fixture({ messages: [message(0, 'Здравствуйте')] });
	emit('call_snapshot', { found: true, call: active });
	expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).not.toBeNull();
	emit('call_snapshot', { found: true, call: { ...active, status: 'completed' } });
	expect(target.querySelector('[aria-label="' + m.whisper_inputlabel() + '"]')).toBeNull();
});

it('renders structured actions and a truthful failed handover, including late live actions', async () => {
	await show(
		fixture({
			messages: [
				{ ...message(0, 'vendor stacktrace', 'internal'), speaker: 'system' },
				{ ...message(1, 'carrier technical error', 'handover_failed'), speaker: 'system' }
			]
		})
	);
	for (const [index, outcome] of [
		'read',
		'confirmed',
		'accepted',
		'declined',
		'unknown',
		'blocked',
		'readback_required'
	].entries()) {
		emit('transcript_update', {
			message: {
				speaker: 'system',
				kind: 'action',
				message: 'unused raw text',
				sequence: index + 2,
				action_outcome: {
					assistant_id: 'sales-id',
					assistant_name: 'Продажи',
					tool_name: `tool_${outcome}`,
					outcome,
					summary: `safe_${outcome}`
				},
				created_at: DATE,
				audio_offset_ms: 2000
			}
		});
		expect(target.textContent).toContain(`safe_${outcome}`);
	}
	expect(target.textContent).toContain(m.calls_handover_failed_note());
	for (const raw of ['carrier technical error', 'vendor stacktrace', 'unused raw text', 'нет ответа'])
		expect(target.textContent).not.toContain(raw);
	expect(target.querySelector('input')).not.toBeNull();
});

it('opens the exact action sequence without selecting adjacent caller words or requiring audio', async () => {
	route.set({ params: { id: 'call' }, url: new URL('http://localhost/dashboard/calls/call?sequence=7') });
	const receipt = {
		assistant_id: null,
		assistant_name: 'Продажи',
		tool_name: 'create_booking',
		outcome: 'unknown' as const,
		summary: 'Результат не подтверждён'
	};
	await show(
		fixture({
			messages: [
				{ ...message(4, 'Да'), speaker: 'caller' },
				{
					...message(5, 'unused raw result', 'action'),
					speaker: 'system',
					audio_offset_ms: null,
					action_outcome: { ...receipt, outcome: 'accepted', summary: 'Запрос принят' }
				},
				{ ...message(6, 'Нет'), speaker: 'caller' },
				{
					...message(7, 'unused raw result', 'action'),
					speaker: 'system',
					audio_offset_ms: null,
					action_outcome: receipt
				},
				{
					...message(9, 'private invalid receipt', 'action'),
					speaker: 'system',
					audio_offset_ms: null,
					action_outcome: null
				}
			]
		})
	);
	await vi.waitFor(() => expect(document.activeElement?.id).toBe('call-action-call-7'));
	const selected = target.querySelector<HTMLElement>('#call-action-call-7')!;
	expect(selected.textContent).toContain('create_booking');
	expect(selected.textContent).toContain('Результат не подтверждён');
	expect(selected.textContent).not.toContain('Нет');
	expect(selected.scrollIntoView).toHaveBeenCalled();
	const accepted = target.querySelector('#call-action-call-5')!;
	expect(accepted.textContent).toContain('Запрос принят');
	expect(accepted.textContent).not.toContain('Действие выполнено');
	expect(target.textContent).not.toContain('unused raw result');
	expect(AudioPlayerFake.instances).toHaveLength(0);
	route.update((value) => ({ ...value, url: new URL('http://localhost/dashboard/calls/call?sequence=9') }));
	await vi.waitFor(() => expect(document.activeElement?.id).toBe('call-action-call-9'));
	expect(document.activeElement?.textContent).toBe(m.calls_action_result_unavailable());
	expect(target.textContent).not.toContain('private invalid receipt');
});

it('keeps a late action attributed to its captured origin after another specialist takes over', async () => {
	await show(
		fixture({
			messages: [message(0, 'Заявка начата'), message(1, 'Поддержка', 'handoff'), message(2, 'Я специалист поддержки')]
		})
	);
	emit('transcript_update', {
		message: {
			speaker: 'system',
			kind: 'action',
			message: 'Действие выполнено',
			sequence: 3,
			action_outcome: {
				assistant_id: 'sales-id',
				assistant_name: 'Продажи до передачи',
				tool_name: 'booking',
				outcome: 'confirmed',
				summary: 'Действие выполнено'
			}
		}
	});
	const row = [...target.querySelectorAll('div')].find(
		(element) => element.classList.contains('rounded-lg') && element.textContent?.includes('booking')
	)!;
	expect(row.textContent).toContain('Продажи до передачи');
	expect(row.textContent).not.toContain('Поддержка');
});

it('places a turn published after the reply that interrupted it at its own sequence', async () => {
	await show(fixture({ messages: [message(0, 'Здравствуйте')] }));
	emit('transcript_update', {
		message: {
			speaker: 'caller',
			kind: 'speech',
			sequence: 2,
			message: 'Перебиваю вас',
			created_at: DATE,
			updated_at: DATE
		}
	});
	emit('transcript_update', {
		message: {
			speaker: 'assistant',
			kind: 'speech',
			sequence: 1,
			message: 'Ответ, который перебили',
			interrupted: true,
			created_at: DATE,
			updated_at: DATE
		}
	});
	const text = target.textContent!;
	expect(text.indexOf('Здравствуйте')).toBeLessThan(text.indexOf('Ответ, который перебили'));
	expect(text.indexOf('Ответ, который перебили')).toBeLessThan(text.indexOf('Перебиваю вас'));
});

it.each(['mouse', 'touch', 'keyboard'])(
	'seeks a %s-activated turn to its own offset even when a hidden row precedes it',
	async (input) => {
		await show(
			fixture({
				status: 'completed',
				recording_peaks: [0.2, 0.8],
				recording_duration: 65,
				ended_at: '2026-09-10T00:01:05Z',
				messages: [
					message(0, 'Первая реплика'),
					{ ...message(1, 'Внутренняя строка', 'internal'), audio_offset_ms: 3000 },
					{ ...message(2, 'Вопрос клиента'), speaker: 'caller', audio_offset_ms: 5000 }
				]
			})
		);
		await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
		const player = AudioPlayerFake.instances[0];
		player.emit('ready');
		flushSync();
		const bubble = target.querySelector<HTMLElement>('[data-message-index="1"] [role="button"]')!;
		expect(bubble.textContent).toContain('Вопрос клиента');
		const seek = vi.spyOn(player, 'seekTo');
		if (input === 'keyboard') bubble.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
		else bubble.dispatchEvent(new PointerEvent('click', { pointerType: input, bubbles: true }));
		flushSync();
		expect(player.position).toBe(5);
		expect(seek).toHaveBeenCalledOnce();
	}
);

it('keeps the recording mood axis and handoff boundary through lazy load, playback and failure', async () => {
	for (const [navigation, operator] of [
		['snapshot', false],
		['link', false],
		['link', true]
	] as const) {
		if (navigation === 'link')
			route.set({ params: { id: 'call' }, url: new URL('http://localhost/dashboard/calls/call?t=13000') });
		await show(
			fixture({
				status: 'completed',
				recording_duration: 65,
				transfer: { at_ms: 39000, operator_seconds: 26 },
				mood_curve: [
					{ caller_turn_index: 0, score: -0.5 },
					{ caller_turn_index: 1, score: 0.5 }
				],
				messages: [
					message(0, 'Здравствуйте'),
					{ ...message(13, 'Вопрос'), speaker: 'caller' },
					message(20, 'Ответ'),
					{ ...message(26, 'Спасибо'), speaker: 'caller' },
					...(operator ? [{ ...message(39, 'Человек отвечает'), speaker: 'operator' as const }] : [])
				]
			})
		);
		const legendLabels = Array.from(target.querySelectorAll('span'), (label) => label.textContent.trim());
		expect(legendLabels.includes(m.calls_speaker_operator())).toBe(operator);
		if (navigation === 'snapshot') component!.snapshot.restore({ callId: 'call', position: 24 });
		const slider = target.querySelector<HTMLElement>('[role="slider"]')!;
		const path = () => slider.querySelector('path[fill="none"]')?.getAttribute('d');
		const expectedPath = `M 0,28 L 80,28 C 120,28 120,12 160,12 L ${operator ? 400 : 240},12`;
		const afterHandoff = operator ? expect.stringContaining('Человек отвечает') : null;
		expect(path()).toBe(expectedPath);
		expect(AudioPlayerFake.instances).toHaveLength(0);
		slider.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
		flushSync();
		expect(slider.getAttribute('aria-valuenow')).toBe('100');
		expect(target.querySelector('[data-active-message="true"]')?.textContent ?? null).toEqual(afterHandoff);
		target.querySelector<HTMLButtonElement>(`button[aria-label="${m.audioplayer_loadaudio()}"]`)!.click();
		await vi.waitFor(() => expect(AudioPlayerFake.instances).toHaveLength(1));
		const player = AudioPlayerFake.instances[0];
		player.emit('ready');
		flushSync();
		expect(player.position).toBe(65);
		expect(target.querySelector('[data-active-message="true"]')?.textContent ?? null).toEqual(afterHandoff);
		expect(path()).toBe(expectedPath);
		player.seekTo(0.2);
		flushSync();
		expect(slider.getAttribute('aria-valuenow')).toBe('20');
		expect(target.querySelector('[data-active-message="true"]')?.textContent).toContain('Вопрос');
		player.seekTo(0.6);
		flushSync();
		expect(target.querySelector('[data-active-message="true"]')?.textContent ?? null).toEqual(afterHandoff);
		player.emit('error');
		flushSync();
		expect(path()).toBe(expectedPath);
		await unmount(component!);
		component = undefined;
		target.replaceChildren();
		AudioPlayerFake.instances = [];
	}
});
