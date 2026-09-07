import { Bot, PhoneForwarded, PhoneMissed } from '@lucide/svelte';
import type { Icon } from '@lucide/svelte';

export interface ScenarioLink {
	slug: string;
	href: string;
	icon: typeof Icon;
}

export const SCENARIO_LINKS: ScenarioLink[] = [
	{ slug: 'missedcalls', href: '/solutions/missed-calls', icon: PhoneMissed },
	{ slug: 'voicerobot', href: '/solutions/golosovoy-robot', icon: Bot },
	{ slug: 'forwarding', href: '/solutions/call-forwarding', icon: PhoneForwarded }
];
