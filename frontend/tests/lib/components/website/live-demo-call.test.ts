import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';
import { openSocket } from '#lib/utils/socket.js';
import { getToken, setToken } from '#lib/api/session.js';
import * as m from '#lib/i18n/messages-website.js';
import * as shared from '#lib/i18n/messages-shared.js';
import { getLocale } from '#lib/i18n/runtime.js';
import { METRIKA_ID } from '#lib/utils/metrika.js';
import {
	WS_CLOSE_AUTH_FAILED,
	WS_CLOSE_NOT_FOUND,
	LIVE_STREAM_UNAVAILABLE_CODE,
	MAX_RECONNECT_ATTEMPTS,
	MAX_RECONNECT_DELAY_MS
} from '#lib/constants.js';

vi.mock('#lib/utils/socket.js', async (original) => ({
	...(await original<typeof import('#lib/utils/socket.js')>()),
	openSocket: vi.fn()
}));
vi.mock('#lib/stores/demo-call-orb.svelte.js', () => ({
	demoCallOrb: { start: vi.fn(), stop: vi.fn(), speak: vi.fn() }
}));
vi.mock('#lib/motion.js', async (original) => ({
	...(await original<typeof import('#lib/motion.js')>()),
	prefersReducedMotion: { current: true }
}));

const CALL_ID = '1c36c54d-3870-4870-ab83-cda7d3d3fe5b';
const EARLY = '2026-09-10T10:00:00.000001Z';
const CURRENT = '2026-09-10T10:00:00.000002Z';
const LATER = '2026-09-10T10:00:00.000003Z';
const CREATED = '2026-09-10T09:59:12Z';
const ym = vi.fn();
let component: ReturnType<typeof mount> | null;
let sockets: WebSocket[];

async function settle() {
	flushSync();
	await tick();
	flushSync();
}

function message(sequence: number, text: string, updated_at = CURRENT) {
	return {
		speaker: sequence === 0 ? 'caller' : 'assistant',
		kind: 'speech',
		sequence,
		message: text,
		created_at: CREATED,
		updated_at
	};
}

async function expectOriginalTime() {
	const bubble = document.querySelector<HTMLElement>('[data-message-index="0"] [data-tooltip-trigger]')!;
	expect(bubble.tabIndex).toBe(0);
	bubble.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }));
	await settle();
	const expected = new Date(CREATED).toLocaleTimeString(getLocale(), {
		hour: '2-digit',
		minute: '2-digit',
		second: '2-digit'
	});
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe(expected));
	expect(bubble.textContent).not.toContain(expected);
	bubble.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'mouse' }));
	await settle();
}

it.each(['before', 'after'])('reveals timestamps on the first tap with focus %s pointerup', async (focusOrder) => {
	await startDemo();
	await snapshot('processing', [message(0, 'Вопрос'), message(1, 'Ответ')]);
	const bubbles = [...document.querySelectorAll<HTMLElement>('[data-message-index] [data-tooltip-trigger]')];
	expect(bubbles.map((bubble) => bubble.textContent?.trim())).toEqual(['Вопрос', 'Ответ']);
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	const first = bubbles[0];
	first.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	first.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'touch', bubbles: true, clientY: 80 }));
	first.dispatchEvent(new PointerEvent('pointercancel', { pointerType: 'touch', bubbles: true }));
	await settle();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	for (const [index, bubble] of [first, bubbles[1], bubbles[1]].entries()) {
		bubble.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientY: 80 }));
		if (focusOrder === 'before') bubble.focus();
		bubble.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true, clientY: 80 }));
		if (focusOrder === 'after') bubble.focus();
		await settle();
		bubble.dispatchEvent(new PointerEvent('click', { pointerType: 'touch', bubbles: true, clientY: 80 }));
		await settle();
		expect(document.querySelectorAll('[data-tooltip-content]')).toHaveLength(index === 2 ? 0 : 1);
		if (bubble === first) expect(first.getAttribute('aria-describedby')).toBeTruthy();
		else expect(first.getAttribute('aria-describedby')).toBeNull();
	}
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }));
	first.focus();
	await settle();
	expect(document.querySelector('[data-tooltip-content]')).not.toBeNull();
	first.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
	await settle();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	expect(bubbles.map((bubble) => bubble.textContent?.trim())).toEqual(['Вопрос', 'Ответ']);
});

