export const ORB_UTTERANCE_LEVEL = 1;
export const ORB_DECAY_SECONDS = 1.6;
export const ORB_WOBBLE_HZ = 5;
export const ORB_WOBBLE_DEPTH = 0.12;
export const ORB_TICK_MS = 50;

export function orbEnvelope(elapsedSeconds: number): number {
	if (elapsedSeconds < 0) return 0;
	const decay = 1 - elapsedSeconds / ORB_DECAY_SECONDS;
	if (decay <= 0) return 0;
	const wobble = 1 - ORB_WOBBLE_DEPTH * (0.5 - 0.5 * Math.cos(elapsedSeconds * ORB_WOBBLE_HZ * Math.PI));
	return ORB_UTTERANCE_LEVEL * decay * wobble;
}

export class DemoCallOrb {
	amplitude = $state(0);
	active = $state(false);

	#spokeAt: number | null = null;
	#ticker: ReturnType<typeof setInterval> | null = null;

	start(): void {
		this.active = true;
	}

	stop(): void {
		this.active = false;
		this.amplitude = 0;
		this.#spokeAt = null;
		this.#clearTicker();
	}

	speak(now: number = Date.now()): void {
		if (!this.active) return;
		this.#spokeAt = now;
		this.amplitude = orbEnvelope(0);
		this.#ensureTicker();
	}

	tick(now: number = Date.now()): void {
		if (this.#spokeAt === null) return;
		const level = orbEnvelope((now - this.#spokeAt) / 1000);
		this.amplitude = level;
		if (level === 0) {
			this.#spokeAt = null;
			this.#clearTicker();
		}
	}

	#ensureTicker(): void {
		if (this.#ticker !== null || typeof setInterval !== 'function') return;
		this.#ticker = setInterval(() => this.tick(), ORB_TICK_MS);
	}

	#clearTicker(): void {
		if (this.#ticker === null) return;
		clearInterval(this.#ticker);
		this.#ticker = null;
	}
}

export const demoCallOrb = new DemoCallOrb();
