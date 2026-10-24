import { describe, expect, it } from 'vitest';

import { needsEmailVerification } from '#lib/components/ui/verify-banner/helpers.js';
import { createMockUser } from '../../../../setup';

describe('needsEmailVerification', () => {
	it('asks an authenticated user with no stamp to confirm', () => {
		expect(needsEmailVerification(createMockUser({ email_verified_at: null }), true)).toBe(true);
	});

	it('stays silent once the address is confirmed', () => {
		expect(needsEmailVerification(createMockUser({ email_verified_at: '2026-08-12T10:00:00Z' }), true)).toBe(false);
	});

	it('never flashes while the session is still loading or signed out', () => {
		expect(needsEmailVerification(null, false)).toBe(false);
		expect(needsEmailVerification(createMockUser({ email_verified_at: null }), false)).toBe(false);
	});

	it('treats an empty stamp as unproven, not as verified', () => {
		expect(needsEmailVerification(createMockUser({ email_verified_at: '' }), true)).toBe(true);
	});
});
