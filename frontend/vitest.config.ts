import { sveltekit } from '@sveltejs/kit/vite';
import { defineConfig } from 'vitest/config';

export default defineConfig({
	plugins: [sveltekit()],
	resolve: { conditions: ['browser'] },
	test: {
		include: ['tests/**/*.{test,spec}.{js,ts}'],
		environment: 'jsdom',
		pool: 'threads',
		fsModuleCache: !process.env.CI,
		setupFiles: ['tests/setup.ts'],
		coverage: {
			provider: 'v8',
			reportsDirectory: 'coverage',
			reporter: ['text', 'json', 'html', 'cobertura'],
			include: ['src/lib/**/*.{js,ts}'],
			exclude: ['src/lib/components/**/*.svelte', 'src/lib/api/generated/**'],
			thresholds: {
				statements: 80,
				branches: 80,
				functions: 80,
				lines: 80
			}
		}
	}
});
