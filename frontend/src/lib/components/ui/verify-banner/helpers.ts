import type { UserResponse } from '$lib/api/generated';

export function needsEmailVerification(user: UserResponse | null, isAuthenticated: boolean): boolean {
	return isAuthenticated && user !== null && !user.email_verified_at;
}
