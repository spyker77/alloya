<script lang="ts">
	import * as m from '#lib/i18n/messages-legal.js';
	import { page } from '$app/state';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import LegalDocument from '#lib/components/website/LegalDocument.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';
	import { LEGAL } from '#lib/legal.js';
	import { BRAND } from '#lib/identity.js';

	const termsJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Service',
		name: `Сервис голосового ИИ ${BRAND.NAME_RU}`,
		description: m.website_legal_terms_meta_description(),
		serviceType: 'AI Voice Assistant SaaS',
		provider: {
			'@type': 'Organization',
			name: BRAND.NAME_RU,
			legalName: LEGAL.ENTITY_NAME,
			url: page.url.origin
		},
		areaServed: ['RU'],
		termsOfService: `${page.url.origin}${page.url.pathname}`,
		audience: { '@type': 'BusinessAudience' }
	});

	const sections = [
		{ title: m.website_legal_terms_general_title, content: m.website_legal_terms_general_content },
		{ title: m.website_legal_terms_definitions_title, content: m.website_legal_terms_definitions_content },
		{ title: m.website_legal_terms_subject_title, content: m.website_legal_terms_subject_content },
		{ title: m.website_legal_terms_acceptance_title, content: m.website_legal_terms_acceptance_content },
		{ title: m.website_legal_terms_account_title, content: m.website_legal_terms_account_content },
		{ title: m.website_legal_terms_payment_title, content: m.website_legal_terms_payment_content },
		{ title: m.website_legal_terms_usage_title, content: m.website_legal_terms_usage_content },
		{ title: m.website_legal_terms_sandbox_title, content: m.website_legal_terms_sandbox_content },
		{ title: m.website_legal_terms_aitransparency_title, content: m.website_legal_terms_aitransparency_content },
		{ title: m.website_legal_terms_sla_title, content: m.website_legal_terms_sla_content },
		{ title: m.website_legal_terms_dataprotection_title, content: m.website_legal_terms_dataprotection_content },
		{ title: m.website_legal_terms_ip_title, content: m.website_legal_terms_ip_content },
		{ title: m.website_legal_terms_liability_title, content: m.website_legal_terms_liability_content },
		{ title: m.website_legal_terms_term_title, content: m.website_legal_terms_term_content },
		{ title: m.website_legal_terms_forcemajeure_title, content: m.website_legal_terms_forcemajeure_content },
		{ title: m.website_legal_terms_disputes_title, content: m.website_legal_terms_disputes_content },
		{ title: m.website_legal_terms_final_title, content: m.website_legal_terms_final_content },
		{ title: m.website_legal_terms_requisites_title, content: m.website_legal_terms_requisites_content }
	] as const;
</script>

<PageMeta title={m.website_legal_terms_meta_title()} description={m.website_legal_terms_meta_description()} />

<JsonLd value={termsJsonLd} />

<LegalDocument
	title={m.website_legal_terms_title()}
	intro={m.website_legal_terms_intro()}
	{sections}
	lastUpdated={m.website_legal_terms_lastupdated()}
/>
