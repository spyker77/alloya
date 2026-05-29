import { describe, it, expect } from 'vitest';
import {
	VOICE_AMPLUA_COMPATIBILITY,
	compatibleAmpluaFor,
	defaultAmpluaForVoice,
	isAmpluaCompatible
} from '$lib/data/voice-amplua';

describe('voice-amplua', () => {
	it('defaultAmpluaForVoice returns neutral for voices that support it', () => {
		expect(defaultAmpluaForVoice('marina')).toBe('neutral');
		expect(defaultAmpluaForVoice('zahar')).toBe('neutral');
	});

	it('defaultAmpluaForVoice falls back to the first allowed amplua when neutral missing', () => {
		// masha lacks NEUTRAL; first allowed is GOOD.
		expect(defaultAmpluaForVoice('masha')).toBe('good');
	});

	it('isAmpluaCompatible accepts known combinations and rejects others', () => {
		expect(isAmpluaCompatible('marina', 'neutral')).toBe(true);
		expect(isAmpluaCompatible('marina', 'whisper')).toBe(true);
		expect(isAmpluaCompatible('zahar', 'whisper')).toBe(false);
	});

	it('isAmpluaCompatible is permissive for non-Yandex voices', () => {
		expect(isAmpluaCompatible('alloy', 'whisper')).toBe(true);
	});

	it('compatibleAmpluaFor returns the catalog list for known voices', () => {
		expect(compatibleAmpluaFor('marina')).toEqual(VOICE_AMPLUA_COMPATIBILITY.marina);
	});
});
