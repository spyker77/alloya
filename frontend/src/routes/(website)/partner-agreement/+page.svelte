<script lang="ts">
	import * as m from '#lib/i18n/messages-legal.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import LegalDocument from '#lib/components/website/LegalDocument.svelte';

	const sections = [
		{
			title: m.website_legal_partneragreement_general_title,
			content: m.website_legal_partneragreement_general_content
		},
		{ title: m.website_legal_partneragreement_terms_title, content: m.website_legal_partneragreement_terms_content },
		{
			title: m.website_legal_partneragreement_subject_title,
			content: m.website_legal_partneragreement_subject_content
		},
		{ title: m.website_legal_partneragreement_tiers_title, content: m.website_legal_partneragreement_tiers_content },
		{ title: m.website_legal_partneragreement_duties_title, content: m.website_legal_partneragreement_duties_content },
		{
			title: m.website_legal_partneragreement_compensation_title,
			content: m.website_legal_partneragreement_compensation_content
		},
		{
			title: m.website_legal_partneragreement_attribution_title,
			content: m.website_legal_partneragreement_attribution_content
		},
		{
			title: m.website_legal_partneragreement_liability_title,
			content: m.website_legal_partneragreement_liability_content
		},
		{
			title: m.website_legal_partneragreement_confidentiality_title,
			content: m.website_legal_partneragreement_confidentiality_content
		},
		{
			title: m.website_legal_partneragreement_dataprotection_title,
			content: m.website_legal_partneragreement_dataprotection_content
		},
		{ title: m.website_legal_partneragreement_ip_title, content: m.website_legal_partneragreement_ip_content },
		{
			title: m.website_legal_partneragreement_forcemajeure_title,
			content: m.website_legal_partneragreement_forcemajeure_content
		},
		{
			title: m.website_legal_partneragreement_disputes_title,
			content: m.website_legal_partneragreement_disputes_content
		},
		{ title: m.website_legal_partneragreement_term_title, content: m.website_legal_partneragreement_term_content },
		{ title: m.website_legal_partneragreement_final_title, content: m.website_legal_partneragreement_final_content },
		{
			title: m.website_legal_partneragreement_requisites_title,
			content: m.website_legal_partneragreement_requisites_content
		},
		{
			title: m.website_legal_partneragreement_appendices_title,
			content: m.website_legal_partneragreement_appendices_content
		}
	] as const;
</script>

<PageMeta
	title={m.website_legal_partneragreement_meta_title()}
	description={m.website_legal_partneragreement_meta_description()}
/>

<LegalDocument
	title={m.website_legal_partneragreement_title()}
	intro={m.website_legal_partneragreement_intro()}
	{sections}
	lastUpdated={m.website_legal_partneragreement_lastupdated()}
/>
