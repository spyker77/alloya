import * as m from '$lib/i18n/messages-website';

const WEBSITE_ROLE = {
	appointment: {
		name: m.website_assistants_roles_appointment_name,
		tagline: m.website_assistants_roles_appointment_tagline,
		metaTitle: m.website_assistants_roles_appointment_metatitle,
		metaDescription: m.website_assistants_roles_appointment_metadescription,
		aboutTitle: m.website_assistants_roles_appointment_abouttitle,
		aboutDescription: m.website_assistants_roles_appointment_aboutdescription,
		features: [
			m.website_assistants_roles_appointment_features_f1,
			m.website_assistants_roles_appointment_features_f2,
			m.website_assistants_roles_appointment_features_f3
		]
	},
	custom: {
		name: m.website_assistants_roles_custom_name,
		tagline: m.website_assistants_roles_custom_tagline,
		metaTitle: m.website_assistants_roles_custom_metatitle,
		metaDescription: m.website_assistants_roles_custom_metadescription,
		aboutTitle: m.website_assistants_roles_custom_abouttitle,
		aboutDescription: m.website_assistants_roles_custom_aboutdescription,
		features: [
			m.website_assistants_roles_custom_features_f1,
			m.website_assistants_roles_custom_features_f2,
			m.website_assistants_roles_custom_features_f3
		]
	},
	confirmation: {
		name: m.website_assistants_roles_confirmation_name,
		tagline: m.website_assistants_roles_confirmation_tagline,
		metaTitle: m.website_assistants_roles_confirmation_metatitle,
		metaDescription: m.website_assistants_roles_confirmation_metadescription,
		aboutTitle: m.website_assistants_roles_confirmation_abouttitle,
		aboutDescription: m.website_assistants_roles_confirmation_aboutdescription,
		features: [
			m.website_assistants_roles_confirmation_features_f1,
			m.website_assistants_roles_confirmation_features_f2,
			m.website_assistants_roles_confirmation_features_f3
		]
	},
	qualification: {
		name: m.website_assistants_roles_qualification_name,
		tagline: m.website_assistants_roles_qualification_tagline,
		metaTitle: m.website_assistants_roles_qualification_metatitle,
		metaDescription: m.website_assistants_roles_qualification_metadescription,
		aboutTitle: m.website_assistants_roles_qualification_abouttitle,
		aboutDescription: m.website_assistants_roles_qualification_aboutdescription,
		features: [
			m.website_assistants_roles_qualification_features_f1,
			m.website_assistants_roles_qualification_features_f2,
			m.website_assistants_roles_qualification_features_f3
		]
	},
	reactivation: {
		name: m.website_assistants_roles_reactivation_name,
		tagline: m.website_assistants_roles_reactivation_tagline,
		metaTitle: m.website_assistants_roles_reactivation_metatitle,
		metaDescription: m.website_assistants_roles_reactivation_metadescription,
		aboutTitle: m.website_assistants_roles_reactivation_abouttitle,
		aboutDescription: m.website_assistants_roles_reactivation_aboutdescription,
		features: [
			m.website_assistants_roles_reactivation_features_f1,
			m.website_assistants_roles_reactivation_features_f2,
			m.website_assistants_roles_reactivation_features_f3
		]
	},
	reminder: {
		name: m.website_assistants_roles_reminder_name,
		tagline: m.website_assistants_roles_reminder_tagline,
		metaTitle: m.website_assistants_roles_reminder_metatitle,
		metaDescription: m.website_assistants_roles_reminder_metadescription,
		aboutTitle: m.website_assistants_roles_reminder_abouttitle,
		aboutDescription: m.website_assistants_roles_reminder_aboutdescription,
		features: [
			m.website_assistants_roles_reminder_features_f1,
			m.website_assistants_roles_reminder_features_f2,
			m.website_assistants_roles_reminder_features_f3
		]
	},
	sales: {
		name: m.website_assistants_roles_sales_name,
		tagline: m.website_assistants_roles_sales_tagline,
		metaTitle: m.website_assistants_roles_sales_metatitle,
		metaDescription: m.website_assistants_roles_sales_metadescription,
		aboutTitle: m.website_assistants_roles_sales_abouttitle,
		aboutDescription: m.website_assistants_roles_sales_aboutdescription,
		features: [
			m.website_assistants_roles_sales_features_f1,
			m.website_assistants_roles_sales_features_f2,
			m.website_assistants_roles_sales_features_f3
		]
	},
	satisfaction: {
		name: m.website_assistants_roles_satisfaction_name,
		tagline: m.website_assistants_roles_satisfaction_tagline,
		metaTitle: m.website_assistants_roles_satisfaction_metatitle,
		metaDescription: m.website_assistants_roles_satisfaction_metadescription,
		aboutTitle: m.website_assistants_roles_satisfaction_abouttitle,
		aboutDescription: m.website_assistants_roles_satisfaction_aboutdescription,
		features: [
			m.website_assistants_roles_satisfaction_features_f1,
			m.website_assistants_roles_satisfaction_features_f2,
			m.website_assistants_roles_satisfaction_features_f3
		]
	},
	support: {
		name: m.website_assistants_roles_support_name,
		tagline: m.website_assistants_roles_support_tagline,
		metaTitle: m.website_assistants_roles_support_metatitle,
		metaDescription: m.website_assistants_roles_support_metadescription,
		aboutTitle: m.website_assistants_roles_support_abouttitle,
		aboutDescription: m.website_assistants_roles_support_aboutdescription,
		features: [
			m.website_assistants_roles_support_features_f1,
			m.website_assistants_roles_support_features_f2,
			m.website_assistants_roles_support_features_f3
		]
	}
} as const;

