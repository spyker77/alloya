export type YandexAmpluaType = 'neutral' | 'casual' | 'support' | 'sales' | 'formal' | 'narrator';

export const VOICE_AMPLUA_COMPATIBILITY: Record<string, readonly YandexAmpluaType[]> = {
	sofia: ['casual', 'support'],
	vera: ['casual', 'support'],
	vasily: ['support', 'sales'],
	sergey: ['support', 'sales'],
	denis: ['neutral', 'casual', 'formal', 'sales'],
	irina: ['neutral', 'formal', 'support', 'narrator', 'sales']
} as const;

export const DEFAULT_AMPLUA: YandexAmpluaType = 'casual';

export function defaultAmpluaForVoice(voice: string): YandexAmpluaType {
	const allowed = VOICE_AMPLUA_COMPATIBILITY[voice];
	if (!allowed) return DEFAULT_AMPLUA;
	return allowed.includes('neutral') ? 'neutral' : allowed[0];
}

export function isAmpluaCompatible(voice: string, amplua: YandexAmpluaType): boolean {
	const allowed = VOICE_AMPLUA_COMPATIBILITY[voice];
	if (!allowed) return true;
	return (allowed as readonly string[]).includes(amplua);
}

export function compatibleAmpluaFor(voice: string): readonly YandexAmpluaType[] {
	return VOICE_AMPLUA_COMPATIBILITY[voice] ?? [DEFAULT_AMPLUA];
}
