import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
import { openSocket } from '$lib/utils/socket';
import { getToken, setToken } from '$lib/api/session';
import * as m from '$lib/i18n/messages-website';
import * as shared from '$lib/i18n/messages-shared';
import { WS_CLOSE_AUTH_FAILED, WS_CLOSE_NOT_FOUND, LIVE_STREAM_UNAVAILABLE_CODE } from '$lib/constants';

vi.mock('$lib/utils/socket', async (original) => ({
	...(await original<typeof import('$lib/utils/socket')>()),
	openSocket: vi.fn()
}));
vi.mock('$lib/utils/metrika', () => ({ reachGoal: vi.fn(), MetrikaGoal: { DemoCall: 'demo' } }));
vi.mock('$lib/stores/demo-call-orb.svelte', () => ({ demoCallOrb: { start: vi.fn(), stop: vi.fn(), speak: vi.fn() } }));
vi.mock('$lib/motion', async (original) => ({
	...(await original<typeof import('$lib/motion')>()),
	prefersReducedMotion: { current: true }
}));

const CALL_ID = '1c36c54d-3870-4870-ab83-cda7d3d3fe5b';
const EARLY = '2026-09-10T10:00:00.000001Z';
const CURRENT = '2026-09-10T10:00:00.000002Z';
const LATER = '2026-09-10T10:00:00.000003Z';
let component: ReturnType<typeof mount> | null;
let sockets: WebSocket[];

async function settle() {
	flushSync();
	await tick();
	flushSync();
}

function message(sequence: number, text: string, updated_at = CURRENT) {
	return { speaker: sequence === 0 ? 'caller' : 'assistant', kind: 'speech', sequence, message: text, updated_at };
}

async function emit(frame: Record<string, unknown>, socket = sockets.at(-1)!) {
	socket.onmessage?.call(socket, { data: JSON.stringify({ call_id: CALL_ID, ...frame }) } as MessageEvent);
	await settle();
}

async function snapshot(status: string, messages: ReturnType<typeof message>[], summary: string | null = null) {
	await emit({ type: 'call_snapshot', found: true, call: { status, messages, summary } });
}

beforeEach(async () => {
	sockets = [];
	vi.mocked(openSocket).mockImplementation(() => {
		const socket = { readyState: WebSocket.OPEN, close: vi.fn() } as unknown as WebSocket;
		sockets.push(socket);
		return socket;
	});
	vi.stubGlobal(
		'fetch',
		vi.fn().mockImplementation(async () => new Response(JSON.stringify({ call_id: CALL_ID, ws_token: 'demo-token' })))
	);
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(LiveDemoCall, { target, intro: false });
	await settle();
});

async function submitDemo() {
	const phone = document.querySelector<HTMLInputElement>('input[type="tel"]')!;
	phone.value = '+79001234567';
	phone.dispatchEvent(new Event('input', { bubbles: true }));
	await settle();
	document.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await vi.waitFor(() => expect(fetch).toHaveBeenCalled(), { timeout: 5000 });
	await settle();
}

async function startDemo() {
	await submitDemo();
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledOnce(), { timeout: 5000 });
	await settle();
}

async function dismissDemo() {
	const close = Array.from(document.querySelectorAll('button')).find(
		(button) => button.textContent?.trim() === shared.common_close()
	)!;
	close.click();
	await settle();
}

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	setToken(null);
});

it('restores ended history atomically in canonical order with current summary', async () => {
	await startDemo();
	await snapshot('completed', [message(3, 'Ответ'), message(0, 'Вопрос')], 'Готовый итог');
	const text = document.body.textContent!;
	expect(text).toContain(m.website_testcall_callended());
	expect(text.indexOf('Вопрос')).toBeLessThan(text.indexOf('Ответ'));
	expect(text).toContain('Готовый итог');
	expect(sockets[0].close).not.toHaveBeenCalled();
});

it('keeps terminal-without-analysis subscribed and applies the later final result', async () => {
	await startDemo();
	await snapshot('completed', [message(0, 'Вопрос')]);
	expect(document.body.textContent).toContain(m.website_testcall_callended());
	expect(sockets[0].close).not.toHaveBeenCalled();
	await emit({ type: 'call_ended', data: { status: 'completed', summary: 'Поздний итог' } });
	expect(document.body.textContent).toContain('Поздний итог');
	expect(sockets[0].close).toHaveBeenCalledOnce();
});