export function websiteRoleMessages(i18nKey: string) {
	return WEBSITE_ROLE[i18nKey as keyof typeof WEBSITE_ROLE];
}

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

const FAQ_ENTRY = {
	trial: { q: m.website_pricing_faq_trial_q, a: m.website_pricing_faq_trial_a },
	calls: { q: m.website_pricing_faq_calls_q, a: m.website_pricing_faq_calls_a },
	numbers: { q: m.website_pricing_faq_numbers_q, a: m.website_pricing_faq_numbers_a },
	keepnumber: { q: m.website_pricing_faq_keepnumber_q, a: m.website_pricing_faq_keepnumber_a },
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
	},
	forwardingcost: {
		q: m.website_pricing_faq_forwardingcost_q,
		a: m.website_pricing_faq_forwardingcost_a
	},
	forwardingclient: {
		q: m.website_pricing_faq_forwardingclient_q,
		a: m.website_pricing_faq_forwardingclient_a
	}
} as const;

export type FaqKey = keyof typeof FAQ_ENTRY;

export function faqEntryMessages(key: string) {
	return FAQ_ENTRY[key as FaqKey];
}

export const PRICING_FAQ_KEYS = [
	'trial',
	'calls',
	'metering',
	'numbers',
	'keepnumber',
	'numbersuspension',
	'paymentmethods',
	'legalentity',
	'cancel'
] as const satisfies readonly FaqKey[];

export const PLATFORM_FAQ_KEYS = [
	'setup',
	'scripts',
	'mistakes',
	'transfer',
	'aidetection',
	'integrations',
	'privacy',
	'operatorlicense'
] as const satisfies readonly FaqKey[];

const FORWARDING_OPERATOR_MESSAGES = {
	mts: {
		metaTitle: m.website_forwarding_mts_meta_title,
		metaDescription: m.website_forwarding_mts_meta_description,
		heroTitle: m.website_forwarding_mts_hero_title
	},
	beeline: {
		metaTitle: m.website_forwarding_beeline_meta_title,
		metaDescription: m.website_forwarding_beeline_meta_description,
		heroTitle: m.website_forwarding_beeline_hero_title
	},
	megafon: {
		metaTitle: m.website_forwarding_megafon_meta_title,
		metaDescription: m.website_forwarding_megafon_meta_description,
		heroTitle: m.website_forwarding_megafon_hero_title
	},
	t2: {
		metaTitle: m.website_forwarding_t2_meta_title,
		metaDescription: m.website_forwarding_t2_meta_description,
		heroTitle: m.website_forwarding_t2_hero_title
	},
	yota: {
		metaTitle: m.website_forwarding_yota_meta_title,
		metaDescription: m.website_forwarding_yota_meta_description,
		heroTitle: m.website_forwarding_yota_hero_title
	}
} as const;

const SCENARIO_NAV = {
	missedcalls: { label: m.website_nav_scn_missedcalls, tagline: m.website_nav_scn_missedcalls_tagline },
	voicerobot: { label: m.website_nav_scn_voicerobot, tagline: m.website_nav_scn_voicerobot_tagline },
	forwarding: { label: m.website_nav_scn_forwarding, tagline: m.website_nav_scn_forwarding_tagline }
} as const;

