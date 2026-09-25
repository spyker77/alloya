import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const ROOT = resolve(__dirname, '..');
const TESTS = resolve(ROOT, 'tests');
const ROUTE_FILES: Record<string, string[]> = {
	page: ['+page.svelte', '+page.ts', '+page.server.ts'],
	layout: ['+layout.svelte', '+layout.ts', '+layout.server.ts'],
	server: ['+server.ts'],
	error: ['+error.svelte']
};
const HELPER_SUFFIXES = ['-fake.ts', '-harness.ts', '-harness.svelte.ts'];

function files(dir: string): string[] {
	return readdirSync(dir).flatMap((name) => {
		const path = join(dir, name);
		return statSync(path).isDirectory() ? files(path) : [path];
	});
}

const suite = files(TESTS).filter((path) => !relative(TESTS, path).startsWith('manual/'));
const testFiles = suite.filter((path) => path.endsWith('.test.ts'));
const pascal = (name: string) =>
	name
		.split('-')
		.map((part) => part.charAt(0).toUpperCase() + part.slice(1))
		.join('');

function libOwner(test: string): string | null {
	const folder = join(ROOT, 'src', relative(TESTS, dirname(test)));
	const pieces = basename(test, '.test.ts').split('-');
	for (let size = pieces.length; size > 0; size--) {
		const name = pieces.slice(0, size).join('-');
		const candidates = [`${name}.ts`, `${name}.svelte.ts`, `${name}.svelte`, `${pascal(name)}.svelte`, name];
		const owner = candidates.map((candidate) => join(folder, candidate)).find((candidate) => existsSync(candidate));
		if (owner) return owner;
	}
	return null;
}

function routeOwner(test: string): string | null {
	const folder = join(ROOT, 'src', relative(TESTS, dirname(test)));
	const kind = basename(test, '.test.ts').split('-')[0];
	return (ROUTE_FILES[kind] ?? []).map((file) => join(folder, file)).find((path) => existsSync(path)) ?? null;
}

describe('the test suite mirrors the source it tests', () => {
	it('names every library test after the src/lib module, component or folder it tests', () => {
		const strays = testFiles.filter((path) => relative(TESTS, path).startsWith('lib/') && libOwner(path) === null);
		expect(strays.map((path) => relative(TESTS, path))).toEqual([]);
	});

	it('places every route test beside the mirrored route file it tests', () => {
		const strays = testFiles.filter((path) => relative(TESTS, path).startsWith('routes/') && routeOwner(path) === null);
		expect(strays.map((path) => relative(TESTS, path))).toEqual([]);
	});

	it('marks every shared test helper as a fake or a harness', () => {
		const unmarked = suite.filter(
			(path) =>
				!path.endsWith('.test.ts') &&
				relative(TESTS, path) !== 'setup.ts' &&
				!HELPER_SUFFIXES.some((suffix) => path.endsWith(suffix))
		);
		expect(unmarked.map((path) => relative(TESTS, path))).toEqual([]);
	});

	it('never imports one test module from another', () => {
		const imports = testFiles.flatMap((path) =>
			[
				...readFileSync(path, 'utf8').matchAll(/(?:from\s+|import\s*\(\s*|import\s+)['"]([^'"]+\.test(?:\.ts)?)['"]/g)
			].map((match) => `${relative(TESTS, path)} -> ${match[1]}`)
		);
		expect(imports).toEqual([]);
	});
});