it('drops queued duplicates and older revisions but accepts a later correction to an earlier sequence', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Исправленный вопрос'), message(3, 'Ответ специалиста')]);
	await emit({ type: 'transcript_update', message: message(0, 'Исправленный вопрос') });
	await emit({ type: 'transcript_update', message: message(0, 'Старый вопрос', EARLY) });
	expect(document.body.textContent).toContain('Исправленный вопрос');
	expect(document.body.textContent).not.toContain('Старый вопрос');
	await emit({ type: 'transcript_update', message: message(0, 'Последнее уточнение', LATER) });
	const text = document.body.textContent!;
	expect(text.match(/Последнее уточнение/g)).toHaveLength(1);
	expect(text.match(/Ответ специалиста/g)).toHaveLength(1);
	expect(text.indexOf('Последнее уточнение')).toBeLessThan(text.indexOf('Ответ специалиста'));
});

it('excludes system, non-speech and other-call frames from public history', async () => {
	await startDemo();
	await snapshot('processing', [
		{ ...message(1, 'Секрет'), speaker: 'system' },
		{ ...message(2, 'Подсказка'), kind: 'whisper' },
		{ ...message(4, 'Внутренний текст'), kind: 'internal' },
		{ ...message(5, 'Служебное действие'), kind: 'action' },
		message(0, 'Вопрос'),
		{ ...message(3, 'Ответ человека'), speaker: 'operator' }
	]);
	await emit({ type: 'transcript_update', message: { ...message(1, 'Секрет'), speaker: 'system' } });
	for (const kind of ['internal', 'action', 'whisper'])
		await emit({ type: 'transcript_update', message: { ...message(6, 'Скрытое обновление'), kind } });
	await emit({ type: 'transcript_update', message: { ...message(7, 'Слова человека'), speaker: 'operator' } });
	await emit({ type: 'call_ended', call_id: 'different-call', data: { summary: 'Чужой итог' } });
	expect(document.body.textContent).toContain('Вопрос');
	expect(document.body.textContent).toContain('Ответ человека');
	expect(document.body.textContent).toContain('Слова человека');
	for (const hidden of [
		'Секрет',
		'Подсказка',
		'Внутренний текст',
		'Служебное действие',
		'Скрытое обновление',
		'Чужой итог'
	])
		expect(document.body.textContent).not.toContain(hidden);
});

it('reconnects terminal snapshots on return and ignores an obsolete socket callback', async () => {
	await startDemo();
	await snapshot('completed', [message(0, 'Сохранённый вопрос')]);
	const obsolete = sockets[0].onmessage!;
	vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
	document.dispatchEvent(new Event('visibilitychange'));
	await settle();
	expect(sockets).toHaveLength(2);
	expect(sockets[0].close).toHaveBeenCalledOnce();
	obsolete.call(sockets[0], {
		data: JSON.stringify({ type: 'call_ended', call_id: CALL_ID, data: { summary: 'Устаревший итог' } })
	} as MessageEvent);
	await snapshot('completed', [message(0, 'Сохранённый вопрос')], 'Актуальный итог');
	expect(document.body.textContent).toContain('Актуальный итог');
	expect(document.body.textContent).not.toContain('Устаревший итог');
});

it.each([WS_CLOSE_AUTH_FAILED, WS_CLOSE_NOT_FOUND, LIVE_STREAM_UNAVAILABLE_CODE])(
	'surfaces unavailable on close %s instead of leaving ringing',
	async (code) => {
		await startDemo();
		sockets[0].onclose?.call(sockets[0], { code } as CloseEvent);
		await settle();
		expect(document.body.textContent).toContain(shared.errors_serviceunavailable());
		expect(document.body.textContent).not.toContain(m.website_testcall_success());
		vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
		document.dispatchEvent(new Event('visibilitychange'));
		expect(sockets).toHaveLength(1);
	}
);

it.each([WebSocket.OPEN, WebSocket.CONNECTING, WebSocket.CLOSED])(
	'explicit dismissal uses the scoped HTTP cancellation independently of socket state %s',
	async (readyState) => {
		await startDemo();
		Object.defineProperty(sockets[0], 'readyState', { value: readyState });
		await dismissDemo();
		expect(fetch).toHaveBeenCalledTimes(2);
		expect(fetch).toHaveBeenLastCalledWith(`/api/live/demo/${CALL_ID}/cancel`, {
			method: 'POST',
			credentials: 'omit',
			headers: { Authorization: 'Bearer demo-token' },
			signal: expect.any(AbortSignal)
		});
	}
);