export function scenarioNavMessages(slug: string) {
	return SCENARIO_NAV[slug as keyof typeof SCENARIO_NAV];
}

export function forwardingOperatorMessages(slug: string) {
	return FORWARDING_OPERATOR_MESSAGES[slug as keyof typeof FORWARDING_OPERATOR_MESSAGES];
}

export function faqItems(keys: readonly FaqKey[]) {
	return keys.map((key) => {
		const e = faqEntryMessages(key);
		return { q: () => e?.q() ?? '', a: () => e?.a() ?? '' };
	});
}

const PRIVACY_SECTION = {
	aitransparency: {
		title: m.website_legal_privacy_aitransparency_title,
		content: m.website_legal_privacy_aitransparency_content
	},
	biometric: {
		title: m.website_legal_privacy_biometric_title,
		content: m.website_legal_privacy_biometric_content
	},
	changes: {
		title: m.website_legal_privacy_changes_title,
		content: m.website_legal_privacy_changes_content
	},
	contactforms: {
		title: m.website_legal_privacy_contactforms_title,
		content: m.website_legal_privacy_contactforms_content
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
	democalls: {
		title: m.website_legal_privacy_democalls_title,
		content: m.website_legal_privacy_democalls_content
	},
	hosting: {
		title: m.website_legal_privacy_hosting_title,
		content: m.website_legal_privacy_hosting_content
	},
	operator: {
		title: m.website_legal_privacy_operator_title,
		content: m.website_legal_privacy_operator_content
	},
	personaldata: {
		title: m.website_legal_privacy_personaldata_title,
		content: m.website_legal_privacy_personaldata_content
	},
	registry: {
		title: m.website_legal_privacy_registry_title,
		content: m.website_legal_privacy_registry_content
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

const WEBSITE_MCP_INTEGRATION = {
	n8n: {
		cardDesc: m.website_mcp_integration_n8n_desc,
		metaTitle: m.website_mcp_n8n_meta_title,
		metaDescription: m.website_mcp_n8n_meta_description,
		heroTitle: m.website_mcp_n8n_hero_title,
		heroSubtitle: m.website_mcp_n8n_hero_subtitle,
		intro: m.website_mcp_n8n_intro,
		stepKey: m.website_mcp_n8n_step_key,
		stepAdd: m.website_mcp_n8n_step_add,
		stepUse: m.website_mcp_n8n_step_use
	},
	aistudio: {
		cardDesc: m.website_mcp_integration_aistudio_desc,
		metaTitle: m.website_mcp_aistudio_meta_title,
		metaDescription: m.website_mcp_aistudio_meta_description,
		heroTitle: m.website_mcp_aistudio_hero_title,
		heroSubtitle: m.website_mcp_aistudio_hero_subtitle,
		intro: m.website_mcp_aistudio_intro,
		stepKey: m.website_mcp_connect_desc,
		stepAdd: m.website_mcp_aistudio_step_add,
		stepUse: m.website_mcp_aistudio_step_use
	},
	openclaw: {
		cardDesc: m.website_mcp_integration_openclaw_desc,
		metaTitle: m.website_mcp_openclaw_meta_title,
		metaDescription: m.website_mcp_openclaw_meta_description,
		heroTitle: m.website_mcp_openclaw_hero_title,
		heroSubtitle: m.website_mcp_openclaw_hero_subtitle,
		intro: m.website_mcp_openclaw_intro,
		stepKey: m.website_mcp_connect_desc,
		stepAdd: m.website_mcp_openclaw_step_add,
		stepUse: m.website_mcp_openclaw_step_use
	},
	hermes: {
		cardDesc: m.website_mcp_integration_hermes_desc,
		metaTitle: m.website_mcp_hermes_meta_title,
		metaDescription: m.website_mcp_hermes_meta_description,
		heroTitle: m.website_mcp_hermes_hero_title,
		heroSubtitle: m.website_mcp_hermes_hero_subtitle,
		intro: m.website_mcp_hermes_intro,
		stepKey: m.website_mcp_connect_desc,
		stepAdd: m.website_mcp_hermes_step_add,
		stepUse: m.website_mcp_hermes_step_use
	}
} as const;

export function mcpIntegrationMessages(i18nKey: string) {
	return WEBSITE_MCP_INTEGRATION[i18nKey as keyof typeof WEBSITE_MCP_INTEGRATION];
}
