import { env } from '$env/dynamic/public';

export const LEGAL = {
	ENTITY_NAME: env.PUBLIC_LEGAL_ENTITY_NAME || 'аллоя',
	INN: env.PUBLIC_LEGAL_ENTITY_INN || 'уточняется',
	OGRNIP: env.PUBLIC_LEGAL_ENTITY_OGRNIP || 'уточняется'
} as const;
