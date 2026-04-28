import { describe, expect, it } from 'vitest';

import * as m from '$lib/i18n/messages';

const CANARIES = {
	count: 42, // chosen to hit the ``few`` plural category (2|3|4 + not-teen)
	name: 'CANARY_STRING_x',
	value: 'CANARY_VALUE_y',
	date: 'CANARY_DATE_z'
} as const;

type MessageModule = typeof m;
type MessageKey = keyof MessageModule;

describe('messages.ts smoke — all exports callable and return strings', () => {
	// Separate no-arg and with-arg functions so argument-supply strategies stay readable.
	const entries = Object.entries(m) as Array<[MessageKey, MessageModule[MessageKey]]>;

	it('exports a plausible number of message functions', () => {
		expect(entries.length).toBeGreaterThan(1800);
		expect(entries.length).toBeLessThan(2100);
	});

	it.each(entries.map(([key, fn]) => [key, fn] as const))(
		'm.%s(...) returns a non-empty string without throwing',
		(_key, fn) => {
			let result: string;
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
			const fnAny = fn as any;
			if (fnAny.length === 0) {
				result = fnAny();
			} else {
				result = fnAny(CANARIES);
			}
			expect(typeof result).toBe('string');
			expect(result.length).toBeGreaterThan(0);
		}
	);

	it('parameterised messages actually interpolate their argument', () => {
		// Hand-picked sample: if interpolation silently drops, canary won't appear.
		expect(m.dashboard_avgpercall({ value: CANARIES.value })).toContain(CANARIES.value);
		expect(m.settings_renews_on({ date: CANARIES.date })).toContain(CANARIES.date);
		// Plural messages must surface the count.
		expect(m.common_callsCount({ count: CANARIES.count })).toContain(String(CANARIES.count));
		expect(m.dashboard_errorCount({ count: CANARIES.count })).toContain(String(CANARIES.count));
	});
});
