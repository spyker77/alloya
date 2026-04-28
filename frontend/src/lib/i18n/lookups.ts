/**
 * Centralized dynamic key lookups for i18n messages.
 *
 * Every message in ``$lib/i18n/messages`` is an exported function — there are
 * no dynamic string-key lookups at runtime. When the codebase needs to map a
 * runtime value (e.g. a status from the API) to a translated label, we use
 * these typed helper functions instead of computed property access.
 */

import * as m from '$lib/i18n/messages';
import { PaymentStatus, type PaymentStatusType, SubscriptionStatus, type SubscriptionStatusType } from '$lib/constants';

// ─── Campaign statuses ───────────────────────────────────────────────

const CAMPAIGN_STATUS = {
	completed: m.campaigns_status_completed,
	draft: m.campaigns_status_draft,
	paused: m.campaigns_status_paused,
	running: m.campaigns_status_running,
	scheduled: m.campaigns_status_scheduled,
	stopped: m.campaigns_status_stopped
} as const;

export function campaignStatusLabel(status: string) {
	return CAMPAIGN_STATUS[status as keyof typeof CAMPAIGN_STATUS]?.() ?? status;
}

// ─── Call statuses ───────────────────────────────────────────────────

const CALL_STATUS = {
	cancelled: m.calls_status_cancelled,
	completed: m.calls_status_completed,
	error: m.calls_status_error,
	processing: m.calls_status_processing,
	queued: m.calls_status_queued,
	scheduled: m.calls_status_scheduled
} as const;

export function callStatusLabel(status: string) {
	return CALL_STATUS[status as keyof typeof CALL_STATUS]?.() ?? status;
}

// ─── Call directions ─────────────────────────────────────────────────

const CALL_DIRECTION = {
	incoming: m.calls_direction_incoming,
	incomingCall: m.calls_direction_incomingcall,
	outgoing: m.calls_direction_outgoing,
	outgoingCall: m.calls_direction_outgoingcall
} as const;

export function callDirectionLabel(direction: string) {
	return CALL_DIRECTION[direction as keyof typeof CALL_DIRECTION]?.() ?? direction;
}

// ─── Call sentiments ─────────────────────────────────────────────────

const CALL_SENTIMENT = {
	negative: m.calls_sentiment_negative,
	neutral: m.calls_sentiment_neutral,
	positive: m.calls_sentiment_positive
} as const;

export function callSentimentLabel(sentiment: string) {
	return CALL_SENTIMENT[sentiment as keyof typeof CALL_SENTIMENT]?.() ?? sentiment;
}

// ─── Call end reasons ────────────────────────────────────────────────

const CALL_END_REASON = {
	assistant_hangup: m.calls_endreason_assistant_hangup,
	assistant_request: m.calls_endreason_assistant_request,
	error: m.calls_endreason_error,
	heartbeat_timeout: m.calls_endreason_heartbeat_timeout,
	max_duration_reached: m.calls_endreason_max_duration_reached,
	silence_timeout: m.calls_endreason_silence_timeout,
	unknown: m.calls_endreason_unknown,
	user_hangup: m.calls_endreason_user_hangup,
	voicemail_detected: m.calls_endreason_voicemail_detected
} as const;

export function callEndReasonLabel(reason: string) {
	return CALL_END_REASON[reason as keyof typeof CALL_END_REASON]?.() ?? reason;
}

// ─── Workspace roles ─────────────────────────────────────────────────

const WORKSPACE_ROLE = {
	admin: m.settings_role_admin,
	member: m.settings_role_member,
	owner: m.settings_role_owner,
	viewer: m.settings_role_viewer
} as const;

export function workspaceRoleLabel(role: string) {
	return WORKSPACE_ROLE[role as keyof typeof WORKSPACE_ROLE]?.() ?? role;
}

// ─── Dashboard assistant roles ───────────────────────────────────────

const DASHBOARD_ROLE = {
	appointment_agent: {
		name: m.assistants_roles_appointment_agent_name,
		description: m.assistants_roles_appointment_agent_description,
		useCase: m.assistants_roles_appointment_agent_usecase
	},
	custom: {
		name: m.assistants_roles_custom_name,
		description: m.assistants_roles_custom_description,
		useCase: m.assistants_roles_custom_usecase
	},
	qualification_agent: {
		name: m.assistants_roles_qualification_agent_name,
		description: m.assistants_roles_qualification_agent_description,
		useCase: m.assistants_roles_qualification_agent_usecase
	},
	reactivation_agent: {
		name: m.assistants_roles_reactivation_agent_name,
		description: m.assistants_roles_reactivation_agent_description,
		useCase: m.assistants_roles_reactivation_agent_usecase
	},
	reminder_agent: {
		name: m.assistants_roles_reminder_agent_name,
		description: m.assistants_roles_reminder_agent_description,
		useCase: m.assistants_roles_reminder_agent_usecase
	},
	sales_agent: {
		name: m.assistants_roles_sales_agent_name,
		description: m.assistants_roles_sales_agent_description,
		useCase: m.assistants_roles_sales_agent_usecase
	},
	satisfaction_agent: {
		name: m.assistants_roles_satisfaction_agent_name,
		description: m.assistants_roles_satisfaction_agent_description,
		useCase: m.assistants_roles_satisfaction_agent_usecase
	},
	support_agent: {
		name: m.assistants_roles_support_agent_name,
		description: m.assistants_roles_support_agent_description,
		useCase: m.assistants_roles_support_agent_usecase
	},
	confirmation_agent: {
		name: m.assistants_roles_confirmation_agent_name,
		description: m.assistants_roles_confirmation_agent_description,
		useCase: m.assistants_roles_confirmation_agent_usecase
	}
} as const;

export function dashboardRoleMessages(role: string) {
	return DASHBOARD_ROLE[role as keyof typeof DASHBOARD_ROLE];
}

// ─── Website assistant roles ─────────────────────────────────────────