async function emit(frame: Record<string, unknown>, socket = sockets.at(-1)!) {
	socket.onmessage?.call(socket, { data: JSON.stringify({ call_id: CALL_ID, ...frame }) } as MessageEvent);
	await settle();
}

async function snapshot(status: string, messages: ReturnType<typeof message>[], summary: string | null = null) {
	await emit({ type: 'call_snapshot', found: true, call: { status, messages, summary } });
}

beforeEach(async () => {
	sockets = [];
	vi.stubGlobal('ym', ym);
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
	phone.value = '+70000000001';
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
		(button) => button.getAttribute('aria-label') === shared.common_close()
	)!;
	close.click();
	await settle();
}

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
	vi.useRealTimers();
	setToken(null);
});

it('records acceptance separately from an observed caller-to-assistant exchange', async () => {
	await startDemo();
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
	await snapshot('processing', [{ ...message(0, 'Здравствуйте'), speaker: 'assistant' }]);
	await emit({ type: 'transcript_update', message: { ...message(1, 'Сколько стоит?'), speaker: 'caller' } });
	await emit({ type: 'transcript_update', message: message(2, ' ') });
	expect(ym).toHaveBeenCalledTimes(1);
	await emit({ type: 'transcript_update', message: message(2, 'Сейчас уточню', LATER) });
	expect(document.body.textContent).toContain('Сейчас уточню');
	expect(ym.mock.calls).toEqual([
		[METRIKA_ID, 'reachGoal', 'demo_call'],
		[METRIKA_ID, 'reachGoal', 'demo_call_conversation']
	]);
	await emit({ type: 'call_ended', data: { status: 'failed', summary: null } });
	expect(ym).toHaveBeenCalledTimes(2);
});

it('does not infer an exchange from completion, duration, summary or one-sided speech', async () => {
	await startDemo();
	for (const messages of [
		[],
		[message(0, 'Есть вопрос')],
		[message(1, 'Здравствуйте')],
		[message(0, 'Есть вопрос'), { ...message(1, 'Ответ человека'), speaker: 'operator' }],
		[message(0, ' '), message(1, 'Здравствуйте')],
		[
			{ ...message(0, 'Здравствуйте'), speaker: 'assistant' },
			{ ...message(1, 'Алло'), speaker: 'caller' }
		],
		[message(0, 'Вопрос'), { ...message(1, 'Внутреннее действие'), kind: 'action' }]
	]) {
		await emit({
			type: 'call_snapshot',
			found: true,
			call: { status: 'completed', duration: 120, summary: 'Разговор завершён', messages }
		});
	}
	await emit({ type: 'call_ended', data: { status: 'completed', duration: 120, summary: 'Разговор завершён' } });
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
});

it('connects an accepted demo and receives its result even when request tracking throws', async () => {
	ym.mockImplementationOnce(() => {
		throw new Error('Analytics unavailable');
	});
	await startDemo();
	expect(fetch).toHaveBeenCalledOnce();
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
	expect(document.body.textContent).not.toContain(m.website_testcall_unavailable());
	await snapshot('processing', [message(0, 'Вопрос'), message(1, 'Ответ')]);
	expect(document.body.textContent).toContain('Вопрос');
	expect(document.body.textContent).toContain('Ответ');
	await emit({ type: 'call_ended', data: { status: 'completed', summary: 'Итог звонка' } });
	expect(document.body.textContent).toContain(m.website_testcall_callended());
	expect(document.body.textContent).toContain('Итог звонка');
	expect(sockets[0].close).toHaveBeenCalledOnce();
	expect(fetch).toHaveBeenCalledOnce();
	expect(ym.mock.calls).toEqual([
		[METRIKA_ID, 'reachGoal', 'demo_call'],
		[METRIKA_ID, 'reachGoal', 'demo_call_conversation']
	]);
});

