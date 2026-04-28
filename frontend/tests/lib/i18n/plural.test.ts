import { describe, expect, it } from 'vitest';

import { plural, type RussianPluralForms } from '$lib/i18n/plural';

const CALLS: RussianPluralForms = {
	one: '{n} звонок',
	few: '{n} звонка',
	many: '{n} звонков',
	other: '{n} звонков'
};

/**
 * Russian CLDR plural rules — the tricky parts:
 *   • 11–14 are ``many`` (NOT ``one``/``few`` despite ending in 1–4)
 *   • 21 is ``one`` (resets outside the teens)
 *   • 0 is ``many``
 *   • 1.5 is ``other`` (fractional)
 *
 * Reference: https://www.unicode.org/cldr/charts/47/supplemental/language_plural_rules.html#ru
 */
describe('plural (ru-RU)', () => {
	describe('"one" category — integer ending in 1, NOT in the 11-19 teen band', () => {
		it.each([1, 21, 31, 41, 51, 81, 91, 101, 121, 1001])('plural(%i) → one', (n) => {
			expect(plural(n, CALLS)).toBe(CALLS.one);
		});
	});

	describe('"few" category — integers ending in 2–4, NOT in the 12–14 teen band', () => {
		it.each([2, 3, 4, 22, 23, 24, 32, 34, 102, 103, 104, 122, 1002, 1004])('plural(%i) → few', (n) => {
			expect(plural(n, CALLS)).toBe(CALLS.few);
		});
	});

	describe('"many" category — 0, 5–20, and every integer ending in 0/5–9 plus the entire 11–14 band', () => {
		it.each([0, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 25, 30, 50, 100, 111, 112, 113, 114, 200])(
			'plural(%i) → many',
			(n) => {
				expect(plural(n, CALLS)).toBe(CALLS.many);
			}
		);
	});

	describe('"other" category — fractional counts', () => {
		it.each([1.5, 2.5, 0.5, 1.1, 2.3])('plural(%s) → other', (n) => {
			expect(plural(n, CALLS)).toBe(CALLS.other);
		});
	});

	describe('negative counts follow the positive rule for |n|', () => {
		// Intl.PluralRules treats negatives by magnitude in Russian.
		it('plural(-1) → one', () => expect(plural(-1, CALLS)).toBe(CALLS.one));
		it('plural(-2) → few', () => expect(plural(-2, CALLS)).toBe(CALLS.few));
		it('plural(-5) → many', () => expect(plural(-5, CALLS)).toBe(CALLS.many));
		it('plural(-11) → many', () => expect(plural(-11, CALLS)).toBe(CALLS.many));
	});

	describe('critical boundary pairs — the "teen trap"', () => {
		// These pairs catch the #1 source of hand-rolled plural bugs: confusing
		// 11/12 with 1/2 because they end in the same digit.
		it('1 and 11 pick different forms', () => {
			expect(plural(1, CALLS)).toBe(CALLS.one);
			expect(plural(11, CALLS)).toBe(CALLS.many);
			expect(plural(1, CALLS)).not.toBe(plural(11, CALLS));
		});
		it('2 and 12 pick different forms', () => {
			expect(plural(2, CALLS)).toBe(CALLS.few);
			expect(plural(12, CALLS)).toBe(CALLS.many);
		});
		it('21 and 11 pick different forms', () => {
			expect(plural(21, CALLS)).toBe(CALLS.one);
			expect(plural(11, CALLS)).toBe(CALLS.many);
		});
		it('22 and 12 pick different forms', () => {
			expect(plural(22, CALLS)).toBe(CALLS.few);
			expect(plural(12, CALLS)).toBe(CALLS.many);
		});
	});
});
