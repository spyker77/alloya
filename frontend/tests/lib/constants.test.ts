import { describe, it, expect } from 'vitest';
import {
	CallStatus,
	LIVE_STREAM_UNAVAILABLE_CODE,
	validateCron,
	coerceVoice,
	DEFAULT_VOICE,
	VOICES
} from '#lib/constants.js';

describe('CallStatus enum', () => {
	it.each([
		['SCHEDULED', 'scheduled'],
		['QUEUED', 'queued'],
		['PROCESSING', 'processing'],
		['COMPLETED', 'completed'],
		['CANCELLED', 'cancelled'],
		['ERROR', 'error']
	])('CallStatus.%s === %j', (key, value) => {
		expect(CallStatus[key as keyof typeof CallStatus]).toBe(value);
	});
});

describe('validateCron', () => {
	it.each([
		['0 9 * * 1', true, 'every Monday at 9am'],
		['*/5 * * * *', true, 'every 5 minutes'],
		['0 0 1 1 *', true, 'Jan 1 midnight'],
		['0  9  *  *  1', true, 'multiple inner spaces'],
		['  0 9 * * 1  ', true, 'leading/trailing whitespace'],
		['', false, 'empty string'],
		['   ', false, 'whitespace-only'],
		['0 9 * *', false, 'too few parts (4)'],
		['* *', false, 'too few parts (2)'],
		['0 9 * * 1 2024', false, 'too many parts (6)']
	])('validateCron(%j) → %s (%s)', (input, expected) => {
		expect(validateCron(input)).toBe(expected);
	});
});

describe('coerceVoice', () => {
	it('passes a known voice through unchanged', () => {
		const known = VOICES.find((v) => v !== DEFAULT_VOICE) ?? DEFAULT_VOICE;
		expect(coerceVoice(known)).toBe(known);
	});

	it.each([null, undefined, '', 'alloy', 'shimmer', 'unknown_voice'])(
		'coerces %j to DEFAULT_VOICE (legacy/unknown → no blank Select)',
		(input) => {
			expect(coerceVoice(input)).toBe(DEFAULT_VOICE);
		}
	);
});

describe('LIVE_STREAM_UNAVAILABLE_CODE', () => {
	it('is a private-use websocket close code the backend and client agree on', () => {
		expect(LIVE_STREAM_UNAVAILABLE_CODE).toBe(4503);
		expect(LIVE_STREAM_UNAVAILABLE_CODE).toBeGreaterThanOrEqual(4000);
		expect(LIVE_STREAM_UNAVAILABLE_CODE).toBeLessThanOrEqual(4999);
	});
});
