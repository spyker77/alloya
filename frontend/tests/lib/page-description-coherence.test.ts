import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import * as m from '$lib/i18n/messages-dashboard';

const DESCRIPTIONS: Array<[string, () => string]> = [
	['calls', m.calls_subtitle],
	['live', m.live_subtitle],
	['assistants', m.assistants_subtitle],
	['teams', m.teams_subtitle],
	['campaigns', m.campaigns_subtitle],
	['numbers', m.numbers_subtitle],
	['knowledge', m.knowledge_description],
	['integrations', m.integrations_subtitle],
	['settings', m.settings_subtitle],
	['assistants/new', m.assistants_createassistantsubtitle],
	['assistants/[id]', m.assistants_editassistantdesc],
	['teams/new', m.teams_createsubtitle],
	['teams/[id]', m.teams_editsubtitle],
	['campaigns/new', m.campaigns_form_subtitle],
	['campaigns/[id] (edit)', m.campaigns_editcampaign],
	['campaigns/[id] (view)', m.campaigns_viewcampaign],
	['calls/[id]', m.calls_details_callinformation]
];

const EMPTY_OPENERS = /^(Управление|Просмотр|Настройка|Список|Работа с)\s/u;

describe('dashboard page description coherence', () => {
	it('covers every page description', () => {
		expect(DESCRIPTIONS.length).toBeGreaterThanOrEqual(17);
	});

	it('never opens with a word that restates the title', () => {
		const offenders = DESCRIPTIONS.filter(([, fn]) => EMPTY_OPENERS.test(fn())).map(([page, fn]) => `${page}: ${fn()}`);

		expect(offenders).toEqual([]);
	});

	it('is one sentence closed with a period', () => {
		for (const [page, fn] of DESCRIPTIONS) {
			const text = fn();
			expect(text, page).toMatch(/\.$/);
			expect(text.slice(0, -1), page).not.toMatch(/\.\s/);
		}
	});

	it('stays short enough to read at a glance', () => {
		for (const [page, fn] of DESCRIPTIONS) {
			expect(fn().split(/\s+/).length, `${page}: ${fn()}`).toBeLessThanOrEqual(9);
		}
	});
});

describe('settings card descriptions', () => {
	it('pairs every CardTitle with a CardDescription', () => {
		const dir = resolve(__dirname, '../../src/lib/components/settings');
		const files = readdirSync(dir).filter((name) => name.endsWith('Tab.svelte'));
		expect(files.length).toBeGreaterThanOrEqual(5);

		const offenders = files
			.map((name) => {
				const src = readFileSync(join(dir, name), 'utf8');
				const titles = (src.match(/<CardTitle>/g) ?? []).length;
				const descriptions = (src.match(/<CardDescription>/g) ?? []).length;
				return titles > descriptions ? `${name}: ${titles} titles, ${descriptions} descriptions` : '';
			})
			.filter(Boolean);

		expect(offenders).toEqual([]);
	});
});
