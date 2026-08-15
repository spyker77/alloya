import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const UI_DIR = resolve(__dirname, '../../src/lib/components/ui');
const SINK = readFileSync(resolve(__dirname, '../../src/routes/dashboard/kitchen-sink/+page.svelte'), 'utf8');

const EXCLUDED: Record<string, string> = {
	'bottom-tab-bar': 'reads the router and live route state; visible on every mobile dashboard page',
	'command-palette': 'portal plus global hotkey plus focus trap; cannot sit inline in a gallery',
	'confirm-dialog': 'interactive overlay; opening it inline hijacks the page',
	dialog: 'interactive overlay; opening it inline hijacks the page',
	'markdown-editor': 'heavy editor; the knowledge page is its home',
	'mobile-sort-selector': 'wraps table sort state; exercised on every list page',
	'navigation-progress': 'fires only during route transitions',
	'trial-banner': 'store-driven wrapper; its layout lives in notice-banner, which the gallery shows',
	'verify-banner': 'store-driven wrapper; its layout lives in notice-banner, which the gallery shows',
	'voice-orb': 'canvas brand element; the voice audition studio is its gallery'
};

describe('kitchen sink completeness', () => {
	const components = readdirSync(UI_DIR, { withFileTypes: true })
		.filter((entry) => entry.isDirectory())
		.map((entry) => entry.name);

	it('shows every ui component or names the reason it is absent', () => {
		const missing = components.filter((name) => !SINK.includes(`$lib/components/ui/${name}'`) && !(name in EXCLUDED));

		expect(missing).toEqual([]);
	});

	it('keeps no stale exclusions', () => {
		const stale = Object.keys(EXCLUDED).filter(
			(name) => SINK.includes(`$lib/components/ui/${name}'`) || !components.includes(name)
		);

		expect(stale).toEqual([]);
	});
});
