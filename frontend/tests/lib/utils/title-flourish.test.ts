import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// prefersReducedMotion reads window.matchMedia (undefined in jsdom); mock #lib/motion with a mutable flag.
const { motionState } = vi.hoisted(() => ({ motionState: { current: false } }));
vi.mock('#lib/motion.js', () => ({ prefersReducedMotion: motionState, motionMs: () => 0 }));

import { TitleFlourish } from '#lib/utils/title-flourish.svelte.js';

// Mirror the module timings so the tests advance the machine in exact phase steps.
const HOLD = 3500;
const BACKSPACE = 100;
const PAUSE = 320;
const TYPE = 82;

beforeEach(() => {
	motionState.current = false;
	// No-op rAF by default so begin() sets up state without self-driving; tests call advance() manually.
	vi.stubGlobal('requestAnimationFrame', () => 0);
	vi.stubGlobal('cancelAnimationFrame', () => {});
});

afterEach(() => {
	vi.unstubAllGlobals();
});

describe('TitleFlourish', () => {
	it('holds the greeting before any keystroke, with no caret', () => {
		const f = new TitleFlourish();
		f.begin('Привет 👋', 'Сводка');
		expect(f.text).toBe('Привет 👋');
		expect(f.running).toBe(true);
		expect(f.caret).toBe(false);
		f.advance(HOLD - 1);
		expect(f.text).toBe('Привет 👋'); // still holding
		expect(f.caret).toBe(false);
	});

	it('backspaces one grapheme at a time, beats, then types the title', () => {
		const f = new TitleFlourish();
		f.begin('аб', 'Сводка');
		f.advance(HOLD); // finish hold → backspace
		expect(f.caret).toBe(true);
		f.advance(BACKSPACE);
		expect(f.text).toBe('а');
		f.advance(BACKSPACE);
		expect(f.text).toBe('');
		f.advance(PAUSE); // beat → type
		f.advance(TYPE);
		expect(f.text).toBe('С');
		f.advance(TYPE * 10); // type the rest
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
		expect(f.caret).toBe(false);
	});

	it('deletes a skin-tone emoji as a single grapheme, not two code points', () => {
		const f = new TitleFlourish();
		f.begin('👋🏽', 'X'); // wave + skin-tone modifier = 2 code points, 1 grapheme
		f.advance(HOLD);
		f.advance(BACKSPACE); // one step must clear the whole cluster
		expect(f.text).toBe('');
	});

	it('short-circuits to the static title under reduced-motion', () => {
		motionState.current = true;
		const f = new TitleFlourish();
		f.begin('Привет 👋', 'Сводка');
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
		expect(f.caret).toBe(false);
	});

	it('does nothing when the greeting already equals the title', () => {
		const f = new TitleFlourish();
		f.begin('Сводка', 'Сводка');
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
	});

	it('settle() shows the title immediately, no animation (in-session replay skip)', () => {
		const f = new TitleFlourish();
		f.settle('Сводка');
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
		expect(f.caret).toBe(false);
	});

	it('settle() halts an in-flight flourish', () => {
		const f = new TitleFlourish();
		f.begin('Привет 👋', 'Сводка');
		f.advance(HOLD + BACKSPACE); // mid-animation
		expect(f.running).toBe(true);
		f.settle('Сводка');
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
	});

	it('a single delta spanning every phase lands coherently on the final title', () => {
		const f = new TitleFlourish();
		f.begin('абвгд', 'Сводка');
		f.advance(HOLD + 5 * BACKSPACE + PAUSE + 6 * TYPE);
		expect(f.text).toBe('Сводка');
		expect(f.running).toBe(false);
	});

	it('clamps the per-frame delta so a backgrounded-then-resumed tab cannot fast-forward', () => {
		let tick: FrameRequestCallback | null = null;
		vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
			tick = cb;
			return 1;
		});
		const f = new TitleFlourish();
		f.begin('абвгд', 'Сводка'); // schedules the first tick; #last ≈ now
		// Tab hidden for 10s → the next rAF fires with a huge timestamp. The clamp caps the step at 120ms,
		// far below HOLD (3500ms), so the machine is still holding rather than jumping to the title.
		tick!(performance.now() + 10_000);
		expect(f.text).toBe('абвгд');
		expect(f.running).toBe(true);
	});
});
