import { describe, it, expect } from 'vitest';
import {
	VOICE_AMPLUA_COMPATIBILITY,
	compatibleAmpluaFor,
	defaultAmpluaForVoice,
	isAmpluaCompatible
} from '#lib/data/voice-amplua.js';

describe('voice-amplua', () => {
	it('defaultAmpluaForVoice returns neutral for voices that support it', () => {
		expect(defaultAmpluaForVoice('irina')).toBe('neutral');
		expect(defaultAmpluaForVoice('denis')).toBe('neutral');
	});

	it('defaultAmpluaForVoice falls back to the first allowed amplua when neutral missing', () => {
		expect(defaultAmpluaForVoice('sofia')).toBe('casual');
		expect(defaultAmpluaForVoice('vasily')).toBe('support');
	});

	it('isAmpluaCompatible accepts known combinations and rejects others', () => {
		expect(isAmpluaCompatible('irina', 'neutral')).toBe(true);
		expect(isAmpluaCompatible('sofia', 'support')).toBe(true);
		expect(isAmpluaCompatible('denis', 'narrator')).toBe(false);
		expect(isAmpluaCompatible('sofia', 'casual')).toBe(true);
		expect(isAmpluaCompatible('sofia', 'neutral')).toBe(false);
		expect(defaultAmpluaForVoice('sofia')).toBe('casual');
		expect(defaultAmpluaForVoice('denis')).toBe('neutral');
	});

	it('isAmpluaCompatible is permissive for non-Yandex voices', () => {
		expect(isAmpluaCompatible('alloy', 'casual')).toBe(true);
	});

	it('compatibleAmpluaFor returns the catalog list for known voices', () => {
		expect(compatibleAmpluaFor('sofia')).toEqual(VOICE_AMPLUA_COMPATIBILITY.sofia);
	});
});
