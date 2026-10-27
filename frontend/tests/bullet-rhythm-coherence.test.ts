import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';
import * as messages from '#lib/i18n/messages-website.js';

const WEBSITE = readFileSync(resolve(__dirname, '../src/lib/i18n/messages-website.ts'), 'utf8');

const BULLET_RE = /export const (website_\w*_f\d) = \(\): string =>\s*'([^']*)'/g;
const PAGE_RE = /^website_(?:verticals_|assistants_roles_)(\w+?)_(?:usecases_)?(?:uc\d|features)_f(\d)$/;

const WORD_CEILING = 12;
const EM_DASH_BUDGET = 8;

interface Bullet {
	key: string;
	page: string;
	slot: string;
	text: string;
}

function bullets(): Bullet[] {
	return [...WEBSITE.matchAll(BULLET_RE)].flatMap(([, key, text]) => {
		const parts = key.match(PAGE_RE);
		return parts ? [{ key, page: parts[1], slot: parts[2], text }] : [];
	});
}

function payoffs(): Bullet[] {
	return bullets().filter((bullet) => bullet.slot === '3');
}

describe('bullet rhythm', () => {
	it('reads the feature bullets the guard is meant to cover', () => {
		const keys = Object.keys(messages).filter((key) => PAGE_RE.test(key));
		expect(keys.length).toBeGreaterThan(0);
		expect(
			bullets()
				.map(({ key }) => key)
				.sort()
		).toEqual(keys.sort());
	});

	it('writes bullets as fragments, never sentences', () => {
		const offenders = bullets()
			.filter((bullet) => /[.!?]$/.test(bullet.text))
			.map((bullet) => `${bullet.key}: «${bullet.text}»`);

		expect(offenders).toEqual([]);
	});

	it('keeps every bullet inside the scannable length the site reads at', () => {
		const offenders = bullets()
			.filter((bullet) => bullet.text.split(/\s+/).length > WORD_CEILING)
			.map((bullet) => `${bullet.key}: ${bullet.text.split(/\s+/).length} words — «${bullet.text}»`);

		expect(offenders).toEqual([]);
	});

	it('keeps the em-dash pivot a rare device rather than a template', () => {
		const withDash = bullets().filter((bullet) => bullet.text.includes('—'));

		expect(withDash.length).toBeLessThanOrEqual(EM_DASH_BUDGET);
	});

	it('never ships the same bullet twice', () => {
		const seen = new Map<string, string[]>();
		for (const bullet of bullets()) {
			seen.set(bullet.text, [...(seen.get(bullet.text) ?? []), bullet.key]);
		}
		const offenders = [...seen.entries()]
			.filter(([, keys]) => keys.length > 1)
			.map(([text, keys]) => `«${text}» on ${keys.join(', ')}`);

		expect(offenders).toEqual([]);
	});

	it('varies how the payoff opens so one page never reads as one mould', () => {
		const byPage = new Map<string, Bullet[]>();
		for (const bullet of payoffs()) {
			byPage.set(bullet.page, [...(byPage.get(bullet.page) ?? []), bullet]);
		}
		const offenders = [...byPage.entries()].flatMap(([page, group]) => {
			const opens = new Map<string, string[]>();
			for (const bullet of group) {
				const word = bullet.text.split(/\s+/)[0].toLowerCase();
				opens.set(word, [...(opens.get(word) ?? []), bullet.text]);
			}
			return [...opens.entries()]
				.filter(([, texts]) => texts.length > 1)
				.map(([word, texts]) => `${page}: ${texts.length} payoffs open with «${word}» — ${texts.join(' / ')}`);
		});

		expect(offenders).toEqual([]);
	});
});
