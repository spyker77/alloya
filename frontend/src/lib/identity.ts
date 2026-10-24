import { PUBLIC_EMAIL_DOMAIN, PUBLIC_BASE_URL, PUBLIC_BRAND_NAME_RU, PUBLIC_BRAND_NAME_LATIN } from '$app/env/public';

const DOMAIN = PUBLIC_EMAIL_DOMAIN || 'alloya.ru';
const BASE_URL = PUBLIC_BASE_URL || 'https://alloya.ru';

export const CONTACTS = {
	SUPPORT_EMAIL: `support@${DOMAIN}`,
	PARTNERS_EMAIL: `partners@${DOMAIN}`,
	BILLING_EMAIL: `billing@${DOMAIN}`,
	PRIVACY_EMAIL: `privacy@${DOMAIN}`,
	SECURITY_EMAIL: `security@${DOMAIN}`,
	CEO_TELEGRAM_URL: 'https://t.me/ePokatashkin',
	CTO_TELEGRAM_URL: 'https://t.me/spyker77',
	LINKEDIN_URL: 'https://www.linkedin.com/company/%D0%B0%D0%BB%D0%BB%D0%BE%D1%8F',
	TELEGRAM_BOT_URL: 'https://t.me/alloya_ai_bot'
} as const;

export const BRAND = {
	NAME_RU: PUBLIC_BRAND_NAME_RU || 'аллоя',
	NAME_LATIN: PUBLIC_BRAND_NAME_LATIN || 'alloya',
	DOMAIN,
	URL: BASE_URL
} as const;

export const INTERNAL = {
	DEMO_EMAIL: `demo@${DOMAIN}`
} as const;
