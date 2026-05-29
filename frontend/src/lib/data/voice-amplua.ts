export const YandexAmplua = {
	NEUTRAL: 'neutral',
	GOOD: 'good',
	FRIENDLY: 'friendly',
	STRICT: 'strict',
	EVIL: 'evil',
	WHISPER: 'whisper'
} as const;
export type YandexAmpluaType = (typeof YandexAmplua)[keyof typeof YandexAmplua];

export const VOICE_AMPLUA_COMPATIBILITY: Record<string, readonly YandexAmpluaType[]> = {
	marina: ['neutral', 'whisper', 'friendly'],
	dasha: ['neutral', 'good', 'friendly'],
	alena: ['neutral', 'good'],
	jane: ['neutral', 'good', 'evil'],
	julia: ['neutral', 'strict'],
	lera: ['neutral', 'friendly'],
	masha: ['good', 'strict', 'friendly'],
	omazh: ['neutral', 'evil'],
	ermil: ['neutral', 'good'],
	zahar: ['neutral', 'good'],
	alexander: ['neutral', 'good'],
	kirill: ['neutral', 'strict', 'good'],
	anton: ['neutral', 'good']
} as const;

export const DEFAULT_AMPLUA: YandexAmpluaType = 'neutral';

export function defaultAmpluaForVoice(voice: string): YandexAmpluaType {
	const allowed = VOICE_AMPLUA_COMPATIBILITY[voice];
	if (!allowed) return DEFAULT_AMPLUA;
	return allowed.includes('neutral') ? 'neutral' : allowed[0];
}

export function isAmpluaCompatible(voice: string, amplua: YandexAmpluaType): boolean {
	const allowed = VOICE_AMPLUA_COMPATIBILITY[voice];
	if (!allowed) return true; // non-Yandex voice; amplua is irrelevant
	return (allowed as readonly string[]).includes(amplua);
}

export function compatibleAmpluaFor(voice: string): readonly YandexAmpluaType[] {
	return VOICE_AMPLUA_COMPATIBILITY[voice] ?? [DEFAULT_AMPLUA];
}
