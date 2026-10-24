import { describe, expect, it } from 'vitest';

import { DemoCallOrb, ORB_DECAY_SECONDS, ORB_UTTERANCE_LEVEL, orbEnvelope } from '#lib/stores/demo-call-orb.svelte.js';

const T0 = 1_000_000;

describe('orbEnvelope', () => {
	it('peaks the moment an utterance lands', () => {
		expect(orbEnvelope(0)).toBe(ORB_UTTERANCE_LEVEL);
	});

	it('falls to exactly zero by the end of the decay and stays there', () => {
		expect(orbEnvelope(ORB_DECAY_SECONDS)).toBe(0);
		expect(orbEnvelope(ORB_DECAY_SECONDS * 2)).toBe(0);
		expect(orbEnvelope(9999)).toBe(0);
	});

	it('never leaves the range the orb shader expects', () => {
		for (let t = 0; t <= ORB_DECAY_SECONDS + 0.5; t += 0.02) {
			const level = orbEnvelope(t);
			expect(level).toBeGreaterThanOrEqual(0);
			expect(level).toBeLessThanOrEqual(ORB_UTTERANCE_LEVEL);
		}
	});

	it('trends downward across the decay rather than drifting back up', () => {
		const early = orbEnvelope(0.2);
		const middle = orbEnvelope(0.8);
		const late = orbEnvelope(1.4);

		expect(middle).toBeLessThan(early);
		expect(late).toBeLessThan(middle);
	});

	it('treats a clock that runs backwards as silence instead of a negative swell', () => {
		expect(orbEnvelope(-1)).toBe(0);
	});
});

describe('DemoCallOrb', () => {
	it('stays silent until a call is actually connected', () => {
		const orb = new DemoCallOrb();

		orb.speak(T0);

		expect(orb.amplitude).toBe(0);
		expect(orb.active).toBe(false);
	});

	it('reacts to an utterance once the call is live', () => {
		const orb = new DemoCallOrb();
		orb.start();

		orb.speak(T0);

		expect(orb.active).toBe(true);
		expect(orb.amplitude).toBe(ORB_UTTERANCE_LEVEL);
	});

	it('decays back to silence between utterances', () => {
		const orb = new DemoCallOrb();
		orb.start();
		orb.speak(T0);

		orb.tick(T0 + 800);
		const midway = orb.amplitude;
		orb.tick(T0 + ORB_DECAY_SECONDS * 1000);

		expect(midway).toBeLessThan(ORB_UTTERANCE_LEVEL);
		expect(midway).toBeGreaterThan(0);
		expect(orb.amplitude).toBe(0);
		orb.stop();
	});

	it('re-peaks when the next utterance lands mid-decay', () => {
		const orb = new DemoCallOrb();
		orb.start();
		orb.speak(T0);
		orb.tick(T0 + 1200);
		const faded = orb.amplitude;

		orb.speak(T0 + 1200);

		expect(faded).toBeLessThan(ORB_UTTERANCE_LEVEL);
		expect(orb.amplitude).toBe(ORB_UTTERANCE_LEVEL);
		orb.stop();
	});

	it('goes fully quiet when the call ends, so the hero returns to ambient', () => {
		const orb = new DemoCallOrb();
		orb.start();
		orb.speak(T0);

		orb.stop();

		expect(orb.active).toBe(false);
		expect(orb.amplitude).toBe(0);
	});

	it('ignores utterances that arrive after the call ended', () => {
		const orb = new DemoCallOrb();
		orb.start();
		orb.stop();

		orb.speak(T0);

		expect(orb.amplitude).toBe(0);
	});

	it('a tick with no utterance behind it changes nothing', () => {
		const orb = new DemoCallOrb();
		orb.start();

		orb.tick(T0);

		expect(orb.amplitude).toBe(0);
		orb.stop();
	});

	it('survives stop() being called twice without a live call', () => {
		const orb = new DemoCallOrb();

		orb.stop();
		orb.stop();

		expect(orb.amplitude).toBe(0);
		expect(orb.active).toBe(false);
	});
});
