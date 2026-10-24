import {
	Activity,
	BookOpen,
	CircleUser,
	Hash,
	House,
	Megaphone,
	Network,
	Phone,
	Plug,
	Plus,
	Users
} from '@lucide/svelte';

import * as mDashboard from '#lib/i18n/messages-dashboard.js';
import * as mShared from '#lib/i18n/messages-shared.js';
import type { IconComponent } from '#lib/types.js';

const m = { ...mShared, ...mDashboard };

export interface NavEntry {
	href: string;
	label: () => string;
	icon: IconComponent;
	keywords: string[];
}

export const CREATE_ACTIONS: NavEntry[] = [
	{
		href: '/dashboard/assistants/new',
		label: () => m.commandpalette_actions_newassistant(),
		icon: Plus,
		keywords: ['add', 'hire', 'new', 'bot', 'agent']
	},
	{
		href: '/dashboard/teams/new',
		label: () => m.teams_createteam(),
		icon: Plus,
		keywords: ['add', 'new', 'group', 'handoff', 'squad']
	},
	{
		href: '/dashboard/campaigns/new',
		label: () => m.commandpalette_actions_newcampaign(),
		icon: Plus,
		keywords: ['add', 'new', 'outbound', 'batch']
	}
];

export const NAV_GROUPS: NavEntry[][] = [
	[
		{
			href: '/dashboard',
			label: () => m.nav_dashboard(),
			icon: House,
			keywords: ['home', 'overview', 'analytics', 'stats', 'сводка', 'главная']
		},
		{
			href: '/dashboard/calls',
			label: () => m.nav_calls(),
			icon: Phone,
			keywords: ['history', 'log', 'transcripts', 'recordings', 'звонки', 'расшифровка']
		},
		{
			href: '/dashboard/live',
			label: () => m.nav_live(),
			icon: Activity,
			keywords: ['monitor', 'real-time', 'active', 'realtime', 'мониторинг', 'сейчас']
		}
	],
	[
		{
			href: '/dashboard/assistants',
			label: () => m.nav_assistants(),
			icon: Users,
			keywords: ['agents', 'ai', 'manage', 'ассистенты', 'сотрудники']
		},
		{
			href: '/dashboard/teams',
			label: () => m.nav_teams(),
			icon: Network,
			keywords: ['routing', 'handoff', 'group', 'команды', 'маршрутизация']
		},
		{
			href: '/dashboard/campaigns',
			label: () => m.nav_campaigns(),
			icon: Megaphone,
			keywords: ['outbound', 'batch', 'contacts', 'bulk', 'кампании', 'обзвон']
		}
	],
	[
		{
			href: '/dashboard/numbers',
			label: () => m.nav_numbers(),
			icon: Hash,
			keywords: ['phone', 'did', 'sip', 'byoc', 'rental', 'номера', 'телефон']
		},
		{
			href: '/dashboard/knowledge',
			label: () => m.nav_knowledge(),
			icon: BookOpen,
			keywords: ['docs', 'documents', 'files', 'upload', 'знания', 'база знаний']
		},
		{
			href: '/dashboard/integrations',
			label: () => m.nav_integrations(),
			icon: Plug,
			keywords: ['crm', 'mcp', 'webhook', 'connect', 'интеграции', 'mcp-серверы']
		}
	]
];

export const NAV_ENTRIES: NavEntry[] = NAV_GROUPS.flat();

export const ACCOUNT_ENTRY: NavEntry = {
	href: '/dashboard/settings',
	label: () => m.nav_account(),
	icon: CircleUser,
	keywords: ['account', 'team', 'billing', 'api', 'keys', 'config', 'preferences', 'аккаунт', 'настройки', 'оплата']
};

export const ALL_NAV_ENTRIES: NavEntry[] = [...NAV_ENTRIES, ACCOUNT_ENTRY];
