import { describe, it, expect } from 'vitest';

import { callDetailHref, findMessageIndexByOffset, CALL_MOMENT_PARAM } from '$lib/utils/call-deeplink';

describe('callDetailHref', () => {
	it('anchors a transcript hit to its matched moment', () => {
		const href = callDetailHref({ id: 'abc', match: { field: 'transcript', audio_offset_ms: 84210 } });
		expect(href).toBe(`/dashboard/calls/abc?${CALL_MOMENT_PARAM}=84210`);
	});

	it('anchors at offset 0 (start of recording is a valid moment)', () => {
		expect(callDetailHref({ id: 'abc', match: { field: 'transcript', audio_offset_ms: 0 } })).toBe(
			`/dashboard/calls/abc?${CALL_MOMENT_PARAM}=0`
		);
	});

	it('opens plainly for non-transcript matches', () => {
		expect(callDetailHref({ id: 'abc', match: { field: 'summary', audio_offset_ms: null } })).toBe(
			'/dashboard/calls/abc'
		);
		expect(callDetailHref({ id: 'abc', match: { field: 'phone' } })).toBe('/dashboard/calls/abc');
	});

	it('opens plainly when there is no match (browse mode) or the offset is missing', () => {
		expect(callDetailHref({ id: 'abc' })).toBe('/dashboard/calls/abc');
		expect(callDetailHref({ id: 'abc', match: null })).toBe('/dashboard/calls/abc');
		expect(callDetailHref({ id: 'abc', match: { field: 'transcript', audio_offset_ms: null } })).toBe(
			'/dashboard/calls/abc'
		);
	});
});

describe('findMessageIndexByOffset', () => {
	const messages = [{ audio_offset_ms: 1000 }, { audio_offset_ms: null }, { audio_offset_ms: 84210 }];

	it('finds the turn carrying the exact offset', () => {
		expect(findMessageIndexByOffset(messages, 84210)).toBe(2);
		expect(findMessageIndexByOffset(messages, 1000)).toBe(0);
	});

	it('matches offset 0 rather than treating it as falsy', () => {
		expect(findMessageIndexByOffset([{ audio_offset_ms: 0 }], 0)).toBe(0);
	});

	it('returns -1 when no turn carries the offset or the target is not finite', () => {
		expect(findMessageIndexByOffset(messages, 99999)).toBe(-1);
		expect(findMessageIndexByOffset(messages, NaN)).toBe(-1);
	});
});
