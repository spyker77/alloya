import { describe, expect, it } from 'vitest';

import {
	AVATAR_MAX_BYTES,
	avatarBlendPct,
	avatarInitial,
	validateAvatarFile
} from '#lib/components/ui/avatar/helpers.js';

describe('avatarInitial', () => {
	it('takes the first letter, uppercased', () => {
		expect(avatarInitial('Мария из продаж')).toBe('М');
		expect(avatarInitial('иван')).toBe('И');
		expect(avatarInitial('boris')).toBe('B');
	});

	it('trims leading whitespace before taking the initial', () => {
		expect(avatarInitial('   Нина')).toBe('Н');
		expect(avatarInitial('\t\nАлекс')).toBe('А');
	});

	it('falls back to "?" for empty / whitespace-only / nullish', () => {
		expect(avatarInitial('')).toBe('?');
		expect(avatarInitial('   ')).toBe('?');
		// @ts-expect-error — runtime guard for a null slipping through
		expect(avatarInitial(null)).toBe('?');
		// @ts-expect-error — runtime guard for undefined
		expect(avatarInitial(undefined)).toBe('?');
	});

	it('is grapheme-safe for emoji / surrogate pairs (no broken half-char)', () => {
		expect(avatarInitial('👍 отлично')).toBe('👍');
		expect(avatarInitial('😀')).toBe('😀');
	});

	it('handles a single character', () => {
		expect(avatarInitial('a')).toBe('A');
		expect(avatarInitial('Я')).toBe('Я');
	});
});

describe('avatarBlendPct', () => {
	it('is deterministic for the same seed', () => {
		expect(avatarBlendPct('abc-123')).toBe(avatarBlendPct('abc-123'));
		expect(avatarBlendPct('Мария')).toBe(avatarBlendPct('Мария'));
	});

	it('always returns an integer in 0..100', () => {
		for (const s of ['', 'a', 'Мария', 'a-very-long-uuid-like-0000-1111-2222', '👍', 'zzzzzzzzzzzzzz']) {
			const p = avatarBlendPct(s);
			expect(Number.isInteger(p)).toBe(true);
			expect(p).toBeGreaterThanOrEqual(0);
			expect(p).toBeLessThanOrEqual(100);
		}
	});

	it('maps the empty seed to 0', () => {
		expect(avatarBlendPct('')).toBe(0);
	});

	it('spreads distinct seeds across more than one value', () => {
		const ids = ['id-1', 'id-2', 'id-3', 'id-4', 'id-5', 'id-6', 'id-7', 'id-8'];
		expect(new Set(ids.map(avatarBlendPct)).size).toBeGreaterThan(1);
	});
});

describe('validateAvatarFile', () => {
	const mk = (type: string, size: number): File => {
		const f = new File(['x'], 'a', { type });
		Object.defineProperty(f, 'size', { value: size });
		return f;
	};

	it('accepts png / jpeg / webp within the size limit', () => {
		expect(validateAvatarFile(mk('image/png', 1000))).toBeNull();
		expect(validateAvatarFile(mk('image/jpeg', 1000))).toBeNull();
		expect(validateAvatarFile(mk('image/webp', 1000))).toBeNull();
	});

	it('accepts a file exactly at the limit (boundary is inclusive)', () => {
		expect(validateAvatarFile(mk('image/png', AVATAR_MAX_BYTES))).toBeNull();
	});

	it('rejects a file one byte over the limit', () => {
		expect(validateAvatarFile(mk('image/png', AVATAR_MAX_BYTES + 1))).toBe('toolarge');
	});

	it('rejects unsupported types', () => {
		expect(validateAvatarFile(mk('image/gif', 100))).toBe('unsupported');
		expect(validateAvatarFile(mk('application/pdf', 100))).toBe('unsupported');
		expect(validateAvatarFile(mk('', 100))).toBe('unsupported');
	});

	it('checks size before type — oversized wrong-type reports "toolarge"', () => {
		expect(validateAvatarFile(mk('image/gif', AVATAR_MAX_BYTES + 1))).toBe('toolarge');
	});
});
