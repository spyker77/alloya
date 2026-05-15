import { env } from '$env/dynamic/public';

export const LEGAL = {
	ENTITY_NAME: env.PUBLIC_LEGAL_ENTITY_NAME || 'ООО «Аллоя»',
	INN: env.PUBLIC_LEGAL_ENTITY_INN || 'уточняется',
	KPP: env.PUBLIC_LEGAL_ENTITY_KPP || 'уточняется',
	OGRN: env.PUBLIC_LEGAL_ENTITY_OGRN || 'уточняется',
	ADDRESS: env.PUBLIC_LEGAL_ENTITY_ADDRESS || 'Санкт-Петербург'
} as const;
