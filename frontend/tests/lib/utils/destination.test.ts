import { describe, expect, it } from 'vitest';

import { blockedDestinationReason } from '#lib/utils/destination.js';

describe('blockedDestinationReason', () => {
	it('allows Russian numbers', () => {
		expect(blockedDestinationReason('+79991234567')).toBeNull();
	});

	it('allows Belarusian numbers', () => {
		expect(blockedDestinationReason('+375291234567')).toBeNull();
	});

	it('flags a foreign country code', () => {
		expect(blockedDestinationReason('+12025550123')).toBe('country');
		expect(blockedDestinationReason('+442071234567')).toBe('country');
	});

	it('flags Russian premium ranges', () => {
		expect(blockedDestinationReason('+78031234567')).toBe('premium');
		expect(blockedDestinationReason('+78041234567')).toBe('premium');
		expect(blockedDestinationReason('+78091234567')).toBe('premium');
	});

	it('fails closed on malformed (non-E164) input', () => {
		expect(blockedDestinationReason('+7 803 123 4567')).toBe('country'); // spaced premium no longer slips through
		expect(blockedDestinationReason('+7803abc4567')).toBe('country');
		expect(blockedDestinationReason('007803123456')).toBe('country');
	});
});
