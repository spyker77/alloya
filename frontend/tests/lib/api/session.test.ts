import { describe, expect, it } from 'vitest';
import { getActiveWorkspaceId } from '#lib/api/session.js';

function tokenWith(payload: Record<string, unknown>): string {
	const encoded = btoa(JSON.stringify(payload)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
	return `header.${encoded}.signature`;
}

describe('session workspace affinity', () => {
	it('reads a workspace id from a base64url JWT payload', () => {
		expect(getActiveWorkspaceId(tokenWith({ active_workspace_id: 'workspace-123' }))).toBe('workspace-123');
	});

	it.each([tokenWith({ scope: 'identity' }), tokenWith({ active_workspace_id: null }), 'malformed'])(
		'returns null when no usable workspace affinity is present',
		(token) => {
			expect(getActiveWorkspaceId(token)).toBe(null);
		}
	);
});
