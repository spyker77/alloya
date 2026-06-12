export const METRIKA_ID = 109681721;

export const MetrikaGoal = {
	DemoCall: 'demo_call',
	Registration: 'registration'
} as const;

export type MetrikaGoalType = (typeof MetrikaGoal)[keyof typeof MetrikaGoal];

export function reachGoal(goal: MetrikaGoalType): void {
	if (typeof window === 'undefined') return;
	const ym = (window as { ym?: (...args: unknown[]) => void }).ym;
	if (typeof ym === 'function') ym(METRIKA_ID, 'reachGoal', goal);
}
