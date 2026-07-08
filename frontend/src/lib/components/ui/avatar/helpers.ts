export const AVATAR_MAX_BYTES = 2 * 1024 * 1024;
export const AVATAR_ACCEPT = 'image/png,image/jpeg,image/webp';
const AVATAR_ACCEPT_TYPES = AVATAR_ACCEPT.split(',');

export function avatarInitial(name: string): string {
	const t = (name ?? '').trim();
	if (!t) return '?';
	return [...t][0].toUpperCase();
}

export function avatarBlendPct(seed: string): number {
	let h = 0;
	for (let i = 0; i < seed.length; i++) h = (h * 31 + seed.charCodeAt(i)) >>> 0;
	return h % 101;
}

export type AvatarFileError = 'toolarge' | 'unsupported';

export function validateAvatarFile(file: File): AvatarFileError | null {
	if (file.size > AVATAR_MAX_BYTES) return 'toolarge';
	if (!AVATAR_ACCEPT_TYPES.includes(file.type)) return 'unsupported';
	return null;
}
