import { DEFAULT_LOCALE } from './runtime';

export type PluralCategory = 'zero' | 'one' | 'two' | 'few' | 'many' | 'other';

export interface RussianPluralForms {
	one: string;
	few: string;
	many: string;
	other: string;
}

const pluralRules = new Intl.PluralRules(DEFAULT_LOCALE);

export function plural(count: number, forms: RussianPluralForms): string {
	const category = pluralRules.select(count) as keyof RussianPluralForms;
	return forms[category] ?? forms.other;
}
