import { describe, expect, it } from 'vitest';

import { recordingState } from '#lib/components/ui/recording-section/index.js';

describe('recording section state', () => {
	it('plays the audio whenever a recording was saved', () => {
		expect(recordingState(12.5, true)).toBe('player');
		expect(recordingState(0, true)).toBe('player');
	});

	it('still plays a saved recording after the assistant turns recording off', () => {
		expect(recordingState(12.5, false)).toBe('player');
	});

	it('explains the absence when recording was off at call time', () => {
		expect(recordingState(null, false)).toBe('disabled');
		expect(recordingState(undefined, false)).toBe('disabled');
	});

	it('reports an unavailable recording when it was on but nothing was saved', () => {
		expect(recordingState(null, true)).toBe('missing');
	});
});
