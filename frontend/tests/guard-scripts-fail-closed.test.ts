import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const SCRIPTS = join(process.cwd(), 'scripts');
const MIN_GUARDS = 6;

function guardScripts(): string[] {
	return readdirSync(SCRIPTS).filter((name) => name.startsWith('detect-') && name.endsWith('.mjs'));
}

describe('guard scripts', () => {
	it('scans a real population', () => {
		expect(guardScripts().length).toBeGreaterThanOrEqual(MIN_GUARDS);
	});

	it('fail the same way on every machine, not only under CI', () => {
		const gated = guardScripts().filter((name) => readFileSync(join(SCRIPTS, name), 'utf8').includes('process.env.CI'));
		expect(gated).toEqual([]);
	});

	it('exit non-zero when they find something', () => {
		const silent = guardScripts().filter(
			(name) => !readFileSync(join(SCRIPTS, name), 'utf8').includes('process.exit(')
		);
		expect(silent).toEqual([]);
	});
});
