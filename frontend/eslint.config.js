import eslint from '@eslint/js';
import { defineConfig } from 'eslint/config';
import svelte from 'eslint-plugin-svelte';
import globals from 'globals';
import tseslint from 'typescript-eslint';

export default defineConfig(
	eslint.configs.recommended,
	tseslint.configs.recommended,
	svelte.configs['flat/recommended'],
	{
		languageOptions: {
			globals: {
				...globals.browser,
				...globals.node
			}
		}
	},
	// Shared rules for all TypeScript-parsed files
	{
		files: ['**/*.ts', '**/*.svelte.ts', '**/*.svelte'],
		rules: {
			'no-empty': ['error', { allowEmptyCatch: true }],
			'@typescript-eslint/no-unused-vars': [
				'error',
				{ argsIgnorePattern: '^_', varsIgnorePattern: '^_', caughtErrorsIgnorePattern: '^_' }
			],
			'@typescript-eslint/no-explicit-any': 'warn',
			'@typescript-eslint/consistent-type-imports': [
				'error',
				{ prefer: 'type-imports', fixStyle: 'inline-type-imports', disallowTypeAnnotations: false }
			],
			'no-console': ['warn', { allow: ['warn', 'error'] }],
			'prefer-const': 'error',
			'no-var': 'error',
			eqeqeq: ['error', 'always'],
			'svelte/no-navigation-without-resolve': 'off',
			// Guard against accidentally reintroducing the paraglide-based i18n.
			// Plain TS module under ``src/lib/i18n/`` is the only supported surface.
			'no-restricted-imports': [
				'error',
				{
					patterns: [
						{
							group: ['#lib/paraglide/*', '#lib/paraglide'],
							message: 'Import from #lib/i18n/ instead — paraglide was removed.'
						},
						{
							group: ['@inlang/*'],
							message: 'Inlang/paraglide was removed; use #lib/i18n/ helpers.'
						}
					]
				}
			]
		}
	},
	// .svelte.ts rune files — eslint-plugin-svelte intercepts these
	// but needs the TypeScript parser explicitly configured
	{
		files: ['**/*.svelte.ts'],
		languageOptions: {
			parserOptions: {
				parser: tseslint.parser
			}
		}
	},
	// Svelte components — only the rules that genuinely differ from .ts
	{
		files: ['**/*.svelte'],
		languageOptions: {
			parserOptions: {
				parser: tseslint.parser
			}
		},
		rules: {
			// $props() destructuring must use let, not const
			'prefer-const': 'off',
			// $bindable() defaults are valid assignments in Svelte 5
			'no-useless-assignment': 'off',
			// Snippet types use import('svelte').Snippet which triggers the rule
			'@typescript-eslint/consistent-type-imports': 'off',
			'svelte/no-at-html-tags': 'warn',
			'svelte/require-each-key': 'warn',
			'svelte/prefer-svelte-reactivity': 'off',
			// Enforce semantic theme colors over raw Tailwind colors
			'no-restricted-syntax': [
				'warn',
				{
					selector:
						'Literal[value=/\\b(bg|text|border|ring)-(red|green|blue|yellow|orange|pink|rose|emerald|teal|cyan|indigo|violet|purple|fuchsia|lime|amber|sky)-\\d+\\b/]',
					message:
						'Avoid raw Tailwind colors. Use semantic theme colors instead: bg-primary, bg-success, bg-error, bg-warning, bg-info, bg-muted, etc. See app.css for available theme colors.'
				}
			]
		}
	},
	{
		ignores: [
			'.svelte-kit/**',
			'build/**',
			'node_modules/**',
			'coverage/**',
			'*.config.js',
			'*.config.ts',
			'static/audio-capture-processor.js',
			// Auto-generated API client (openapi-ts output) — regenerated on every
			// backend schema change, so hand-fixing its 'any' types is wasted effort.
			// Moved from the deprecated ``.eslintignore`` (ESLint 9+ no longer reads it).
			'src/lib/api/generated/**'
		]
	}
);
