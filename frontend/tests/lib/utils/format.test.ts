import { describe, it, expect } from 'vitest';

import { formatFileSize, toGraphemes } from '#lib/utils/index.js';

describe('formatFileSize', () => {
	it.each([
		[0, '0 B'],
		[512, '512 B'],
		[1023, '1023 B'],
		[1024, '1.0 KB'],
		[1536, '1.5 KB'],
		[350 * 1024, '350.0 KB'],
		[1024 * 1024, '1.0 MB'],
		[1.3 * 1024 * 1024, '1.3 MB'],
		[2.5 * 1024 * 1024 * 1024, '2.5 GB']
	])('formatFileSize(%d) → %s', (bytes, expected) => {
		expect(formatFileSize(bytes)).toBe(expected);
	});
});

describe('toGraphemes', () => {
	it('splits plain text one character per element', () => {
		expect(toGraphemes('Сводка')).toEqual(['С', 'в', 'о', 'д', 'к', 'а']);
	});

	it('keeps a surrogate-pair emoji as one element', () => {
		expect(toGraphemes('a👋b')).toEqual(['a', '👋', 'b']);
	});

	it('keeps a skin-tone (modifier) emoji as one grapheme, unlike a code-point split', () => {
		expect(toGraphemes('👋🏽')).toEqual(['👋🏽']); // wave + skin-tone modifier = 2 code points, 1 cluster
		expect(Array.from('👋🏽').length).toBe(2); // the old code-point split it wrongly deleted in two steps
	});

	it('keeps a ZWJ family emoji as one grapheme', () => {
		expect(toGraphemes('👨‍👩‍👧')).toHaveLength(1);
	});

	it('returns an empty array for an empty string', () => {
		expect(toGraphemes('')).toEqual([]);
	});
});
