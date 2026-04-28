import { defineConfig } from '@hey-api/openapi-ts';

// Hey API codegen config. Consumes the committed ``openapi.json`` (produced
// by ``make generate-api``) and emits a typed SDK into ``src/lib/api/generated``.
// The output directory is gitignored — regenerated on every ``npm run build``
// / ``dev`` / ``check`` via the ``generate:api`` script.
export default defineConfig({
	input: './openapi.json',
	output: {
		path: './src/lib/api/generated',
		// Prettier formats the generated SDK; ESLint is intentionally NOT in the
		// post-processor list — ``eslint.config.js`` globally ignores
		// ``src/lib/api/generated/**`` (its ``any`` surface is regenerated on
		// every backend change, so hand-fixing would be wasted effort). Running
		// ESLint here under that ignore would error with "all patterns ignored".
		postProcess: ['prettier']
	},
	plugins: [
		// Interceptors (auth refresh, Pydantic 422 parsing) are attached
		// to the generated ``client`` imperatively from ``$lib/api/client.ts``.
		'@hey-api/client-fetch',
		'@hey-api/typescript',
		{
			name: '@hey-api/sdk',
			// Return payload directly — the client throws on non-2xx (see
			// ``$lib/api/client.ts``), so callers never inspect the wrapper.
			responseStyle: 'data'
		}
	]
});
