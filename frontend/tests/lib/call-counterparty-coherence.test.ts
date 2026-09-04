import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');
const RAW_NUMBER_HOME = 'routes/dashboard/calls/+page.svelte';

function svelteFiles(dir: string = SRC): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('a call shows the other party, never the number the workspace answered on', () => {
	it('reads the counterparty through callCounterparty outside the CSV export', () => {
		const offenders = svelteFiles()
			.map((path) => ({ path: relative(SRC, path).replace(/\\/g, '/'), text: readFileSync(path, 'utf8') }))
			.filter(({ path }) => path !== RAW_NUMBER_HOME)
			.filter(({ text }) => /\.called_number/.test(text))
			.map(({ path }) => path);

		expect(
			offenders,
			'called_number is the workspace own line on an incoming call — callCounterparty($lib/utils/conversation) picks the party the operator wants to see'
		).toEqual([]);
	});
});
