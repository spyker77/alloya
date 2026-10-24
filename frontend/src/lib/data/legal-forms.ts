import type { CountryCodeEnum, LegalFormEnum } from '#lib/api/generated/index.js';

export const LEGAL_FORMS_BY_COUNTRY: Record<CountryCodeEnum, LegalFormEnum[]> = {
	RU: ['ru_llc', 'ru_ip', 'ru_jsc', 'ru_nonprofit'],
	BY: ['by_llc', 'by_ip', 'by_unitary'],
	KZ: ['kz_llp', 'kz_ip', 'kz_jsc']
};

const INDIVIDUAL_LEGAL_FORMS = new Set<LegalFormEnum>(['ru_ip', 'by_ip', 'kz_ip']);

export function isIndividualLegalForm(form: string): boolean {
	return INDIVIDUAL_LEGAL_FORMS.has(form as LegalFormEnum);
}
