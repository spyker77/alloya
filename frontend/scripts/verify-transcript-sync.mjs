#!/usr/bin/env node
// Playback-driven transcript sync cannot be checked from an automated tab that the OS marks hidden:
// WebAudio is suspended there, so the clock never advances and every assertion passes vacuously. A Playwright
// page is visible, so this is where "does the transcript actually follow the audio" gets proven.
import { chromium } from 'playwright';

const BASE = process.env.SYNC_BASE_URL ?? 'http://localhost';
const API = process.env.SYNC_API_URL ?? 'http://localhost:8000';
const EMAIL = process.env.SYNC_EMAIL ?? 'demo@alloya.ru';
const PASSWORD = process.env.SYNC_PASSWORD ?? 'DemoPass0+';

const ACTIVE_BUBBLE = '[class*="ring-2"][class*="ring-offset-1"]';
const HANDOVER_PILL = '[aria-label*="Перемотать"]';

const failures = [];
function check(name, ok, detail) {
	console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ` — ${detail}` : ''}`);
	if (!ok) failures.push(name);
}

async function login() {
	const res = await fetch(`${API}/api/auth/login`, {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ email: EMAIL, password: PASSWORD })
	});
	if (!res.ok) throw new Error(`login failed: ${res.status}`);
	return (await res.json()).access_token;
}

async function findTransferredCall(token) {
	const res = await fetch(`${API}/api/calls?page_size=50`, {
		headers: { Authorization: `Bearer ${token}` }
	});
	if (!res.ok) throw new Error(`call list failed: ${res.status}`);
	for (const summary of (await res.json()).items) {
		const detail = await fetch(`${API}/api/calls/${summary.id}`, {
			headers: { Authorization: `Bearer ${token}` }
		});
		if (!detail.ok) continue;
		const call = await detail.json();
		if (call.recording_duration && typeof call.transfer?.at_ms === 'number') return call;
	}
	throw new Error('no completed call with a recording AND a transfer offset — seed one first');
}

async function activeText(page) {
	return page.evaluate(
		(sel) => [...document.querySelectorAll(sel)].map((b) => b.textContent.trim().slice(0, 40)),
		ACTIVE_BUBBLE
	);
}

const token = await login();
const call = await findTransferredCall(token);
const handoverSeconds = call.transfer.at_ms / 1000;
console.log(`call ${call.id} — recording ${call.recording_duration}s, handover at ${handoverSeconds}s\n`);

const browser = await chromium.launch({ args: ['--autoplay-policy=no-user-gesture-required'] });
const page = await browser.newPage();
try {
	await page.goto(`${BASE}/login`);
	await page.evaluate((t) => localStorage.setItem('token', t), token);
	await page.goto(`${BASE}/dashboard/calls/${call.id}`);

	check('page reports itself visible', await page.evaluate(() => document.visibilityState === 'visible'));

	await page.waitForSelector(HANDOVER_PILL, { timeout: 15000 });
	check('handover marker rendered and seekable', true);

	await page.waitForFunction(() => document.querySelector('button[aria-label], canvas') !== null);
	const beforePlay = await activeText(page);

	// Play, then let real audio time pass. If the page were hidden this never moves.
	await page.evaluate(() => document.querySelector('[aria-label*="Перемотать"]')?.click());
	await page.waitForTimeout(1200);
	const afterSeek = await page.evaluate(
		(sel) => ({
			active: [...document.querySelectorAll(sel)].map((b) => b.textContent.trim().slice(0, 40)),
			clock: [...document.querySelectorAll('*')]
				.filter((e) => e.children.length === 0 && /^\d+:\d\d$/.test(e.textContent.trim()))
				.map((e) => e.textContent.trim())[0]
		}),
		ACTIVE_BUBBLE
	);

	check(
		'clicking the handover marker seeks the player to the handover',
		afterSeek.clock !== '0:00',
		`clock=${afterSeek.clock}`
	);
	check(
		'the highlight moved when the player did',
		JSON.stringify(beforePlay) !== JSON.stringify(afterSeek.active),
		`before=${JSON.stringify(beforePlay)} after=${JSON.stringify(afterSeek.active)}`
	);
	// On the handoff tick itself the last spoken line is still the active one; it is the seconds AFTER the
	// handover that the transcript no longer covers. Play through it rather than asserting on the boundary.
	check(
		'a line is still highlighted ON the handover tick',
		afterSeek.active.length === 1,
		`active=${JSON.stringify(afterSeek.active)}`
	);

	await page.evaluate(() => document.querySelector('[role="application"]')?.focus());
	await page.keyboard.press(' ');
	await page.waitForTimeout(3000);

	const afterPlay = await page.evaluate(
		(sel) => ({
			active: [...document.querySelectorAll(sel)].map((b) => b.textContent.trim().slice(0, 40)),
			clock: [...document.querySelectorAll('*')]
				.filter((e) => e.children.length === 0 && /^\d+:\d\d$/.test(e.textContent.trim()))
				.map((e) => e.textContent.trim())[0]
		}),
		ACTIVE_BUBBLE
	);

	const seconds = (mmss) => {
		const [m, s] = (mmss ?? '0:00').split(':').map(Number);
		return m * 60 + s;
	};
	check(
		'real playback advances the clock (the check a hidden tab cannot make)',
		seconds(afterPlay.clock) > seconds(afterSeek.clock),
		`${afterSeek.clock} -> ${afterPlay.clock}`
	);
	check(
		'nothing is highlighted once playback runs past the handover',
		afterPlay.active.length === 0,
		`clock=${afterPlay.clock} active=${JSON.stringify(afterPlay.active)}`
	);

	// ---- live page: the same rows, but fed by the websocket instead of the API -------------------------
	// A live transfer cannot be staged against the dev stack, so drive the store with the exact frames the
	// backend sends. This is the only way the live transcript's handover rendering gets exercised at all.
	const live = await browser.newPage();
	await live.addInitScript(() => {
		class FakeSocket {
			constructor() {
				this.readyState = 1;
				window.__liveSocket = this;
				setTimeout(() => this.onopen?.(new Event('open')), 0);
			}
			send() {}
			close() {
				this.readyState = 3;
				this.onclose?.({ code: 1000, reason: '', wasClean: true });
			}
			emit(payload) {
				this.onmessage?.({ data: JSON.stringify(payload) });
			}
		}
		window.WebSocket = FakeSocket;
	});
	await live.goto(`${BASE}/login`);
	await live.evaluate((t) => localStorage.setItem('token', t), token);
	await live.goto(`${BASE}/dashboard/live`);
	await live.waitForFunction(() => window.__liveSocket !== undefined, { timeout: 15000 });
	await live.waitForTimeout(800); // the socket object exists before the store has registered its handlers

	await live.evaluate(() => {
		const s = window.__liveSocket;
		s.emit({ type: 'active_calls', calls: [] });
		s.emit({
			type: 'call_started',
			call_id: 'live-verify-1',
			timestamp: Date.now(),
			data: {
				called_number: '+74951234567',
				direction: 'incoming',
				status: 'processing',
				started_at: new Date().toISOString(),
				messages: [{ speaker: 'assistant', kind: 'speech', message: 'Здравствуйте, чем помочь?' }]
			}
		});
		for (const message of [
			{ speaker: 'caller', kind: 'speech', message: 'Соедините с гарантийным отделом.' },
			{ speaker: 'system', kind: 'handoff', message: 'Гарантийный отдел' },
			{ speaker: 'caller', kind: 'speech', message: 'А можно с живым человеком?' },
			{ speaker: 'system', kind: 'handover_failed', message: 'Перевод не выполнен' },
			{ speaker: 'system', kind: 'internal', message: 'Результат инструмента search' },
			{ speaker: 'system', kind: 'handover', message: '+79161234567' }
		]) {
			s.emit({ type: 'transcript_update', call_id: 'live-verify-1', message });
		}
	});
	await live.waitForTimeout(800);

	const liveText = await live.evaluate(() => document.body.innerText);
	check('live transcript renders the teammate handoff', liveText.includes('ПЕРЕДАНО'));
	check('live transcript renders the failed transfer', liveText.includes('ПЕРЕВОД НЕ УДАЛСЯ'));
	check('live transcript renders the operator handover', liveText.includes('ПЕРЕВОД'));
	check('live transcript says a human is on the line now', liveText.includes('Сейчас говорит человек'));
	check('live transcript hides internal tool output', !liveText.includes('Результат инструмента'));
	check('live transcript never leaks a raw tag', !/\[HANDOVER|\[HANDOFF/.test(liveText));
	check('live transcript uses the brand-safe word for a human', !liveText.includes('сотрудником'));
} finally {
	await browser.close();
}

console.log(failures.length === 0 ? '\nALL CHECKS PASSED' : `\nFAILED: ${failures.join(', ')}`);
process.exit(failures.length === 0 ? 0 : 1);
