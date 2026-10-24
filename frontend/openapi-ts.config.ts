import { defineConfig } from '@hey-api/openapi-ts';

// Hey API codegen config. Consumes the committed ``openapi.json`` (produced
// by ``make generate-api``) and emits a typed SDK into ``src/lib/api/generated``.
// The output directory is gitignored — regenerated on every ``npm run build``
// / ``dev`` / ``check`` via the ``generate:api`` script.
export default defineConfig({
	input: './openapi.json',
	output: {
		path: './src/lib/api/generated',
		// Custom invocation: the built-in `'prettier'` preset reads
		// `.prettierignore` (which excludes this dir to keep `format:check` quiet),
		// so it would silently no-op. `/dev/null` bypasses the ignore at gen time.
		postProcess: [
			{
				name: 'Prettier',
				command: 'prettier',
				args: ['--write', '{{path}}', '--ignore-path', '/dev/null']
			}
		]
	},
	plugins: [
		// Interceptors (auth refresh, Pydantic 422 parsing) are attached
		// to the generated ``client`` imperatively from ``#lib/api/client.ts``.
		'@hey-api/client-fetch',
		{ name: '@hey-api/typescript', enums: 'javascript' },
		{
			name: '@hey-api/sdk',
			// Return payload directly — the client throws on non-2xx (see
			// ``#lib/api/client.ts``), so callers never inspect the wrapper.
			responseStyle: 'data'
		}
	]
});
