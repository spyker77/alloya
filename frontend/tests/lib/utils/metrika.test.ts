import { describe, it, expect, vi, afterEach } from 'vitest';

import { reachGoal, METRIKA_ID, MetrikaGoal } from '$lib/utils/metrika';

type YmWindow = Window & { ym?: (...args: unknown[]) => void };

afterEach(() => {
	delete (window as YmWindow).ym;
});

describe('reachGoal', () => {
	it('forwards the goal to ym with the counter id', () => {
		const ym = vi.fn();
		(window as YmWindow).ym = ym;
		reachGoal(MetrikaGoal.Registration);
		expect(ym).toHaveBeenCalledWith(METRIKA_ID, 'reachGoal', 'registration');
	});

	it('is a silent no-op when the tag is absent (dev/staging)', () => {
		expect(() => reachGoal(MetrikaGoal.DemoCall)).not.toThrow();
	});

	it('ignores a non-function ym (queue stub corrupted)', () => {
		(window as unknown as { ym: unknown }).ym = 'broken';
		expect(() => reachGoal(MetrikaGoal.DemoCall)).not.toThrow();
	});
});