const WEBSITE_ROLE = {
	appointment: {
		name: m.website_assistants_roles_appointment_name,
		tagline: m.website_assistants_roles_appointment_tagline,
		metaDescription: m.website_assistants_roles_appointment_metadescription,
		aboutTitle: m.website_assistants_roles_appointment_abouttitle,
		aboutDescription: m.website_assistants_roles_appointment_aboutdescription,
		features: [
			m.website_assistants_roles_appointment_features_f1,
			m.website_assistants_roles_appointment_features_f2,
			m.website_assistants_roles_appointment_features_f3,
			m.website_assistants_roles_appointment_features_f4
		]
	},
	custom: {
		name: m.website_assistants_roles_custom_name,
		tagline: m.website_assistants_roles_custom_tagline,
		metaDescription: m.website_assistants_roles_custom_metadescription,
		aboutTitle: m.website_assistants_roles_custom_abouttitle,
		aboutDescription: m.website_assistants_roles_custom_aboutdescription,
		features: [
			m.website_assistants_roles_custom_features_f1,
			m.website_assistants_roles_custom_features_f2,
			m.website_assistants_roles_custom_features_f3,
			m.website_assistants_roles_custom_features_f4
		]
	},
	confirmation: {
		name: m.website_assistants_roles_confirmation_name,
		tagline: m.website_assistants_roles_confirmation_tagline,
		metaDescription: m.website_assistants_roles_confirmation_metadescription,
		aboutTitle: m.website_assistants_roles_confirmation_abouttitle,
		aboutDescription: m.website_assistants_roles_confirmation_aboutdescription,
		features: [
			m.website_assistants_roles_confirmation_features_f1,
			m.website_assistants_roles_confirmation_features_f2,
			m.website_assistants_roles_confirmation_features_f3,
			m.website_assistants_roles_confirmation_features_f4
		]
	},
	qualification: {
		name: m.website_assistants_roles_qualification_name,
		tagline: m.website_assistants_roles_qualification_tagline,
		metaDescription: m.website_assistants_roles_qualification_metadescription,
		aboutTitle: m.website_assistants_roles_qualification_abouttitle,
		aboutDescription: m.website_assistants_roles_qualification_aboutdescription,
		features: [
			m.website_assistants_roles_qualification_features_f1,
			m.website_assistants_roles_qualification_features_f2,
			m.website_assistants_roles_qualification_features_f3,
			m.website_assistants_roles_qualification_features_f4
		]
	},
	reactivation: {
		name: m.website_assistants_roles_reactivation_name,
		tagline: m.website_assistants_roles_reactivation_tagline,
		metaDescription: m.website_assistants_roles_reactivation_metadescription,
		aboutTitle: m.website_assistants_roles_reactivation_abouttitle,
		aboutDescription: m.website_assistants_roles_reactivation_aboutdescription,
		features: [
			m.website_assistants_roles_reactivation_features_f1,
			m.website_assistants_roles_reactivation_features_f2,
			m.website_assistants_roles_reactivation_features_f3,
			m.website_assistants_roles_reactivation_features_f4
		]
	},
	reminder: {
		name: m.website_assistants_roles_reminder_name,
		tagline: m.website_assistants_roles_reminder_tagline,
		metaDescription: m.website_assistants_roles_reminder_metadescription,
		aboutTitle: m.website_assistants_roles_reminder_abouttitle,
		aboutDescription: m.website_assistants_roles_reminder_aboutdescription,
		features: [
			m.website_assistants_roles_reminder_features_f1,
			m.website_assistants_roles_reminder_features_f2,
			m.website_assistants_roles_reminder_features_f3,
			m.website_assistants_roles_reminder_features_f4
		]
	},
	sales: {
		name: m.website_assistants_roles_sales_name,
		tagline: m.website_assistants_roles_sales_tagline,
		metaDescription: m.website_assistants_roles_sales_metadescription,
		aboutTitle: m.website_assistants_roles_sales_abouttitle,
		aboutDescription: m.website_assistants_roles_sales_aboutdescription,
		features: [
			m.website_assistants_roles_sales_features_f1,
			m.website_assistants_roles_sales_features_f2,
			m.website_assistants_roles_sales_features_f3,
			m.website_assistants_roles_sales_features_f4
		]
	},
	satisfaction: {
		name: m.website_assistants_roles_satisfaction_name,
		tagline: m.website_assistants_roles_satisfaction_tagline,
		metaDescription: m.website_assistants_roles_satisfaction_metadescription,
		aboutTitle: m.website_assistants_roles_satisfaction_abouttitle,
		aboutDescription: m.website_assistants_roles_satisfaction_aboutdescription,
		features: [
			m.website_assistants_roles_satisfaction_features_f1,
			m.website_assistants_roles_satisfaction_features_f2,
			m.website_assistants_roles_satisfaction_features_f3,
			m.website_assistants_roles_satisfaction_features_f4
		]
	},
	support: {
		name: m.website_assistants_roles_support_name,
		tagline: m.website_assistants_roles_support_tagline,
		metaDescription: m.website_assistants_roles_support_metadescription,
		aboutTitle: m.website_assistants_roles_support_abouttitle,
		aboutDescription: m.website_assistants_roles_support_aboutdescription,
		features: [
			m.website_assistants_roles_support_features_f1,
			m.website_assistants_roles_support_features_f2,
			m.website_assistants_roles_support_features_f3,
			m.website_assistants_roles_support_features_f4
		]
	}
} as const;

export function websiteRoleMessages(i18nKey: string) {
	return WEBSITE_ROLE[i18nKey as keyof typeof WEBSITE_ROLE];
}

// ─── Pricing plans ───────────────────────────────────────────────────

const PRICING_TIER = {
	sprout: {
		name: m.website_pricing_tier_sprout_name,
		desc: m.website_pricing_tier_sprout_desc
	},
	tree: {
		name: m.website_pricing_tier_tree_name,
		desc: m.website_pricing_tier_tree_desc
	},
	oasis: {
		name: m.website_pricing_tier_oasis_name,
		desc: m.website_pricing_tier_oasis_desc
	}
} as const;

