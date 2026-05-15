import { env } from '$env/dynamic/public';

export const REGION = {
	COUNTRY_CODE: env.PUBLIC_REGION || 'RU',
	DEFAULT_CURRENCY: env.PUBLIC_DEFAULT_CURRENCY || 'RUB'
} as const;
