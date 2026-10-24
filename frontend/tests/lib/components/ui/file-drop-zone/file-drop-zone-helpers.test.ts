import { describe, expect, it } from 'vitest';

import { isAccepted, validateFiles } from '#lib/components/ui/file-drop-zone/file-drop-zone-helpers.js';

function file(name: string, type: string, size = 0): File {
	return new File([new Uint8Array(size)], name, { type });
}

describe('isAccepted', () => {
	it.each([
		// [name, type, accept, expected]
		['invoice.pdf', 'application/pdf', '.pdf,.png,.jpg', true],
		['photo.PNG', 'image/png', '.pdf,.png,.jpg', true], // extension match is case-insensitive
		['archive.zip', 'application/zip', '.pdf,.png,.jpg', false],
		['scan.jpeg', '', '.pdf,.jpeg', true], // empty MIME → extension still matches
		['doc', 'application/pdf', 'application/pdf', true], // exact MIME match
		['doc', 'application/pdf', 'image/*', false],
		['photo', 'image/webp', 'image/*', true], // MIME wildcard
		['anything.xyz', 'application/octet-stream', '', true] // empty accept → allow all
	])('%s (%s) against "%s" → %s', (name, type, accept, expected) => {
		expect(isAccepted(file(name, type), accept)).toBe(expected);
	});
});

describe('validateFiles', () => {
	const accept = '.pdf,.png';

	it('accepts a clean batch', () => {
		const files = [file('a.pdf', 'application/pdf', 10), file('b.png', 'image/png', 10)];
		expect(validateFiles(files, { accept })).toEqual({ ok: true, files });
	});

	it('rejects on a wrong-type file', () => {
		const files = [file('a.pdf', 'application/pdf'), file('b.exe', 'application/octet-stream')];
		expect(validateFiles(files, { accept })).toEqual({ ok: false, reason: 'type' });
	});

	it('rejects when any file exceeds maxSize', () => {
		const files = [file('small.pdf', 'application/pdf', 100), file('big.pdf', 'application/pdf', 5000)];
		expect(validateFiles(files, { accept, maxSize: 1000 })).toEqual({ ok: false, reason: 'size' });
	});

	it('rejects when the batch exceeds maxFiles', () => {
		const files = [
			file('a.pdf', 'application/pdf'),
			file('b.pdf', 'application/pdf'),
			file('c.pdf', 'application/pdf')
		];
		expect(validateFiles(files, { accept, maxFiles: 2 })).toEqual({ ok: false, reason: 'count' });
	});

	it('checks type before size before count', () => {
		// One file is wrong type, oversized, and the batch is over count — type wins.
		const files = [file('a.exe', 'application/octet-stream', 9999), file('b.pdf', 'application/pdf')];
		expect(validateFiles(files, { accept, maxSize: 10, maxFiles: 1 })).toEqual({ ok: false, reason: 'type' });
	});

	it('does not enforce size or count when the constraints are omitted', () => {
		const files = Array.from({ length: 50 }, (_, i) => file(`f${i}.pdf`, 'application/pdf', 10_000_000));
		expect(validateFiles(files, { accept })).toEqual({ ok: true, files });
	});
});
