import { describe, expect, it } from 'vitest';

import * as mDashboard from '#lib/i18n/messages-dashboard.js';
import * as mLegal from '#lib/i18n/messages-legal.js';
import * as mShared from '#lib/i18n/messages-shared.js';
import * as mWebsite from '#lib/i18n/messages-website.js';

const m = { ...mShared, ...mDashboard, ...mWebsite, ...mLegal };

const CANARIES = {
	count: 42, // chosen to hit the ``few`` plural category (2|3|4 + not-teen)
	name: 'CANARY_STRING_x',
	value: 'CANARY_VALUE_y',
	date: 'CANARY_DATE_z'
} as const;

type MessageModule = typeof m;
type MessageKey = keyof MessageModule;

describe('messages smoke — all exports across buckets callable and return strings', () => {
	const entries = Object.entries(m) as Array<[MessageKey, MessageModule[MessageKey]]>;

	it('exports a plausible number of message functions', () => {
		expect(entries.length).toBeGreaterThan(2000);
		expect(entries.length).toBeLessThan(3000);
		expect(Object.keys(mWebsite).filter((key) => key.startsWith('website_legal_'))).toEqual([
			'website_legal_company_inn_label',
			'website_legal_company_ogrnip_label'
		]);
		expect(Object.keys(mLegal).every((key) => key.startsWith('website_legal_'))).toBe(true);
	});

	it.each(entries.map(([key, fn]) => [key, fn] as const))(
		'm.%s(...) returns a non-empty string without throwing',
		(_key, fn) => {
			let result: string;
			// eslint-disable-next-line @typescript-eslint/no-explicit-any
			const fnAny = fn as any;
			if (fnAny.length === 0) {
				result = fnAny();
			} else {
				result = fnAny(CANARIES);
			}
			expect(typeof result).toBe('string');
			expect(result.length).toBeGreaterThan(0);
		}
	);

	it('parameterised messages actually interpolate their argument', () => {
		expect(m.dashboard_avgpercall({ value: CANARIES.value })).toContain(CANARIES.value);
		expect(m.settings_renews_on({ date: CANARIES.date })).toContain(CANARIES.date);
		expect(m.common_calls_count({ count: CANARIES.count })).toContain(String(CANARIES.count));
		expect(m.dashboard_error_count({ count: CANARIES.count })).toContain(String(CANARIES.count));
	});

	it('partner track namespaces are complete for all three tiers', () => {
		const expectedSuffixes = ['name', 'requirement', 'perk1', 'perk2', 'perk3'];
		for (const tier of ['consultant', 'integrator', 'strategist']) {
			for (const suffix of expectedSuffixes) {
				expect(entries.some(([k]) => k === `website_partners_track_${tier}_${suffix}`)).toBe(true);
			}
		}
		expect(entries.some(([k]) => k === 'website_partners_track_share_lifetime')).toBe(true);
	});

	// Page-level h1 (`*_title`) and meta tag (`*_meta_title`) have no content peer; section titles do.
	const sectionTitleKey = (prefix: string, k: string): boolean =>
		k.startsWith(prefix) && k.endsWith('_title') && k !== `${prefix}title` && k !== `${prefix}meta_title`;

	it('partner agreement carries every section title with a matching content', () => {
		const prefix = 'website_legal_partneragreement_';
		const titles = entries.map(([k]) => k).filter((k) => sectionTitleKey(prefix, k));
		expect(titles.length).toBeGreaterThan(10);
		const orphans = titles.filter((t) => !entries.some(([k]) => k === t.replace(/_title$/, '_content')));
		expect(orphans).toEqual([]);
	});

	it('terms oferta carries every section title with a matching content', () => {
		const prefix = 'website_legal_terms_';
		const titles = entries.map(([k]) => k).filter((k) => sectionTitleKey(prefix, k));
		expect(titles.length).toBeGreaterThan(10);
		const orphans = titles.filter((t) => !entries.some(([k]) => k === t.replace(/_title$/, '_content')));
		expect(orphans).toEqual([]);
	});

	it('privacy policy carries every section title with a matching content', () => {
		const prefix = 'website_legal_privacy_';
		const titles = entries.map(([k]) => k).filter((k) => sectionTitleKey(prefix, k));
		expect(titles.length).toBeGreaterThan(10);
		const orphans = titles.filter((t) => !entries.some(([k]) => k === t.replace(/_title$/, '_content')));
		expect(orphans).toEqual([]);
	});
});
