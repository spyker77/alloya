export const METRIKA_ID = 109681721;

export const MetrikaGoal = {
	DemoCallRequested: 'demo_call',
	DemoCallConversation: 'demo_call_conversation',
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

export function reachGoal(goal: MetrikaGoalType): void {
	if (typeof window === 'undefined') return;
	try {
		const ym = (window as { ym?: (...args: unknown[]) => void }).ym;
		if (typeof ym === 'function') ym(METRIKA_ID, 'reachGoal', goal);
	} catch {}
}
