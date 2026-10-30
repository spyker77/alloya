export const METRIKA_ID = 109681721;

export const MetrikaGoal = {
	DemoPhoneClick: 'demo_phone_click',
	Registration: 'registration',
	EmailVerified: 'email_verified',
	AssistantCreated: 'assistant_created',
	TestCallStarted: 'test_call_started',
	PlanChanged: 'plan_changed',
	AppInstalled: 'app_installed',
	PushEnabled: 'push_enabled',
	PushOpened: 'push_opened'
} as const;

export type MetrikaGoalType = (typeof MetrikaGoal)[keyof typeof MetrikaGoal];

export function reachGoal(goal: MetrikaGoalType, onSettled?: () => void): void {
	try {
		const ym = typeof window === 'undefined' ? undefined : (window as { ym?: (...args: unknown[]) => void }).ym;
		if (typeof ym === 'function') {
			if (onSettled) ym(METRIKA_ID, 'reachGoal', goal, undefined, onSettled);
			else ym(METRIKA_ID, 'reachGoal', goal);
			return;
		}
	} catch {}
	onSettled?.();
}