export function pricingTierMessages(tier: keyof typeof PRICING_TIER) {
	return PRICING_TIER[tier];
}

// ─── Billing statuses ────────────────────────────────────────────────

const SUBSCRIPTION_STATUS: Record<SubscriptionStatusType, () => string> = {
	[SubscriptionStatus.TRIALING]: m.billing_status_trialing,
	[SubscriptionStatus.ACTIVE]: m.billing_status_active,
	[SubscriptionStatus.PAST_DUE]: m.billing_status_past_due,
	[SubscriptionStatus.CANCELLED]: m.billing_status_cancelled
};

export function subscriptionStatusLabel(status: string): string {
	return SUBSCRIPTION_STATUS[status as SubscriptionStatusType]?.() ?? status;
}

const PAYMENT_STATUS: Record<PaymentStatusType, () => string> = {
	[PaymentStatus.PENDING]: m.billing_status_pending,
	[PaymentStatus.SUCCEEDED]: m.billing_status_succeeded,
	[PaymentStatus.FAILED]: m.billing_status_failed,
	[PaymentStatus.REFUNDED]: m.billing_status_refunded
};

export function paymentStatusLabel(status: string): string {
	return PAYMENT_STATUS[status as PaymentStatusType]?.() ?? status;
}

// ─── FAQ entries ─────────────────────────────────────────────────────

const FAQ_ENTRY = {
	trial: { q: m.website_pricing_faq_trial_q, a: m.website_pricing_faq_trial_a },
	calls: { q: m.website_pricing_faq_calls_q, a: m.website_pricing_faq_calls_a },
	numbers: { q: m.website_pricing_faq_numbers_q, a: m.website_pricing_faq_numbers_a },
	cancel: { q: m.website_pricing_faq_cancel_q, a: m.website_pricing_faq_cancel_a },
	paymentmethods: {
		q: m.website_pricing_faq_paymentmethods_q,
		a: m.website_pricing_faq_paymentmethods_a
	},
	legalentity: {
		q: m.website_pricing_faq_legalentity_q,
		a: m.website_pricing_faq_legalentity_a
	},
	metering: { q: m.website_pricing_faq_metering_q, a: m.website_pricing_faq_metering_a },
	privacy: { q: m.website_pricing_faq_privacy_q, a: m.website_pricing_faq_privacy_a },
	integrations: {
		q: m.website_pricing_faq_integrations_q,
		a: m.website_pricing_faq_integrations_a
	},
	mistakes: { q: m.website_pricing_faq_mistakes_q, a: m.website_pricing_faq_mistakes_a },
	aidetection: { q: m.website_pricing_faq_aidetection_q, a: m.website_pricing_faq_aidetection_a },
	transfer: { q: m.website_pricing_faq_transfer_q, a: m.website_pricing_faq_transfer_a },
	scripts: { q: m.website_pricing_faq_scripts_q, a: m.website_pricing_faq_scripts_a },
	setup: { q: m.website_pricing_faq_setup_q, a: m.website_pricing_faq_setup_a },
	operatorlicense: {
		q: m.website_pricing_faq_operatorlicense_q,
		a: m.website_pricing_faq_operatorlicense_a
	},
	numbersuspension: {
		q: m.website_pricing_faq_numbersuspension_q,
		a: m.website_pricing_faq_numbersuspension_a
	}
} as const;

export function faqEntryMessages(key: string) {
	return FAQ_ENTRY[key as keyof typeof FAQ_ENTRY];
}

/** Display order for the FAQ. Single source of truth — both the render
   (``FaqSection.svelte``) and the JSON-LD schema on the pricing page
   import from here, so adding / reordering an entry happens in one place.
   Order: decision-making → pricing/billing → trust/legal → during use. */
export const FAQ_KEYS_ORDERED = [
	'trial',
	'setup',
	'scripts',
	'numbers',
	'calls',
	'metering',
	'paymentmethods',
	'legalentity',
	'numbersuspension',
	'cancel',
	'privacy',
	'operatorlicense',
	'mistakes',
	'aidetection',
	'transfer',
	'integrations'
] as const;

// ─── Lifecycle steps ─────────────────────────────────────────────────

const LIFECYCLE_STEP = {
	configure: {
		title: m.website_lifecycle_configure_title,
		description: m.website_lifecycle_configure_description
	},
	deploy: {
		title: m.website_lifecycle_deploy_title,
		description: m.website_lifecycle_deploy_description
	},
	monitor: {
		title: m.website_lifecycle_monitor_title,
		description: m.website_lifecycle_monitor_description
	},
	optimize: {
		title: m.website_lifecycle_optimize_title,
		description: m.website_lifecycle_optimize_description
	}
} as const;

export function lifecycleStepMessages(key: string) {
	return LIFECYCLE_STEP[key as keyof typeof LIFECYCLE_STEP];
}

// ─── Privacy policy sections ─────────────────────────────────────────

const PRIVACY_SECTION = {
	aitransparency: {
		title: m.website_legal_privacy_aitransparency_title,
		content: m.website_legal_privacy_aitransparency_content
	},
	changes: {
		title: m.website_legal_privacy_changes_title,
		content: m.website_legal_privacy_changes_content
	},
	contactforms: {
		title: m.website_legal_privacy_contactforms_title,
		content: m.website_legal_privacy_contactforms_content
	},
	operator: {
		title: m.website_legal_privacy_operator_title,
		content: m.website_legal_privacy_operator_content
	},
	cookies: {
		title: m.website_legal_privacy_cookies_title,
		content: m.website_legal_privacy_cookies_content
	},
	datasecurity: {
		title: m.website_legal_privacy_datasecurity_title,
		content: m.website_legal_privacy_datasecurity_content
	},
	datasharing: {
		title: m.website_legal_privacy_datasharing_title,
		content: m.website_legal_privacy_datasharing_content
	},
	personaldata: {
		title: m.website_legal_privacy_personaldata_title,
		content: m.website_legal_privacy_personaldata_content
	},
	democalls: {
		title: m.website_legal_privacy_democalls_title,
		content: m.website_legal_privacy_democalls_content
	},
	hosting: {
		title: m.website_legal_privacy_hosting_title,
		content: m.website_legal_privacy_hosting_content
	},
	retention: {
		title: m.website_legal_privacy_retention_title,
		content: m.website_legal_privacy_retention_content
	},
	rights: {
		title: m.website_legal_privacy_rights_title,
		content: m.website_legal_privacy_rights_content
	},
	serverlogs: {
		title: m.website_legal_privacy_serverlogs_title,
		content: m.website_legal_privacy_serverlogs_content
	}
} as const;

