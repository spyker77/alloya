import { prefersReducedMotion } from '$lib/motion';
import { toGraphemes } from '$lib/utils/format';

const HOLD_MS = 3500;
const BACKSPACE_MS = 100; // one deliberate keypress per char (not a held-down auto-repeat)
const PAUSE_MS = 320;
const TYPE_MS = 82;
const MAX_DELTA_MS = 120;

type Phase = 'hold' | 'backspace' | 'pause' | 'type' | 'done';

export class TitleFlourish {
	text = $state('');
	#phase = $state<Phase>('done');
	#from: string[] = [];
	#to: string[] = [];
	#shown = 0;
	#acc = 0;
	#raf = 0;
	#last = 0;

	get running(): boolean {
		return this.#phase !== 'done';
	}

	get caret(): boolean {
		return this.#phase === 'backspace' || this.#phase === 'pause' || this.#phase === 'type';
	}

	begin(greeting: string, title: string): void {
		this.stop();
		this.#from = toGraphemes(greeting);
		this.#to = toGraphemes(title);
		if (greeting === title || prefersReducedMotion.current) {
			this.text = title;
			this.#phase = 'done';
			return;
		}
		this.text = greeting;
		this.#shown = this.#from.length;
		this.#acc = 0;
		this.#phase = 'hold';
		this.#last = performance.now();
		this.#raf = requestAnimationFrame(this.#tick);
	}

	advance(deltaMs: number): void {
		if (this.#phase === 'done') return;
		this.#acc += deltaMs;
		if (this.#phase === 'hold') {
			if (this.#acc < HOLD_MS) return;
			this.#acc -= HOLD_MS;
			this.#phase = 'backspace';
		}
		if (this.#phase === 'backspace') {
			while (this.#acc >= BACKSPACE_MS && this.#shown > 0) {
				this.#acc -= BACKSPACE_MS;
				this.#shown -= 1;
			}
			this.text = this.#from.slice(0, this.#shown).join('');
			if (this.#shown > 0) return;
			this.#phase = 'pause';
		}
		if (this.#phase === 'pause') {
			if (this.#acc < PAUSE_MS) return;
			this.#acc -= PAUSE_MS;
			this.#shown = 0;
			this.#phase = 'type';
		}
		if (this.#phase === 'type') {
			while (this.#acc >= TYPE_MS && this.#shown < this.#to.length) {
				this.#acc -= TYPE_MS;
				this.#shown += 1;
			}
			this.text = this.#to.slice(0, this.#shown).join('');
			if (this.#shown >= this.#to.length) {
				this.#phase = 'done';
				this.stop();
			}
		}
	}

	stop(): void {
		if (this.#raf) cancelAnimationFrame(this.#raf);
		this.#raf = 0;
	}

	settle(title: string): void {
		this.stop();
		this.text = title;
		this.#phase = 'done';
	}

	#tick = (now: number): void => {
		const delta = Math.min(now - this.#last, MAX_DELTA_MS);
		this.#last = now;
		this.advance(delta);
		if (this.#phase !== 'done') this.#raf = requestAnimationFrame(this.#tick);
	};
}
