import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const DASHBOARD = resolve(__dirname, '../../src/routes/dashboard');
const COMPONENTS = resolve(__dirname, '../../src/lib/components');

const NO_LOAD_NEEDED: Record<string, string> = {
	live: 'данные приходят по WebSocket из store, а не запросом при открытии',
	'kitchen-sink': 'dev-only галерея компонентов'
};

const FETCHES_ON_MOUNT: Record<string, string> = {
	'settings/AccountTab.svelte': 'вкладка настроек, а не страница',
	'settings/ApiKeysTab.svelte': 'вкладка настроек, а не страница',
	'settings/BillingTab.svelte': 'вкладка настроек, а не страница',
	'settings/NotificationsTab.svelte': 'вкладка настроек, а не страница',
	'settings/PartnerTab.svelte': 'вкладка настроек, а не страница'
};

function dashboardPages(): string[] {
	return readdirSync(DASHBOARD, { withFileTypes: true })
		.filter((e) => e.isDirectory() && !e.name.startsWith('[') && !e.name.startsWith('+'))
		.filter((e) => existsSync(join(DASHBOARD, e.name, '+page.svelte')))
		.map((e) => e.name);
}

function componentFiles(dir: string = COMPONENTS): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return componentFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('pages load their data before the first paint', () => {
	it('gives every dashboard page a +page.ts, or documents why it needs none', () => {
		const missing = dashboardPages()
			.filter((name) => !existsSync(join(DASHBOARD, name, '+page.ts')))
			.filter((name) => !(name in NO_LOAD_NEEDED));

		expect(missing).toEqual([]);
	});

	it('keeps no stale exemptions', () => {
		const pages = new Set(dashboardPages());
		expect(Object.keys(NO_LOAD_NEEDED).filter((n) => n !== 'kitchen-sink' && !pages.has(n))).toEqual([]);
	});

	it('never leaves a page-level component fetching unconditionally on mount', () => {
		const offenders = componentFiles()
			.filter((file) => /immediate:\s*true/.test(readFileSync(file, 'utf8')))
			.map((file) => file.replace(/\\/g, '/').split('/components/')[1])
			.filter((name) => !(name in FETCHES_ON_MOUNT));

		expect(offenders).toEqual([]);
	});
});
