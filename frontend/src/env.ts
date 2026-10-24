import { defineEnvVars } from '@sveltejs/kit/env';

export const variables = defineEnvVars({
	BACKEND_URL: { schema: (input) => input ?? '' },
	INTERNAL_API_KEY: { schema: (input) => input ?? '' },
	PUBLIC_EMAIL_DOMAIN: { public: true, schema: (input) => input ?? '' },
	PUBLIC_BASE_URL: { public: true, schema: (input) => input ?? '' },
	PUBLIC_BRAND_NAME_RU: { public: true, schema: (input) => input ?? '' },
	PUBLIC_BRAND_NAME_LATIN: { public: true, schema: (input) => input ?? '' },
	PUBLIC_LEGAL_ENTITY_NAME: { public: true, schema: (input) => input ?? '' },
	PUBLIC_LEGAL_ENTITY_INN: { public: true, schema: (input) => input ?? '' },
	PUBLIC_LEGAL_ENTITY_OGRNIP: { public: true, schema: (input) => input ?? '' },
	PUBLIC_REGION: { public: true, schema: (input) => input ?? '' },
	PUBLIC_DEFAULT_CURRENCY: { public: true, schema: (input) => input ?? '' }
});
