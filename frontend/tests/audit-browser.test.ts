import { describe, expect, it } from 'vitest';
import { AUDIT_PROFILES, auditSettings, verifyInputMode, verifyViewportWidth } from '../scripts/audit-browser.mjs';

const MOUSE = { coarse: false, fine: true, hover: true, touchPoints: 0 };
const TOUCH = { coarse: true, fine: false, hover: false, touchPoints: 1 };

describe('browser audit input evidence', () => {
	it('rejects a narrow mouse browser as phone or wide-tablet evidence', () => {
		expect(() => verifyInputMode(MOUSE, AUDIT_PROFILES.desktop)).not.toThrow();
		for (const profile of [AUDIT_PROFILES.phone, AUDIT_PROFILES.tablet]) {
			expect(() => verifyInputMode(MOUSE, profile)).toThrow('Input emulation mismatch');
			expect(() => verifyInputMode(TOUCH, profile)).not.toThrow();
			expect(() => verifyInputMode({ ...TOUCH, touchPoints: 0 }, profile)).not.toThrow();
			for (const key of ['coarse', 'fine', 'hover'] as const) {
				expect(() => verifyInputMode({ ...TOUCH, [key]: MOUSE[key] }, profile)).toThrow('Input emulation mismatch');
			}
		}
	});

	it('rejects a scaled desktop layout reported as a phone viewport', () => {
		expect(() => verifyViewportWidth(390, 390)).not.toThrow();
		expect(() => verifyViewportWidth(1024, 1024)).not.toThrow();
		for (const actual of [980, 1024, NaN]) {
			expect(() => verifyViewportWidth(actual, 390)).toThrow('Layout viewport mismatch');
		}
	});

	it('selects explicit engine and input profiles without silently accepting unsupported configurations', () => {
		const selected = auditSettings({ AUDIT_BROWSER: 'webkit', AUDIT_PROFILE: 'tablet', AUDIT_COLOR_SCHEME: 'dark' });
		expect(selected).toEqual({
			engine: 'webkit',
			colorScheme: 'dark',
			profiles: [['tablet', { viewport: { width: 1024, height: 768 }, hasTouch: true, isMobile: true }]],
			launchOptions: {}
		});
		for (const env of [
			{ AUDIT_BROWSER: 'unknown' },
			{ AUDIT_PROFILE: 'toString' },
			{ AUDIT_PROFILE: 'iphone-duo' },
			{ AUDIT_COLOR_SCHEME: 'unknown' },
			{ AUDIT_BROWSER: 'webkit', AUDIT_CHROME: '/some/chrome' }
		])
			expect(() => auditSettings(env)).toThrow();
	});
});