it('applies the call snapshot even when conversation tracking throws', async () => {
	await startDemo();
	ym.mockImplementationOnce(() => {
		throw new Error('Analytics unavailable');
	});
	await snapshot('completed', [message(0, 'Вопрос'), message(1, 'Ответ')], 'Итог звонка');
	expect(document.body.textContent).toContain(m.website_testcall_callended());
	expect(document.body.textContent).toContain('Итог звонка');
	await emit({ type: 'call_ended', data: { summary: 'Итог звонка' } });
	expect(sockets[0].close).toHaveBeenCalledOnce();
	expect(ym).toHaveBeenCalledTimes(2);
});

it('counts an exchange once across canonical ordering, corrections, reconnect and late analysis', async () => {
	await startDemo();
	await emit({ type: 'transcript_update', message: message(3, 'Ответ') });
	expect(ym).toHaveBeenCalledTimes(1);
	await emit({ type: 'transcript_update', message: message(0, 'Вопрос') });
	await emit({ type: 'transcript_update', message: message(0, 'Уточнённый вопрос', LATER) });
	await emit({ type: 'transcript_update', message: message(0, 'Старый вопрос', EARLY) });
	await emit({ type: 'transcript_update', message: message(3, 'Ответ') });
	const obsolete = sockets[0].onmessage!;
	vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
	document.dispatchEvent(new Event('visibilitychange'));
	await settle();
	expect(sockets).toHaveLength(2);
	await snapshot('completed', [message(3, 'Ответ'), message(0, 'Уточнённый вопрос', LATER)]);
	obsolete.call(sockets[0], {
		data: JSON.stringify({
			type: 'call_snapshot',
			call_id: CALL_ID,
			found: true,
			call: { status: 'processing', messages: [] }
		})
	} as MessageEvent);
	await emit({ type: 'call_ended', data: { summary: 'Поздний итог' } });
	expect(document.body.textContent).toContain('Уточнённый вопрос');
	expect(document.body.textContent).not.toContain('Старый вопрос');
	expect(ym.mock.calls).toEqual([
		[METRIKA_ID, 'reachGoal', 'demo_call'],
		[METRIKA_ID, 'reachGoal', 'demo_call_conversation']
	]);
});

it('does not count retracted caller speech or stale corrections as an exchange', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Ошибочная реплика')]);
	await emit({ type: 'transcript_update', message: message(0, '', LATER) });
	await emit({ type: 'transcript_update', message: message(1, 'Здравствуйте') });
	await emit({ type: 'transcript_update', message: message(0, 'Ошибочная реплика', EARLY) });
	expect(ym).toHaveBeenCalledTimes(1);
	await emit({ type: 'transcript_update', message: { ...message(2, 'Новый вопрос'), speaker: 'caller' } });
	expect(ym).toHaveBeenCalledTimes(1);
	await emit({ type: 'transcript_update', message: message(3, 'Новый ответ') });
	expect(ym).toHaveBeenCalledTimes(2);
});