it('remembers explicit dismissal before create completes without reopening or cancelling the next attempt', async () => {
	let resolve!: (response: Response) => void;
	vi.mocked(fetch).mockImplementationOnce(() => new Promise((done) => (resolve = done)));
	await submitDemo();
	await dismissDemo();
	expect(fetch).toHaveBeenCalledTimes(1);
	await startDemo();
	resolve(new Response(JSON.stringify({ call_id: 'f0174cac-f443-4dd3-813b-83d9c3b2ad36', ws_token: 'old-token' })));
	await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
	expect(fetch).toHaveBeenLastCalledWith('/api/live/demo/f0174cac-f443-4dd3-813b-83d9c3b2ad36/cancel', {
		method: 'POST',
		credentials: 'omit',
		headers: { Authorization: 'Bearer old-token' },
		signal: expect.any(AbortSignal)
	});
	expect(sockets).toHaveLength(1);
	expect(sockets[0].close).not.toHaveBeenCalled();
});

it('does not cancel or attach an observer when create resolves after page unmount', async () => {
	let resolve!: (response: Response) => void;
	vi.mocked(fetch).mockImplementationOnce(() => new Promise((done) => (resolve = done)));
	await submitDemo();
	await unmount(component!);
	component = null;
	resolve(new Response(JSON.stringify({ call_id: CALL_ID, ws_token: 'demo-token' })));
	await settle();
	expect(fetch).toHaveBeenCalledTimes(1);
	expect(openSocket).not.toHaveBeenCalled();
});

it('background, stale-open ringing renewal and page unmount never request cancellation', async () => {
	await startDemo();
	const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
	document.dispatchEvent(new Event('visibilitychange'));
	expect(sockets).toHaveLength(1);
	visibility.mockReturnValue('visible');
	document.dispatchEvent(new Event('visibilitychange'));
	expect(sockets).toHaveLength(2);
	await unmount(component!);
	component = null;
	expect(fetch).toHaveBeenCalledTimes(1);
});

it('closing an already connected viewer makes no cancellation promise or request', async () => {
	await startDemo();
	await snapshot('processing', []);
	await dismissDemo();
	expect(fetch).toHaveBeenCalledTimes(1);
});

it('keeps the public demo bearer separate from a logged-in workspace token even on cancellation 401', async () => {
	const workspaceToken = `test.${btoa(JSON.stringify({ exp: Date.now() / 1000 + 3600, active_workspace_id: 'workspace' }))}.signature`;
	setToken(workspaceToken);
	await startDemo();
	vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 401 }));
	await dismissDemo();
	expect(fetch).toHaveBeenCalledTimes(2);
	expect(fetch).toHaveBeenLastCalledWith(`/api/live/demo/${CALL_ID}/cancel`, {
		method: 'POST',
		credentials: 'omit',
		headers: { Authorization: 'Bearer demo-token' },
		signal: expect.any(AbortSignal)
	});
	expect(getToken()).toBe(workspaceToken);
});

it('does not reopen a final snapshot after the server normally closes its stream', async () => {
	await startDemo();
	await snapshot('completed', []);
	sockets[0].onclose?.call(sockets[0], { code: 1000 } as CloseEvent);
	vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
	document.dispatchEvent(new Event('visibilitychange'));
	expect(sockets).toHaveLength(1);
});

it('places a turn published after the reply that interrupted it at its own sequence', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Вопрос')]);
	await emit({ type: 'transcript_update', message: { ...message(2, 'Перебиваю'), speaker: 'caller' } });
	await emit({ type: 'transcript_update', message: { ...message(1, 'Ответ, который перебили'), interrupted: true } });
	const text = document.body.textContent!;
	expect(text.indexOf('Вопрос')).toBeLessThan(text.indexOf('Ответ, который перебили'));
	expect(text.indexOf('Ответ, который перебили')).toBeLessThan(text.indexOf('Перебиваю'));
});

it('reopens a live demo stream the network dropped and takes the fresh snapshot', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Вопрос')]);
	sockets[0].onclose?.call(sockets[0], { code: 1006 } as CloseEvent);
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(2), { timeout: 5000 });
	await snapshot('processing', [message(0, 'Вопрос'), message(1, 'Ответ после обрыва')]);
	expect(document.body.textContent).toContain('Ответ после обрыва');
});
