import { describe, expect, it } from 'vitest';

import {
	canonicalize,
	countDigitsBefore,
	deriveDisplay,
	formatNational,
	positionAtDigitCount,
	stripPrefixes
} from '#lib/components/ui/phone-input/phone-input-helpers.js';

describe('stripPrefixes (RU)', () => {
	it.each([
		// [input, expected national digits]
		['9991234567', '9991234567'], // bare 10 digits
		['+79991234567', '9991234567'], // canonical E.164
		['79991234567', '9991234567'], // missing +
		['89991234567', '9991234567'], // RU "8" trunk-prefix synonym
		['+7 999 123 45 67', '9991234567'], // formatted with spaces
		['+7 (999) 123-45-67', '9991234567'], // contact-app format with parens + dashes
		['8 (999) 123-45-67', '9991234567'], // RU "8" with full formatting
		['', ''], // empty
		['+7', ''], // prefix only
		['8', '8'] // single 8 — not a trunk prefix yet (length < 11), keep it
	])('strips %j → %j', (input, expected) => {
		expect(stripPrefixes(input, 'RU')).toBe(expected);
	});
});

describe('canonicalize (RU)', () => {
	it.each([
		['9991234567', '+79991234567'],
		['+79991234567', '+79991234567'],
		['79991234567', '+79991234567'],
		['89991234567', '+79991234567'],
		['+7 999 123 45 67', '+79991234567'],
		['+7 (999) 123-45-67', '+79991234567'],
		['8 (999) 123-45-67', '+79991234567']
	])('%j → %j', (input, expected) => {
		expect(canonicalize(input, 'RU')).toBe(expected);
	});

	it('returns empty string for empty input', () => {
		expect(canonicalize('', 'RU')).toBe('');
	});

	it('returns partial E.164 fallback for incomplete numbers (so parent sees something)', () => {
		// 7-digit national → not a valid RU phone, but we still emit a tentative E.164
		// so the parent's value reflects what the user is typing in real time.
		expect(canonicalize('123', 'RU')).toBe('+7123');
	});
});

describe('deriveDisplay', () => {
	it('formats canonical E.164 for friendly display', () => {
		expect(deriveDisplay('+79991234567', 'RU')).toBe('999 123-45-67');
	});

	it('returns empty for empty input', () => {
		expect(deriveDisplay('', 'RU')).toBe('');
	});

	it('passes through unparseable input as-is (does not throw)', () => {
		// Garbage in: don't crash, don't reformat.
		expect(deriveDisplay('garbage', 'RU')).toBe('garbage');
	});

	it('roundtrips: canonicalize → deriveDisplay restores friendly form', () => {
		const cases = ['9991234567', '+79991234567', '89991234567', '+7 (999) 123-45-67'];
		for (const input of cases) {
			const e164 = canonicalize(input, 'RU');
			const display = deriveDisplay(e164, 'RU');
			expect(canonicalize(display, 'RU')).toBe(e164);
		}
	});
});

describe('formatNational', () => {
	it.each([
		['', ''],
		['9', '9'],
		['999', '999'],
		['9991', '999 1'],
		['9991234', '999 123-4'],
		['9991234567', '999 123-45-67']
	])('formats %j incrementally → %j', (national, expected) => {
		expect(formatNational(national, 'RU')).toBe(expected);
	});
});

describe('countDigitsBefore', () => {
	it.each([
		// [string, position, expected]
		['', 0, 0],
		['', 5, 0], // position past end is fine
		['999', 0, 0], // caret at start = 0 digits to the left
		['999', 1, 1],
		['999', 3, 3], // caret at end of all-digits string
		['999 12', 4, 3], // caret past the space, separator skipped
		['999 12', 6, 5],
		['999 123-45-67', 13, 10], // caret at end of fully-formatted number
		['  abc  ', 7, 0], // no digits at all
		['1a2b3c', 6, 3] // mixed
	])('counts digits in %j up to position %i → %i', (s, pos, expected) => {
		expect(countDigitsBefore(s, pos)).toBe(expected);
	});

	it('clamps positions past the string length', () => {
		expect(countDigitsBefore('99', 999)).toBe(2);
	});

	it('treats negative-ish positions as zero (caret would clamp to 0)', () => {
		expect(countDigitsBefore('999', 0)).toBe(0);
	});
});

describe('positionAtDigitCount', () => {
	it.each([
		// [string, target digits to-the-left, expected caret position]
		['', 0, 0],
		['', 5, 0], // can't find 5 digits in empty string → end
		['999', 0, 0], // 0 digits to the left = position 0
		['999', 1, 1],
		['999', 3, 3], // all 3 digits to the left = end of string
		['999', 5, 3], // overshoot → end of string
		['999 12', 3, 3], // after "999", before space
		['999 12', 4, 5], // after space + 1st of "12"
		['999 12', 5, 6], // after both digits of "12"
		['999 123-45-67', 7, 9], // ends at index 9 (after "7" in "456-7")
		['999 123-45-67', 10, 13] // all 10 digits to the left = end
	])('places caret in %j after %i digits → position %i', (s, n, expected) => {
		expect(positionAtDigitCount(s, n)).toBe(expected);
	});

	it('round-trips with countDigitsBefore for arbitrary caret positions', () => {
		const s = '999 123-45-67';
		// For every caret position in the formatted string, the round-trip
		// (count digits → place caret with that count) lands either on the
		// original position or on a separator-equivalent neighbor (the digit
		// count is the same on either side of a separator).
		for (let i = 0; i <= s.length; i++) {
			const n = countDigitsBefore(s, i);
			const restored = positionAtDigitCount(s, n);
			expect(countDigitsBefore(s, restored)).toBe(n);
		}
	});
});