export function privacySectionMessages(section: string) {
	return PRIVACY_SECTION[section as keyof typeof PRIVACY_SECTION];
}

// ─── About values ────────────────────────────────────────────────────

const ABOUT_VALUE = {
	humanity: {
		title: m.website_about_values_humanity_title,
		description: m.website_about_values_humanity_description
	},
	simplicity: {
		title: m.website_about_values_simplicity_title,
		description: m.website_about_values_simplicity_description
	},
	reliability: {
		title: m.website_about_values_reliability_title,
		description: m.website_about_values_reliability_description
	}
} as const;

export function aboutValueMessages(key: string) {
	return ABOUT_VALUE[key as keyof typeof ABOUT_VALUE];
}

// ─── Website industry verticals ──────────────────────────────────────

const WEBSITE_VERTICAL = {
	byuti: {
		metaTitle: m.website_verticals_byuti_meta_title,
		metaDescription: m.website_verticals_byuti_meta_description,
		heroBadge: m.website_verticals_byuti_hero_badge,
		navLabel: m.website_verticals_byuti_nav_label,
		navTagline: m.website_verticals_byuti_nav_tagline,
		heroTitle: m.website_verticals_byuti_hero_title,
		heroSubtitle: m.website_verticals_byuti_hero_subtitle,
		stats: [
			{ value: m.website_verticals_byuti_stats_s1, label: m.website_verticals_byuti_stats_s1label },
			{ value: m.website_verticals_byuti_stats_s2, label: m.website_verticals_byuti_stats_s2label },
			{ value: m.website_verticals_byuti_stats_s3, label: m.website_verticals_byuti_stats_s3label }
		],
		statsSource: m.website_verticals_byuti_stats_source,
		usecasesTitle: m.website_verticals_byuti_usecases_title,
		usecases: [
			{
				label: m.website_verticals_byuti_usecases_uc1_label,
				title: m.website_verticals_byuti_usecases_uc1_title,
				description: m.website_verticals_byuti_usecases_uc1_description,
				features: [
					m.website_verticals_byuti_usecases_uc1_f1,
					m.website_verticals_byuti_usecases_uc1_f2,
					m.website_verticals_byuti_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_byuti_usecases_uc2_label,
				title: m.website_verticals_byuti_usecases_uc2_title,
				description: m.website_verticals_byuti_usecases_uc2_description,
				features: [
					m.website_verticals_byuti_usecases_uc2_f1,
					m.website_verticals_byuti_usecases_uc2_f2,
					m.website_verticals_byuti_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_byuti_usecases_uc3_label,
				title: m.website_verticals_byuti_usecases_uc3_title,
				description: m.website_verticals_byuti_usecases_uc3_description,
				features: [
					m.website_verticals_byuti_usecases_uc3_f1,
					m.website_verticals_byuti_usecases_uc3_f2,
					m.website_verticals_byuti_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_byuti_usecases_uc4_label,
				title: m.website_verticals_byuti_usecases_uc4_title,
				description: m.website_verticals_byuti_usecases_uc4_description,
				features: [
					m.website_verticals_byuti_usecases_uc4_f1,
					m.website_verticals_byuti_usecases_uc4_f2,
					m.website_verticals_byuti_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_byuti_roles_title,
		ctaTitle: m.website_verticals_byuti_cta_title,
		ctaSubtitle: m.website_verticals_byuti_cta_subtitle
	},
	kliniki: {
		metaTitle: m.website_verticals_kliniki_meta_title,
		metaDescription: m.website_verticals_kliniki_meta_description,
		heroBadge: m.website_verticals_kliniki_hero_badge,
		navLabel: m.website_verticals_kliniki_nav_label,
		navTagline: m.website_verticals_kliniki_nav_tagline,
		heroTitle: m.website_verticals_kliniki_hero_title,
		heroSubtitle: m.website_verticals_kliniki_hero_subtitle,
		stats: [
			{ value: m.website_verticals_kliniki_stats_s1, label: m.website_verticals_kliniki_stats_s1label },
			{ value: m.website_verticals_kliniki_stats_s2, label: m.website_verticals_kliniki_stats_s2label },
			{ value: m.website_verticals_kliniki_stats_s3, label: m.website_verticals_kliniki_stats_s3label }
		],
		statsSource: m.website_verticals_kliniki_stats_source,
		usecasesTitle: m.website_verticals_kliniki_usecases_title,
		usecases: [
			{
				label: m.website_verticals_kliniki_usecases_uc1_label,
				title: m.website_verticals_kliniki_usecases_uc1_title,
				description: m.website_verticals_kliniki_usecases_uc1_description,
				features: [
					m.website_verticals_kliniki_usecases_uc1_f1,
					m.website_verticals_kliniki_usecases_uc1_f2,
					m.website_verticals_kliniki_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_kliniki_usecases_uc2_label,
				title: m.website_verticals_kliniki_usecases_uc2_title,
				description: m.website_verticals_kliniki_usecases_uc2_description,
				features: [
					m.website_verticals_kliniki_usecases_uc2_f1,
					m.website_verticals_kliniki_usecases_uc2_f2,
					m.website_verticals_kliniki_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_kliniki_usecases_uc3_label,
				title: m.website_verticals_kliniki_usecases_uc3_title,
				description: m.website_verticals_kliniki_usecases_uc3_description,
				features: [
					m.website_verticals_kliniki_usecases_uc3_f1,
					m.website_verticals_kliniki_usecases_uc3_f2,
					m.website_verticals_kliniki_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_kliniki_usecases_uc4_label,
				title: m.website_verticals_kliniki_usecases_uc4_title,
				description: m.website_verticals_kliniki_usecases_uc4_description,
				features: [
					m.website_verticals_kliniki_usecases_uc4_f1,
					m.website_verticals_kliniki_usecases_uc4_f2,
					m.website_verticals_kliniki_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_kliniki_roles_title,
		ctaTitle: m.website_verticals_kliniki_cta_title,
		ctaSubtitle: m.website_verticals_kliniki_cta_subtitle
	},
	avtosalony: {
		metaTitle: m.website_verticals_avtosalony_meta_title,
		metaDescription: m.website_verticals_avtosalony_meta_description,
		heroBadge: m.website_verticals_avtosalony_hero_badge,
		navLabel: m.website_verticals_avtosalony_nav_label,
		navTagline: m.website_verticals_avtosalony_nav_tagline,
		heroTitle: m.website_verticals_avtosalony_hero_title,
		heroSubtitle: m.website_verticals_avtosalony_hero_subtitle,
		stats: [
			{ value: m.website_verticals_avtosalony_stats_s1, label: m.website_verticals_avtosalony_stats_s1label },
			{ value: m.website_verticals_avtosalony_stats_s2, label: m.website_verticals_avtosalony_stats_s2label },
			{ value: m.website_verticals_avtosalony_stats_s3, label: m.website_verticals_avtosalony_stats_s3label }
		],
		statsSource: m.website_verticals_avtosalony_stats_source,
		usecasesTitle: m.website_verticals_avtosalony_usecases_title,
		usecases: [
			{
				label: m.website_verticals_avtosalony_usecases_uc1_label,
				title: m.website_verticals_avtosalony_usecases_uc1_title,
				description: m.website_verticals_avtosalony_usecases_uc1_description,
				features: [
					m.website_verticals_avtosalony_usecases_uc1_f1,
					m.website_verticals_avtosalony_usecases_uc1_f2,
					m.website_verticals_avtosalony_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_avtosalony_usecases_uc2_label,
				title: m.website_verticals_avtosalony_usecases_uc2_title,
				description: m.website_verticals_avtosalony_usecases_uc2_description,
				features: [
					m.website_verticals_avtosalony_usecases_uc2_f1,
					m.website_verticals_avtosalony_usecases_uc2_f2,
					m.website_verticals_avtosalony_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_avtosalony_usecases_uc3_label,
				title: m.website_verticals_avtosalony_usecases_uc3_title,
				description: m.website_verticals_avtosalony_usecases_uc3_description,
				features: [
					m.website_verticals_avtosalony_usecases_uc3_f1,
					m.website_verticals_avtosalony_usecases_uc3_f2,
					m.website_verticals_avtosalony_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_avtosalony_usecases_uc4_label,
				title: m.website_verticals_avtosalony_usecases_uc4_title,
				description: m.website_verticals_avtosalony_usecases_uc4_description,
				features: [
					m.website_verticals_avtosalony_usecases_uc4_f1,
					m.website_verticals_avtosalony_usecases_uc4_f2,
					m.website_verticals_avtosalony_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_avtosalony_roles_title,
		ctaTitle: m.website_verticals_avtosalony_cta_title,
		ctaSubtitle: m.website_verticals_avtosalony_cta_subtitle
	},
	avtoservisy: {
		metaTitle: m.website_verticals_avtoservisy_meta_title,
		metaDescription: m.website_verticals_avtoservisy_meta_description,
		heroBadge: m.website_verticals_avtoservisy_hero_badge,
		navLabel: m.website_verticals_avtoservisy_nav_label,
		navTagline: m.website_verticals_avtoservisy_nav_tagline,
		heroTitle: m.website_verticals_avtoservisy_hero_title,
		heroSubtitle: m.website_verticals_avtoservisy_hero_subtitle,
		stats: [
			{ value: m.website_verticals_avtoservisy_stats_s1, label: m.website_verticals_avtoservisy_stats_s1label },
			{ value: m.website_verticals_avtoservisy_stats_s2, label: m.website_verticals_avtoservisy_stats_s2label },
			{ value: m.website_verticals_avtoservisy_stats_s3, label: m.website_verticals_avtoservisy_stats_s3label }
		],
		statsSource: m.website_verticals_avtoservisy_stats_source,
		usecasesTitle: m.website_verticals_avtoservisy_usecases_title,
		usecases: [
			{
				label: m.website_verticals_avtoservisy_usecases_uc1_label,
				title: m.website_verticals_avtoservisy_usecases_uc1_title,
				description: m.website_verticals_avtoservisy_usecases_uc1_description,
				features: [
					m.website_verticals_avtoservisy_usecases_uc1_f1,
					m.website_verticals_avtoservisy_usecases_uc1_f2,
					m.website_verticals_avtoservisy_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_avtoservisy_usecases_uc2_label,
				title: m.website_verticals_avtoservisy_usecases_uc2_title,
				description: m.website_verticals_avtoservisy_usecases_uc2_description,
				features: [
					m.website_verticals_avtoservisy_usecases_uc2_f1,
					m.website_verticals_avtoservisy_usecases_uc2_f2,
					m.website_verticals_avtoservisy_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_avtoservisy_usecases_uc3_label,
				title: m.website_verticals_avtoservisy_usecases_uc3_title,
				description: m.website_verticals_avtoservisy_usecases_uc3_description,
				features: [
					m.website_verticals_avtoservisy_usecases_uc3_f1,
					m.website_verticals_avtoservisy_usecases_uc3_f2,
					m.website_verticals_avtoservisy_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_avtoservisy_usecases_uc4_label,
				title: m.website_verticals_avtoservisy_usecases_uc4_title,
				description: m.website_verticals_avtoservisy_usecases_uc4_description,
				features: [
					m.website_verticals_avtoservisy_usecases_uc4_f1,
					m.website_verticals_avtoservisy_usecases_uc4_f2,
					m.website_verticals_avtoservisy_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_avtoservisy_roles_title,
		ctaTitle: m.website_verticals_avtoservisy_cta_title,
		ctaSubtitle: m.website_verticals_avtoservisy_cta_subtitle
	},
	oteli: {
		metaTitle: m.website_verticals_oteli_meta_title,
		metaDescription: m.website_verticals_oteli_meta_description,
		heroBadge: m.website_verticals_oteli_hero_badge,
		navLabel: m.website_verticals_oteli_nav_label,
		navTagline: m.website_verticals_oteli_nav_tagline,
		heroTitle: m.website_verticals_oteli_hero_title,
		heroSubtitle: m.website_verticals_oteli_hero_subtitle,
		stats: [
			{ value: m.website_verticals_oteli_stats_s1, label: m.website_verticals_oteli_stats_s1label },
			{ value: m.website_verticals_oteli_stats_s2, label: m.website_verticals_oteli_stats_s2label },
			{ value: m.website_verticals_oteli_stats_s3, label: m.website_verticals_oteli_stats_s3label }
		],
		statsSource: m.website_verticals_oteli_stats_source,
		usecasesTitle: m.website_verticals_oteli_usecases_title,
		usecases: [
			{
				label: m.website_verticals_oteli_usecases_uc1_label,
				title: m.website_verticals_oteli_usecases_uc1_title,
				description: m.website_verticals_oteli_usecases_uc1_description,
				features: [
					m.website_verticals_oteli_usecases_uc1_f1,
					m.website_verticals_oteli_usecases_uc1_f2,
					m.website_verticals_oteli_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_oteli_usecases_uc2_label,
				title: m.website_verticals_oteli_usecases_uc2_title,
				description: m.website_verticals_oteli_usecases_uc2_description,
				features: [
					m.website_verticals_oteli_usecases_uc2_f1,
					m.website_verticals_oteli_usecases_uc2_f2,
					m.website_verticals_oteli_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_oteli_usecases_uc3_label,
				title: m.website_verticals_oteli_usecases_uc3_title,
				description: m.website_verticals_oteli_usecases_uc3_description,
				features: [
					m.website_verticals_oteli_usecases_uc3_f1,
					m.website_verticals_oteli_usecases_uc3_f2,
					m.website_verticals_oteli_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_oteli_usecases_uc4_label,
				title: m.website_verticals_oteli_usecases_uc4_title,
				description: m.website_verticals_oteli_usecases_uc4_description,
				features: [
					m.website_verticals_oteli_usecases_uc4_f1,
					m.website_verticals_oteli_usecases_uc4_f2,
					m.website_verticals_oteli_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_oteli_roles_title,
		ctaTitle: m.website_verticals_oteli_cta_title,
		ctaSubtitle: m.website_verticals_oteli_cta_subtitle
	},
	restorany: {
		metaTitle: m.website_verticals_restorany_meta_title,
		metaDescription: m.website_verticals_restorany_meta_description,
		heroBadge: m.website_verticals_restorany_hero_badge,
		navLabel: m.website_verticals_restorany_nav_label,
		navTagline: m.website_verticals_restorany_nav_tagline,
		heroTitle: m.website_verticals_restorany_hero_title,
		heroSubtitle: m.website_verticals_restorany_hero_subtitle,
		stats: [
			{ value: m.website_verticals_restorany_stats_s1, label: m.website_verticals_restorany_stats_s1label },
			{ value: m.website_verticals_restorany_stats_s2, label: m.website_verticals_restorany_stats_s2label },
			{ value: m.website_verticals_restorany_stats_s3, label: m.website_verticals_restorany_stats_s3label }
		],
		statsSource: m.website_verticals_restorany_stats_source,
		usecasesTitle: m.website_verticals_restorany_usecases_title,
		usecases: [
			{
				label: m.website_verticals_restorany_usecases_uc1_label,
				title: m.website_verticals_restorany_usecases_uc1_title,
				description: m.website_verticals_restorany_usecases_uc1_description,
				features: [
					m.website_verticals_restorany_usecases_uc1_f1,
					m.website_verticals_restorany_usecases_uc1_f2,
					m.website_verticals_restorany_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_restorany_usecases_uc2_label,
				title: m.website_verticals_restorany_usecases_uc2_title,
				description: m.website_verticals_restorany_usecases_uc2_description,
				features: [
					m.website_verticals_restorany_usecases_uc2_f1,
					m.website_verticals_restorany_usecases_uc2_f2,
					m.website_verticals_restorany_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_restorany_usecases_uc3_label,
				title: m.website_verticals_restorany_usecases_uc3_title,
				description: m.website_verticals_restorany_usecases_uc3_description,
				features: [
					m.website_verticals_restorany_usecases_uc3_f1,
					m.website_verticals_restorany_usecases_uc3_f2,
					m.website_verticals_restorany_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_restorany_usecases_uc4_label,
				title: m.website_verticals_restorany_usecases_uc4_title,
				description: m.website_verticals_restorany_usecases_uc4_description,
				features: [
					m.website_verticals_restorany_usecases_uc4_f1,
					m.website_verticals_restorany_usecases_uc4_f2,
					m.website_verticals_restorany_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_restorany_roles_title,
		ctaTitle: m.website_verticals_restorany_cta_title,
		ctaSubtitle: m.website_verticals_restorany_cta_subtitle
	},
	obrazovanie: {
		metaTitle: m.website_verticals_obrazovanie_meta_title,
		metaDescription: m.website_verticals_obrazovanie_meta_description,
		heroBadge: m.website_verticals_obrazovanie_hero_badge,
		navLabel: m.website_verticals_obrazovanie_nav_label,
		navTagline: m.website_verticals_obrazovanie_nav_tagline,
		heroTitle: m.website_verticals_obrazovanie_hero_title,
		heroSubtitle: m.website_verticals_obrazovanie_hero_subtitle,
		stats: [
			{ value: m.website_verticals_obrazovanie_stats_s1, label: m.website_verticals_obrazovanie_stats_s1label },
			{ value: m.website_verticals_obrazovanie_stats_s2, label: m.website_verticals_obrazovanie_stats_s2label },
			{ value: m.website_verticals_obrazovanie_stats_s3, label: m.website_verticals_obrazovanie_stats_s3label }
		],
		statsSource: m.website_verticals_obrazovanie_stats_source,
		usecasesTitle: m.website_verticals_obrazovanie_usecases_title,
		usecases: [
			{
				label: m.website_verticals_obrazovanie_usecases_uc1_label,
				title: m.website_verticals_obrazovanie_usecases_uc1_title,
				description: m.website_verticals_obrazovanie_usecases_uc1_description,
				features: [
					m.website_verticals_obrazovanie_usecases_uc1_f1,
					m.website_verticals_obrazovanie_usecases_uc1_f2,
					m.website_verticals_obrazovanie_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_obrazovanie_usecases_uc2_label,
				title: m.website_verticals_obrazovanie_usecases_uc2_title,
				description: m.website_verticals_obrazovanie_usecases_uc2_description,
				features: [
					m.website_verticals_obrazovanie_usecases_uc2_f1,
					m.website_verticals_obrazovanie_usecases_uc2_f2,
					m.website_verticals_obrazovanie_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_obrazovanie_usecases_uc3_label,
				title: m.website_verticals_obrazovanie_usecases_uc3_title,
				description: m.website_verticals_obrazovanie_usecases_uc3_description,
				features: [
					m.website_verticals_obrazovanie_usecases_uc3_f1,
					m.website_verticals_obrazovanie_usecases_uc3_f2,
					m.website_verticals_obrazovanie_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_obrazovanie_usecases_uc4_label,
				title: m.website_verticals_obrazovanie_usecases_uc4_title,
				description: m.website_verticals_obrazovanie_usecases_uc4_description,
				features: [
					m.website_verticals_obrazovanie_usecases_uc4_f1,
					m.website_verticals_obrazovanie_usecases_uc4_f2,
					m.website_verticals_obrazovanie_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_obrazovanie_roles_title,
		ctaTitle: m.website_verticals_obrazovanie_cta_title,
		ctaSubtitle: m.website_verticals_obrazovanie_cta_subtitle
	},
	nedvizhimost: {
		metaTitle: m.website_verticals_nedvizhimost_meta_title,
		metaDescription: m.website_verticals_nedvizhimost_meta_description,
		heroBadge: m.website_verticals_nedvizhimost_hero_badge,
		navLabel: m.website_verticals_nedvizhimost_nav_label,
		navTagline: m.website_verticals_nedvizhimost_nav_tagline,
		heroTitle: m.website_verticals_nedvizhimost_hero_title,
		heroSubtitle: m.website_verticals_nedvizhimost_hero_subtitle,
		stats: [
			{ value: m.website_verticals_nedvizhimost_stats_s1, label: m.website_verticals_nedvizhimost_stats_s1label },
			{ value: m.website_verticals_nedvizhimost_stats_s2, label: m.website_verticals_nedvizhimost_stats_s2label },
			{ value: m.website_verticals_nedvizhimost_stats_s3, label: m.website_verticals_nedvizhimost_stats_s3label }
		],
		statsSource: m.website_verticals_nedvizhimost_stats_source,
		usecasesTitle: m.website_verticals_nedvizhimost_usecases_title,
		usecases: [
			{
				label: m.website_verticals_nedvizhimost_usecases_uc1_label,
				title: m.website_verticals_nedvizhimost_usecases_uc1_title,
				description: m.website_verticals_nedvizhimost_usecases_uc1_description,
				features: [
					m.website_verticals_nedvizhimost_usecases_uc1_f1,
					m.website_verticals_nedvizhimost_usecases_uc1_f2,
					m.website_verticals_nedvizhimost_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_nedvizhimost_usecases_uc2_label,
				title: m.website_verticals_nedvizhimost_usecases_uc2_title,
				description: m.website_verticals_nedvizhimost_usecases_uc2_description,
				features: [
					m.website_verticals_nedvizhimost_usecases_uc2_f1,
					m.website_verticals_nedvizhimost_usecases_uc2_f2,
					m.website_verticals_nedvizhimost_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_nedvizhimost_usecases_uc3_label,
				title: m.website_verticals_nedvizhimost_usecases_uc3_title,
				description: m.website_verticals_nedvizhimost_usecases_uc3_description,
				features: [
					m.website_verticals_nedvizhimost_usecases_uc3_f1,
					m.website_verticals_nedvizhimost_usecases_uc3_f2,
					m.website_verticals_nedvizhimost_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_nedvizhimost_usecases_uc4_label,
				title: m.website_verticals_nedvizhimost_usecases_uc4_title,
				description: m.website_verticals_nedvizhimost_usecases_uc4_description,
				features: [
					m.website_verticals_nedvizhimost_usecases_uc4_f1,
					m.website_verticals_nedvizhimost_usecases_uc4_f2,
					m.website_verticals_nedvizhimost_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_nedvizhimost_roles_title,
		ctaTitle: m.website_verticals_nedvizhimost_cta_title,
		ctaSubtitle: m.website_verticals_nedvizhimost_cta_subtitle
	},
	internetmagaziny: {
		metaTitle: m.website_verticals_internetmagaziny_meta_title,
		metaDescription: m.website_verticals_internetmagaziny_meta_description,
		heroBadge: m.website_verticals_internetmagaziny_hero_badge,
		navLabel: m.website_verticals_internetmagaziny_nav_label,
		navTagline: m.website_verticals_internetmagaziny_nav_tagline,
		heroTitle: m.website_verticals_internetmagaziny_hero_title,
		heroSubtitle: m.website_verticals_internetmagaziny_hero_subtitle,
		stats: [
			{
				value: m.website_verticals_internetmagaziny_stats_s1,
				label: m.website_verticals_internetmagaziny_stats_s1label
			},
			{
				value: m.website_verticals_internetmagaziny_stats_s2,
				label: m.website_verticals_internetmagaziny_stats_s2label
			},
			{
				value: m.website_verticals_internetmagaziny_stats_s3,
				label: m.website_verticals_internetmagaziny_stats_s3label
			}
		],
		statsSource: m.website_verticals_internetmagaziny_stats_source,
		usecasesTitle: m.website_verticals_internetmagaziny_usecases_title,
		usecases: [
			{
				label: m.website_verticals_internetmagaziny_usecases_uc1_label,
				title: m.website_verticals_internetmagaziny_usecases_uc1_title,
				description: m.website_verticals_internetmagaziny_usecases_uc1_description,
				features: [
					m.website_verticals_internetmagaziny_usecases_uc1_f1,
					m.website_verticals_internetmagaziny_usecases_uc1_f2,
					m.website_verticals_internetmagaziny_usecases_uc1_f3
				]
			},
			{
				label: m.website_verticals_internetmagaziny_usecases_uc2_label,
				title: m.website_verticals_internetmagaziny_usecases_uc2_title,
				description: m.website_verticals_internetmagaziny_usecases_uc2_description,
				features: [
					m.website_verticals_internetmagaziny_usecases_uc2_f1,
					m.website_verticals_internetmagaziny_usecases_uc2_f2,
					m.website_verticals_internetmagaziny_usecases_uc2_f3
				]
			},
			{
				label: m.website_verticals_internetmagaziny_usecases_uc3_label,
				title: m.website_verticals_internetmagaziny_usecases_uc3_title,
				description: m.website_verticals_internetmagaziny_usecases_uc3_description,
				features: [
					m.website_verticals_internetmagaziny_usecases_uc3_f1,
					m.website_verticals_internetmagaziny_usecases_uc3_f2,
					m.website_verticals_internetmagaziny_usecases_uc3_f3
				]
			},
			{
				label: m.website_verticals_internetmagaziny_usecases_uc4_label,
				title: m.website_verticals_internetmagaziny_usecases_uc4_title,
				description: m.website_verticals_internetmagaziny_usecases_uc4_description,
				features: [
					m.website_verticals_internetmagaziny_usecases_uc4_f1,
					m.website_verticals_internetmagaziny_usecases_uc4_f2,
					m.website_verticals_internetmagaziny_usecases_uc4_f3
				]
			}
		],
		rolesTitle: m.website_verticals_internetmagaziny_roles_title,
		ctaTitle: m.website_verticals_internetmagaziny_cta_title,
		ctaSubtitle: m.website_verticals_internetmagaziny_cta_subtitle
	}
} as const;

export function websiteVerticalMessages(i18nKey: string) {
	return WEBSITE_VERTICAL[i18nKey as keyof typeof WEBSITE_VERTICAL];
}

// ─── Integration statuses ────────────────────────────────────────────

const INTEGRATION_STATUS = {
	active: m.integrations_status_active,
	disabled: m.integrations_status_disabled,
	error: m.integrations_status_error,
	needs_reauth: m.integrations_status_needs_reauth
} as const;

export function integrationStatusLabel(status: string) {
	return INTEGRATION_STATUS[status as keyof typeof INTEGRATION_STATUS]?.() ?? status;
}

// ─── Voice labels ────────────────────────────────────────────────────
//
// Voice identifiers come from two providers with different naming
// conventions:
//
//   • OpenAI Realtime (``alloy``, ``cedar``, ``marin`` …) — English brand
//     names, kept in Latin capitalised form. They're product identifiers,
//     not translatable words.
//
//   • Yandex SpeechKit (``masha``, ``dasha``, ``filipp`` …) — transliterated
//     Russian given names. For a Russian audience we surface them in
//     Cyrillic so operators recognise the voice at a glance instead of
//     parsing a Latin phonetic spelling.
//
// Any voice not in the explicit map falls back to capitalise-first-letter,
// which matches what the UI did before and keeps new provider additions
// from breaking the page until they're mapped here.

const YANDEX_VOICE_LABELS: Record<string, string> = {
	marina: 'Марина',
	dasha: 'Даша',
	alena: 'Алёна',
	jane: 'Джейн',
	julia: 'Юлия',
	lera: 'Лера',
	masha: 'Маша',
	omazh: 'Омаж',
	filipp: 'Филипп',
	ermil: 'Ермил',
	zahar: 'Захар',
	alexander: 'Александр',
	kirill: 'Кирилл',
	anton: 'Антон'
};

/**
 * Display label for a voice identifier.
 *
 * Central seam so raw provider IDs (``marin``, ``masha``) never leak into
 * the UI and so richer display (tone flag, provider icon) can be added in
 * one place later without revisiting every call site.
 */
export function voiceLabel(voice: string): string {
	if (!voice) return '';
	const explicit = YANDEX_VOICE_LABELS[voice.toLowerCase()];
	if (explicit) return explicit;
	return voice.charAt(0).toUpperCase() + voice.slice(1);
}

// ─── Generic dynamic key translator ─────────────────────────────────
// For keys that come from the backend API (e.g. ActionField.label_key)
// which use dot-delimited keys like
// "assistants.actionFields.send_email.to.label". These are converted
// to the flat underscore format used by Paraglide ("assistants_actionfields_send_email_to_label").

const messageMap = m as unknown as Record<string, (() => string) | undefined>;

/**
 * Translate a dot-delimited i18n key to a localized string.
 * Falls back to the raw key if no matching message exists.
 */
export function translateKey(dotKey: string): string {
	const flatKey = dotKey.replace(/\./g, '_').toLowerCase();
	const fn = messageMap[flatKey];
	if (typeof fn === 'function') return fn();
	if (import.meta.env.DEV) {
		console.warn(`[i18n] Missing translation for key: ${dotKey}`);
	}
	return dotKey;
}
