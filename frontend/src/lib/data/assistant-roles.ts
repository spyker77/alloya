import type { IconComponent } from '$lib/types';
import {
	Settings,
	CalendarCheck,
	Target,
	RefreshCcw,
	Bell,
	TrendingUp,
	ThumbsUp,
	Headphones,
	CircleCheckBig
} from 'lucide-svelte';

export interface AssistantRole {
	slug: string;
	backendKey: string;
	icon: IconComponent;
	i18nKey: string;
	colorClass: string;
	ringClass: string;
	hex: string;
	relatedRoles: string[];
	recommendedProviders: string[];
}

export const ASSISTANT_ROLES: AssistantRole[] = [
	{
		slug: 'custom',
		backendKey: 'custom',
		icon: Settings,
		i18nKey: 'custom',
		colorClass: 'bg-slate-500',
		ringClass: 'ring-slate-500',
		hex: '64748b',
		relatedRoles: ['support', 'appointment', 'qualification', 'sales'],
		recommendedProviders: []
	},
	{
		slug: 'appointment',
		backendKey: 'appointment_agent',
		icon: CalendarCheck,
		i18nKey: 'appointment',
		colorClass: 'bg-violet-500',
		ringClass: 'ring-violet-500',
		hex: '8b5cf6',
		relatedRoles: ['qualification', 'reminder', 'support', 'sales'],
		recommendedProviders: ['yclients', 'bnovo', 'iiko', 'bitrix24', 'amocrm']
	},
	{
		slug: 'confirmation',
		backendKey: 'confirmation_agent',
		icon: CircleCheckBig,
		i18nKey: 'confirmation',
		colorClass: 'bg-lime-500',
		ringClass: 'ring-lime-500',
		hex: '84cc16',
		relatedRoles: ['support', 'qualification', 'reminder', 'reactivation'],
		recommendedProviders: ['yclients', 'bnovo', 'iiko']
	},
	{
		slug: 'qualification',
		backendKey: 'qualification_agent',
		icon: Target,
		i18nKey: 'qualification',
		colorClass: 'bg-blue-500',
		ringClass: 'ring-blue-500',
		hex: '3b82f6',
		relatedRoles: ['support', 'appointment', 'reminder', 'confirmation'],
		recommendedProviders: ['bitrix24', 'amocrm', 'retailcrm']
	},
	{
		slug: 'reactivation',
		backendKey: 'reactivation_agent',
		icon: RefreshCcw,
		i18nKey: 'reactivation',
		colorClass: 'bg-emerald-500',
		ringClass: 'ring-emerald-500',
		hex: '10b981',
		relatedRoles: ['satisfaction', 'reminder', 'sales', 'appointment'],
		recommendedProviders: ['retailcrm', 'bitrix24', 'amocrm']
	},
	{
		slug: 'reminder',
		backendKey: 'reminder_agent',
		icon: Bell,
		i18nKey: 'reminder',
		colorClass: 'bg-amber-500',
		ringClass: 'ring-amber-500',
		hex: 'f59e0b',
		relatedRoles: ['support', 'qualification', 'appointment', 'sales'],
		recommendedProviders: ['yclients', 'bnovo', 'bitrix24', 'amocrm']
	},
	{
		slug: 'sales',
		backendKey: 'sales_agent',
		icon: TrendingUp,
		i18nKey: 'sales',
		colorClass: 'bg-rose-500',
		ringClass: 'ring-rose-500',
		hex: 'f43f5e',
		relatedRoles: ['support', 'appointment', 'reminder', 'satisfaction'],
		recommendedProviders: ['bitrix24', 'amocrm', 'retailcrm']
	},
	{
		slug: 'satisfaction',
		backendKey: 'satisfaction_agent',
		icon: ThumbsUp,
		i18nKey: 'satisfaction',
		colorClass: 'bg-sky-500',
		ringClass: 'ring-sky-500',
		hex: '0ea5e9',
		relatedRoles: ['support', 'reactivation', 'sales', 'reminder'],
		recommendedProviders: ['bitrix24', 'amocrm', 'retailcrm']
	},
	{
		slug: 'support',
		backendKey: 'support_agent',
		icon: Headphones,
		i18nKey: 'support',
		colorClass: 'bg-cyan-500',
		ringClass: 'ring-cyan-500',
		hex: '06b6d4',
		relatedRoles: ['qualification', 'reminder', 'appointment', 'sales'],
		recommendedProviders: []
	}
];

export function getRoleBySlug(slug: string): AssistantRole | undefined {
	return ASSISTANT_ROLES.find((r) => r.slug === slug);
}

export function getRoleByBackendKey(backendKey: string): AssistantRole {
	return ASSISTANT_ROLES.find((r) => r.backendKey === backendKey) ?? ASSISTANT_ROLES[0];
}
