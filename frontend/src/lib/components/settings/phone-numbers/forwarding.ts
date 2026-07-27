export const FORWARDING_MODES = ['no_answer', 'busy', 'unreachable', 'unconditional'] as const;
export type ForwardingMode = (typeof FORWARDING_MODES)[number];

const MMI: Record<ForwardingMode, string> = {
	no_answer: '61',
	busy: '67',
	unreachable: '62',
	unconditional: '21'
};

export function forwardingDialCode(mode: ForwardingMode, receiver: string): string {
	return `**${MMI[mode]}*${receiver}#`;
}

export const FORWARDING_CANCEL_CODE = '##002#';
