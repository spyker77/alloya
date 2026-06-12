import { describe, it, expect } from 'vitest';

import { formatFileSize } from '$lib/utils';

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
