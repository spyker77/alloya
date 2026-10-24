import { Bot, PhoneForwarded, PhoneMissed } from '@lucide/svelte';
import type { IconComponent } from '#lib/types.js';

export interface ScenarioLink {
	slug: string;
	href: string;
	icon: IconComponent;
}

export const SCENARIO_LINKS: ScenarioLink[] = [
	{ slug: 'missedcalls', href: '/solutions/missed-calls', icon: PhoneMissed },
	{ slug: 'voicerobot', href: '/solutions/golosovoy-robot', icon: Bot },
	{ slug: 'forwarding', href: '/solutions/call-forwarding', icon: PhoneForwarded }
];
