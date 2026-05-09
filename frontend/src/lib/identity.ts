export const CONTACTS = {
	SUPPORT_EMAIL: 'support@alloya.ru',
	PARTNERS_EMAIL: 'partners@alloya.ru',
	BILLING_EMAIL: 'billing@alloya.ru',
	PRIVACY_EMAIL: 'privacy@alloya.ru',
	SECURITY_EMAIL: 'security@alloya.ru',
	SUPPORT_PHONE: '+7 (495) 000-00-00'
} as const;

export const BRAND = {
	NAME_RU: 'аллоя',
	NAME_LATIN: 'alloya',
	DOMAIN: 'alloya.ru',
	URL: 'https://alloya.ru'
} as const;

// Dev/internal-only addresses. Never rendered to users; referenced from
// scripts and tooling. Linter accepts these alongside CONTACTS.
export const INTERNAL = {
	DEMO_EMAIL: 'demo@alloya.ru'
} as const;
