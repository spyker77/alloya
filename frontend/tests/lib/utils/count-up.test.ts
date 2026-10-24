import { describe, expect, it, vi } from 'vitest';
import { flushSync } from 'svelte';

vi.mock('#lib/motion.js', () => ({ prefersReducedMotion: { current: true } }));

const { mountCountUp } = await import('./count-up-harness.svelte');

const settle = async () => {
	flushSync();
	await new Promise((r) => setTimeout(r, 50));
};

describe('countUp', () => {
	it('starts at the initial target rather than zero', () => {
		const c = mountCountUp(29_900);
		expect(c.value).toBe(29_900);
		c.destroy();
	});

	it('rounds to whole units — money is never rendered with a fraction', () => {
		const c = mountCountUp(1234.6);
		expect(c.value).toBe(1235);
		c.destroy();
	});

	it('tracks the source when it changes — the calculator sliders depend on this', async () => {
		const c = mountCountUp(299_000 * 0.1);
		expect(c.value).toBe(29_900);

		c.set(9_900_000 * 0.1);
		await settle();
		expect(c.value).toBe(990_000);

		c.set(9_900 * 0.1);
		await settle();
		expect(c.value).toBe(990);
		c.destroy();
	});

	it('lands exactly on the target for every partner tier at both slider extremes', async () => {
		for (const share of [0.1, 0.2, 0.3]) {
			const c = mountCountUp(0);
			for (const inflow of [1 * 9_900, 10 * 29_900, 100 * 99_000]) {
				c.set(inflow * share);
				await settle();
				expect(c.value).toBe(Math.round(inflow * share));
			}
			c.destroy();
		}
	});

	it('survives a source that goes to zero and back', async () => {
		const c = mountCountUp(50_000);
		c.set(0);
		await settle();
		expect(c.value).toBe(0);
		c.set(50_000);
		await settle();
		expect(c.value).toBe(50_000);
		c.destroy();
	});
});
