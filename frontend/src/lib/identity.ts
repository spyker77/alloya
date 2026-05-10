export const CONTACTS = {
	SUPPORT_EMAIL: 'support@alloya.ru',
	PARTNERS_EMAIL: 'partners@alloya.ru',
	BILLING_EMAIL: 'billing@alloya.ru',
	PRIVACY_EMAIL: 'privacy@alloya.ru',
	SECURITY_EMAIL: 'security@alloya.ru',
	CEO_TELEGRAM_URL: 'https://t.me/ePokatashkin',
	CTO_TELEGRAM_URL: 'https://t.me/spyker77'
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
