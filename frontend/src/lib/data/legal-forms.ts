import type { CountryCodeEnum, LegalFormEnum } from '$lib/api/generated';

// Mirrors backend src/utils/legal_forms.py. A workspace may only pick forms
// for its own country; the backend re-validates this on upsert.
export const LEGAL_FORMS_BY_COUNTRY: Record<CountryCodeEnum, LegalFormEnum[]> = {
	RU: ['ru_llc', 'ru_ip', 'ru_jsc', 'ru_nonprofit'],
	BY: ['by_llc', 'by_ip', 'by_unitary'],
	KZ: ['kz_llp', 'kz_ip', 'kz_jsc']
};

// Sole-proprietor forms: personal tax id, no KPP / org-OGRN rules.
const INDIVIDUAL_LEGAL_FORMS = new Set<LegalFormEnum>(['ru_ip', 'by_ip', 'kz_ip']);

export function isIndividualLegalForm(form: string): boolean {
	return INDIVIDUAL_LEGAL_FORMS.has(form as LegalFormEnum);
}
