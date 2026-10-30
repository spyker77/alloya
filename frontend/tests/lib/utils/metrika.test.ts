import { describe, it, expect, vi, afterEach } from 'vitest';

import { reachGoal, METRIKA_ID, MetrikaGoal } from '#lib/utils/metrika.js';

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
		const settled = vi.fn();
		expect(() => reachGoal(MetrikaGoal.DemoPhoneClick, settled)).not.toThrow();
		expect(settled).toHaveBeenCalledTimes(1);
	});

	it('ignores a non-function ym (queue stub corrupted)', () => {
		(window as unknown as { ym: unknown }).ym = 'broken';
		const settled = vi.fn();
		expect(() => reachGoal(MetrikaGoal.DemoPhoneClick, settled)).not.toThrow();
		expect(settled).toHaveBeenCalledTimes(1);
	});

	it('does not propagate a tracker failure or retry the goal', () => {
		const ym = vi.fn(() => {
			throw new Error('Analytics unavailable');
		});
		(window as YmWindow).ym = ym;
		expect(() => reachGoal(MetrikaGoal.DemoPhoneClick)).not.toThrow();
		expect(ym.mock.calls).toEqual([[METRIKA_ID, 'reachGoal', 'demo_phone_click']]);
	});
});