it('restores an exchange from a terminal snapshot and resets goals only for a new call', async () => {
	await startDemo();
	await snapshot('completed', [message(1, 'Ответ'), message(0, 'Вопрос')]);
	expect(ym).toHaveBeenCalledTimes(2);
	const obsolete = sockets[0].onmessage!;
	await dismissDemo();
	const nextCallId = 'e3ec67bc-ce08-4dd6-ab3c-1e3da4ff323c';
	vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ call_id: nextCallId, ws_token: 'next-token' })));
	await submitDemo();
	await vi.waitFor(() => expect(sockets).toHaveLength(2));
	const frame = {
		type: 'call_snapshot',
		found: true,
		call: { status: 'completed', messages: [message(0, 'Вопрос'), message(1, 'Ответ')] }
	};
	obsolete.call(sockets[0], { data: JSON.stringify({ call_id: CALL_ID, ...frame }) } as MessageEvent);
	await emit(frame);
	expect(ym).toHaveBeenCalledTimes(3);
	await emit({ call_id: nextCallId, ...frame });
	expect(ym.mock.calls).toEqual([
		[METRIKA_ID, 'reachGoal', 'demo_call'],
		[METRIKA_ID, 'reachGoal', 'demo_call_conversation'],
		[METRIKA_ID, 'reachGoal', 'demo_call'],
		[METRIKA_ID, 'reachGoal', 'demo_call_conversation']
	]);
});

it('retries a dropped post-call stream until late analysis arrives', async () => {
	await startDemo();
	await snapshot('completed', [message(0, 'Вопрос')]);
	sockets[0].onclose?.call(sockets[0], { code: 1006 } as CloseEvent);
	await vi.waitFor(() => expect(sockets).toHaveLength(2), { timeout: 5000 });
	await emit({ type: 'call_ended', data: { summary: 'Поздний итог после обрыва' } });
	expect(document.body.textContent).toContain('Поздний итог после обрыва');
	expect(document.body.textContent).not.toContain('Не удалось загрузить расшифровку');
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

it.each([false, true])(
	'makes late analysis reachable without overriding deliberate scrolling: reading earlier=%s',
	async (readingEarlier) => {
		const resizes = new Map<Element, () => void>();
		vi.stubGlobal(
			'ResizeObserver',
			class {
				constructor(private callback: () => void) {}
				observe(target: Element) {
					resizes.set(target, this.callback);
				}
				disconnect() {
					resizes.clear();
				}
			}
		);
		await startDemo();
		await snapshot(
			'completed',
			Array.from({ length: 40 }, (_, i) => message(i, `Реплика ${i}`))
		);
		const scroller = document.querySelector<HTMLElement>('[role="dialog"] .overflow-y-auto')!;
		Object.defineProperties(scroller, {
			scrollHeight: { configurable: true, value: 1000 },
			clientHeight: { value: 200 },
			scrollTop: { writable: true, value: readingEarlier ? 20 : 800 }
		});
		if (readingEarlier) {
			scroller.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() =>
				expect(document.querySelector(`button[title="${shared.messagelist_scrolltolatest()}"]`)).not.toBeNull()
			);
		}
		await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
		const scroll = vi.spyOn(scroller, 'scrollTo');
		await emit({ type: 'call_ended', data: { summary: 'Поздний длинный итог' } });
		for (const height of [1100, 1250, 1500]) {
			Object.defineProperty(scroller, 'scrollHeight', { value: height });
			for (const resize of resizes.values()) resize();
			await settle();
			if (readingEarlier) expect(scroll).not.toHaveBeenCalled();
			else expect(scroll).toHaveBeenLastCalledWith({ top: height, behavior: 'instant' });
		}
	}
);

it('drops queued duplicates and older revisions but accepts a later correction to an earlier sequence', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Исправленный вопрос'), message(3, 'Ответ специалиста')]);
	await expectOriginalTime();
	await emit({ type: 'transcript_update', message: message(0, 'Исправленный вопрос') });
	await emit({ type: 'transcript_update', message: message(0, 'Старый вопрос', EARLY) });
	expect(document.body.textContent).toContain('Исправленный вопрос');
	expect(document.body.textContent).not.toContain('Старый вопрос');
	await emit({ type: 'transcript_update', message: { ...message(0, 'Последнее уточнение', LATER), created_at: null } });
	await expectOriginalTime();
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
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
});

