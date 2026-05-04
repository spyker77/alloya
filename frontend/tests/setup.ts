import { vi, beforeEach, afterEach } from 'vitest';
import type { UserResponse } from '$lib/api/generated';

beforeEach(() => {
	vi.clearAllMocks();
});

afterEach(() => {
	vi.restoreAllMocks();
});

export function createMockUser(overrides: Partial<UserResponse> = {}): UserResponse {
	return {
		id: `user-${Math.random().toString(36).slice(2, 11)}`,
		email: `test-${Date.now()}@example.com`,
		name: 'Test User',
		is_active: true,
		workspace_id: `workspace-${Math.random().toString(36).slice(2, 11)}`,
		workspace_role: 'owner',
		last_login_at: new Date().toISOString(),
		test_call_number: null,
		created_at: new Date().toISOString(),
		updated_at: new Date().toISOString(),
		...overrides
	};
}
