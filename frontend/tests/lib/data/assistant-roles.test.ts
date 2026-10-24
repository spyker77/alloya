import { describe, it, expect } from 'vitest';
import { ASSISTANT_ROLES, getRoleByBackendKey, getRoleBySlug } from '#lib/data/assistant-roles.js';

describe('ASSISTANT_ROLES', () => {
	it('contains 9 roles', () => {
		expect(ASSISTANT_ROLES).toHaveLength(9);
	});

	it('has unique slugs', () => {
		const slugs = ASSISTANT_ROLES.map((r) => r.slug);
		expect(new Set(slugs).size).toBe(slugs.length);
	});

	it('has unique backend keys', () => {
		const keys = ASSISTANT_ROLES.map((r) => r.backendKey);
		expect(new Set(keys).size).toBe(keys.length);
	});

	it('has unique i18n keys', () => {
		const keys = ASSISTANT_ROLES.map((r) => r.i18nKey);
		expect(new Set(keys).size).toBe(keys.length);
	});

	it('every role has a Tailwind bg- color class', () => {
		for (const role of ASSISTANT_ROLES) {
			expect(role.colorClass).toMatch(/^bg-\w+-\d+$/);
		}
	});

	it('every relatedRoles slug exists in the role list', () => {
		const allSlugs = new Set(ASSISTANT_ROLES.map((r) => r.slug));
		for (const role of ASSISTANT_ROLES) {
			for (const related of role.relatedRoles) {
				expect(allSlugs.has(related), `${role.slug} references unknown related role "${related}"`).toBe(true);
			}
		}
	});

	it('no role lists itself in relatedRoles', () => {
		for (const role of ASSISTANT_ROLES) {
			expect(role.relatedRoles).not.toContain(role.slug);
		}
	});

	it('starts with "custom" as the first role', () => {
		expect(ASSISTANT_ROLES[0].slug).toBe('custom');
	});
});

describe('getRoleBySlug', () => {
	it.each(ASSISTANT_ROLES.map((r) => [r.slug, r.backendKey]))(
		'getRoleBySlug(%j) → backendKey %j',
		(slug, backendKey) => {
			const role = getRoleBySlug(slug);
			expect(role).toBeDefined();
			expect(role!.backendKey).toBe(backendKey);
		}
	);

	it.each(['nonexistent', '', 'CUSTOM', 'support_agent'])('returns undefined for invalid slug %j', (slug) => {
		expect(getRoleBySlug(slug)).toBeUndefined();
	});
});

describe('getRoleByBackendKey', () => {
	it.each(ASSISTANT_ROLES.map((r) => [r.backendKey, r.slug]))(
		'getRoleByBackendKey(%j) → slug %j',
		(backendKey, slug) => {
			expect(getRoleByBackendKey(backendKey).slug).toBe(slug);
		}
	);

	it.each(['', 'nonexistent', 'SALES_AGENT', 'sales-agent'])(
		'falls back to the custom role for unknown backend key %j',
		(backendKey) => {
			// Contract: every workspace assistant must resolve to *some* role
			// so the UI can pick a color/icon. Custom is the safe default.
			expect(getRoleByBackendKey(backendKey).slug).toBe('custom');
		}
	);
});