it.each(['call_snapshot', 'transcript_update'])('does not invent a message time from %s', async (type) => {
	await startDemo();
	const untimed = { ...message(0, 'Реплика без времени'), created_at: null };
	await emit(
		type === 'call_snapshot'
			? { type, found: true, call: { status: 'processing', messages: [untimed] } }
			: { type, message: untimed }
	);
	const bubble = document.querySelector<HTMLElement>('[data-message-index="0"] [data-tooltip-trigger]')!;
	expect(bubble.textContent?.trim()).toBe('Реплика без времени');
	expect(bubble.hasAttribute('tabindex')).toBe(false);
	bubble.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'mouse' }));
	await new Promise((resolve) => setTimeout(resolve, 200));
	await settle();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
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
	await expectOriginalTime();
	expect(document.body.textContent).toContain('Актуальный итог');
	expect(document.body.textContent).not.toContain('Устаревший итог');
});

it.each([WS_CLOSE_AUTH_FAILED, WS_CLOSE_NOT_FOUND, LIVE_STREAM_UNAVAILABLE_CODE])(
	'surfaces unavailable on close %s instead of leaving ringing',
	async (code) => {
		await startDemo();
		sockets[0].onclose?.call(sockets[0], { code } as CloseEvent);
		await settle();
		expect(document.body.textContent).toContain('Не удалось загрузить расшифровку');
		expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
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
	expect(ym).not.toHaveBeenCalled();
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
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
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
	expect(ym).not.toHaveBeenCalled();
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

it('does not claim connection or request cancellation from a processing snapshot without speech', async () => {
	await startDemo();
	await snapshot('processing', []);
	expect(document.querySelector('[role="dialog"] [role="status"]')?.textContent?.trim()).toBe('Демо-звонок');
	expect(document.body.textContent).not.toContain('На связи');
	expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_call']]);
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
	expect(document.querySelector('form')?.nextElementSibling?.textContent).toBe(
		'Позвонит через пару секунд — спрашивайте о чём угодно. Один звонок, без спама'
	);
	await startDemo();
	await snapshot('processing', [message(0, 'Вопрос')]);
	sockets[0].onclose?.call(sockets[0], { code: 1006 } as CloseEvent);
	await settle();
	expect(document.body.textContent).toContain('Связь потеряна');
	expect(document.body.textContent).toContain('Вопрос');
	expect(document.body.textContent).not.toContain(m.website_testcall_livelabel());
	await vi.waitFor(() => expect(openSocket).toHaveBeenCalledTimes(2), { timeout: 5000 });
	await snapshot('processing', [message(0, 'Вопрос'), message(1, 'Ответ после обрыва')]);
	await expectOriginalTime();
	expect(document.querySelector('[role="dialog"] [role="status"]')?.textContent?.trim()).toBe('На связи');
	expect(document.body.textContent).toContain('Ответ после обрыва');
	expect(document.body.textContent).not.toContain('Связь потеряна');
});

it.each(['processing', 'completed'])(
	'retains %s evidence when observation becomes unavailable, without offering redial',
	async (status) => {
		await startDemo();
		await snapshot(status, [message(0, 'Сохранённая реплика')], status === 'completed' ? 'Сохранённый итог' : null);
		await emit({ type: 'call_snapshot', found: false });
		const dialog = document.querySelector('[role="dialog"]')!;
		expect(dialog.textContent).toContain('Сохранённая реплика');
		expect(dialog.textContent).toContain('Не удалось загрузить расшифровку');
		expect(dialog.textContent).not.toContain(m.website_testcall_tryagain());
		expect(dialog.textContent).not.toContain(m.website_testcall_livelabel());
		if (status === 'completed') {
			expect(dialog.textContent).toContain(m.website_testcall_callended());
			expect(dialog.textContent).toContain('Сохранённый итог');
		}
		await dismissDemo();
		expect(fetch).toHaveBeenCalledTimes(1);
	}
);

it.each(['server', 'network'])(
	'gives a demo-specific %s failure without exposing transport exceptions',
	async (kind) => {
		if (kind === 'server')
			vi.mocked(fetch).mockResolvedValueOnce(
				new Response(JSON.stringify({ error: shared.errors_serviceunavailable() }), { status: 503 })
			);
		else vi.mocked(fetch).mockRejectedValueOnce(new TypeError('Failed to fetch'));
		await submitDemo();
		const dialog = document.querySelector('[role="dialog"]')!;
		expect(dialog.textContent).toContain('Демо-звонок временно недоступен');
		expect(dialog.textContent).toContain(m.website_testcall_tryagain());
		expect(dialog.textContent).not.toContain('Failed to fetch');
		expect(dialog.textContent).not.toContain(shared.errors_serviceunavailable());
		expect(sockets).toHaveLength(0);
		expect(ym).not.toHaveBeenCalled();
	}
);

it('bounds reconnects, preserves unavailable speech and gives a subsequent call its own retry budget', async () => {
	await startDemo();
	await snapshot('processing', [message(0, 'Сохранённая реплика')]);
	vi.useFakeTimers();
	for (let i = 0; i <= MAX_RECONNECT_ATTEMPTS; i++) {
		const socket = sockets.at(-1)!;
		socket.onclose?.call(socket, { code: 1006 } as CloseEvent);
		await vi.advanceTimersByTimeAsync(MAX_RECONNECT_DELAY_MS);
	}
	await settle();
	expect(sockets).toHaveLength(MAX_RECONNECT_ATTEMPTS + 1);
	expect(document.body.textContent).toContain('Сохранённая реплика');
	expect(document.body.textContent).toContain('Связь потеряна');
	await dismissDemo();
	expect(fetch).toHaveBeenCalledTimes(1);
	vi.useRealTimers();
	vi.mocked(fetch).mockClear();
	await submitDemo();
	await vi.waitFor(() => expect(sockets).toHaveLength(MAX_RECONNECT_ATTEMPTS + 2));
	vi.useFakeTimers();
	const socket = sockets.at(-1)!;
	socket.onclose?.call(socket, { code: 1006 } as CloseEvent);
	await vi.advanceTimersByTimeAsync(MAX_RECONNECT_DELAY_MS);
	expect(sockets).toHaveLength(MAX_RECONNECT_ATTEMPTS + 3);
});

it('keeps a useful client-rejection message and renders ended-without-speech honestly', async () => {
	vi.mocked(fetch).mockResolvedValueOnce(
		new Response(JSON.stringify({ error: 'Сегодня вы уже пробовали демо' }), { status: 429 })
	);
	await submitDemo();
	expect(document.body.textContent).toContain('Сегодня вы уже пробовали демо');
	await dismissDemo();
	vi.mocked(fetch).mockClear();
	await startDemo();
	await snapshot('completed', []);
	expect(document.body.textContent).toContain('В этом звонке нет расшифровки');
	expect(document.body.textContent).not.toContain('Расшифровка появится здесь');
});

it('advances short demo transcripts with every arrow and excludes unmapped mood claims', async () => {
	await startDemo();
	const turns = Array.from({ length: 7 }, (_, index) => ({
		...message(index, `Реплика ${index}`),
		speaker: index % 2 ? 'caller' : 'assistant'
	}));
	await emit({
		type: 'call_snapshot',
		found: true,
		call: {
			status: 'completed',
			messages: turns,
			mood_curve: [
				{ caller_turn_index: 1, score: 0.6 },
				{ caller_turn_index: 99, score: -0.8 }
			]
		}
	});
	const slider = document.querySelector<HTMLElement>('[role="slider"]')!;
	expect(slider.querySelector('path[fill="none"]')?.getAttribute('d')).toBe('M 0,10.4 L 200,10.4 L 400,10.4');
	slider.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
	await settle();
	for (let index = 1; index < turns.length; index++) {
		slider.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
		await settle();
		expect(document.querySelector('[data-active-message="true"]')?.textContent).toContain(`Реплика ${index}`);
	}
});
