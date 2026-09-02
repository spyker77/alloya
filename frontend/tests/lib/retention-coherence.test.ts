import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const BACKEND = readFileSync(resolve(__dirname, '../../../backend/src/services/retention.py'), 'utf8');
const COMPLIANCE = readFileSync(resolve(__dirname, '../../../COMPLIANCE.md'), 'utf8');
const FORMAL_POLICY = readFileSync(resolve(__dirname, '../../../legal/personal-data-processing-policy.md'), 'utf8');
const WEBSITE_POLICY = readFileSync(resolve(__dirname, '../../src/lib/i18n/messages-website.ts'), 'utf8');

function exportBlock(name: string, nextName: string): string {
	const start = WEBSITE_POLICY.indexOf(`export const ${name}`);
	const end = WEBSITE_POLICY.indexOf(`export const ${nextName}`, start);
	expect(start, `${name} must exist`).toBeGreaterThanOrEqual(0);
	expect(end, `${nextName} must follow ${name}`).toBeGreaterThan(start);
	return WEBSITE_POLICY.slice(start, end);
}

describe('retention policy coherence', () => {
	it('keeps the implemented demo-call TTL aligned across public and internal policy', () => {
		const implementedDays = Number(BACKEND.match(/DEMO_CALL_RETENTION_DAYS\s*=\s*(\d+)/)?.[1]);
		const demoSection = exportBlock('website_legal_privacy_democalls_content', 'website_legal_privacy_democalls_title');
		const retentionSection = exportBlock(
			'website_legal_privacy_retention_content',
			'website_legal_privacy_retention_title'
		);
		const formalDemoRow = FORMAL_POLICY.split('\n').find((line) => line.includes('демо-режим')) ?? '';
		const complianceDemoRow = COMPLIANCE.split('\n').find((line) => line.includes('Демо-звонки')) ?? '';

		expect(implementedDays).toBeGreaterThan(0);
		for (const surface of [demoSection, retentionSection, formalDemoRow, complianceDemoRow]) {
			expect(surface).toContain(String(implementedDays));
		}
		expect(demoSection).not.toMatch(/автоматически уничтожаются[^.]*через 24/i);
	});
});
