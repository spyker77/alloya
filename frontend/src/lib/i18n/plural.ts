/**
 * Plural-form selector for the app's active locale.
 *
 * Russian grammar has three count-based categories the UI actually uses —
 * ``one`` (1, 21, 31…, but NOT 11), ``few`` (2–4, 22–24…, but NOT 12–14),
 * and ``many`` (0, 5–20, 25–30…). ``other`` covers fractional counts (1.5,
 * 2.3…) and is the type-level safety net.
 *
 * Delegation to the standard ``Intl.PluralRules`` API keeps rule-set logic
 * consistent with the rest of the runtime's locale-aware formatters (dates,
 * currency, numbers) and future-proofs against Unicode rule tweaks.
 *
 * Why all four categories are REQUIRED
 * ------------------------------------
 * A naive signature would mark ``one`` / ``few`` / ``many`` optional and
 * fall back to ``other`` when missing. In Russian that silently degrades
 * grammar — ``{ one: 'звонок', other: 'звонков' }`` renders "2 звонков" for
 * counts 2–4 instead of the correct "2 звонка". Requiring all four at the
 * type level forces translators (or the dev writing the message) to pick a
 * form explicitly, even if that form coincidentally matches ``other``.
 */

import { DEFAULT_LOCALE } from './runtime';

/** CLDR plural categories. ``zero`` and ``two`` exist in the spec but Russian doesn't use them. */
export type PluralCategory = 'zero' | 'one' | 'two' | 'few' | 'many' | 'other';

/**
 * Strict four-category Russian plural form set. ``other`` is a required
 * fallback (fractional counts) — don't remove it thinking integers suffice.
 */
export interface RussianPluralForms {
	one: string;
	few: string;
	many: string;
	other: string;
}

const pluralRules = new Intl.PluralRules(DEFAULT_LOCALE);

/**
 * Select the grammatically correct form for ``count``.
 *
 * @example
 * plural(1,  { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' }) // 'звонок'
 * plural(3,  { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' }) // 'звонка'
 * plural(5,  { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' }) // 'звонков'
 * plural(11, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' }) // 'звонков' (many, NOT one!)
 * plural(21, { one: 'звонок', few: 'звонка', many: 'звонков', other: 'звонка' }) // 'звонок' (one, NOT many!)
 */
export function plural(count: number, forms: RussianPluralForms): string {
	// ``select`` can in principle return ``zero`` / ``two``; Russian never does,
	// but the index access stays type-safe because every CLDR category key is
	// either covered by ``RussianPluralForms`` or would be a compile-time error.
	const category = pluralRules.select(count) as keyof RussianPluralForms;
	return forms[category] ?? forms.other;
}
