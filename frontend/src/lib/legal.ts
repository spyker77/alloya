// Canonical source for the company's legal identifiers. Update here when
// registration data is finalised; the contacts page, the email footers
// (manually mirrored in backend templates), and any future legal-doc
// rendering all read from this one constant.
//
// Email templates duplicate `ADDRESS` verbatim — they cannot import this
// module from Jinja, so when you change the value here, also update:
//   backend/src/templates/email/password_reset.html
//   backend/src/templates/email/call_details.html
//   backend/src/templates/email/invitation.html
//   backend/src/templates/email/erasure_confirmation.html
//   backend/src/templates/email/daily_digest.html
export const LEGAL = {
	ENTITY_NAME: 'ООО «Аллоя»',
	INN: 'уточняется',
	KPP: 'уточняется',
	OGRN: 'уточняется',
	ADDRESS: 'Санкт-Петербург'
} as const;
