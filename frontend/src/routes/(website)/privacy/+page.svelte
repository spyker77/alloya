<script lang="ts">
	import * as m from '#lib/i18n/messages-legal.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import LegalDocument from '#lib/components/website/LegalDocument.svelte';

	const sections = [
		{
			id: 'operator',
			title: m.website_legal_privacy_operator_title,
			content: m.website_legal_privacy_operator_content
		},
		{
			id: 'registry',
			title: m.website_legal_privacy_registry_title,
			content: m.website_legal_privacy_registry_content
		},
		{
			id: 'personaldata',
			title: m.website_legal_privacy_personaldata_title,
			content: m.website_legal_privacy_personaldata_content
		},
		{
			id: 'serverlogs',
			title: m.website_legal_privacy_serverlogs_title,
			content: m.website_legal_privacy_serverlogs_content
		},
		{
			id: 'cookies',
			title: m.website_legal_privacy_cookies_title,
			content: m.website_legal_privacy_cookies_content
		},
		{
			id: 'contactforms',
			title: m.website_legal_privacy_contactforms_title,
			content: m.website_legal_privacy_contactforms_content
		},
		{
			id: 'democalls',
			title: m.website_legal_privacy_democalls_title,
			content: m.website_legal_privacy_democalls_content
		},
		{
			id: 'aitransparency',
			title: m.website_legal_privacy_aitransparency_title,
			content: m.website_legal_privacy_aitransparency_content
		},
		{
			id: 'biometric',
			title: m.website_legal_privacy_biometric_title,
			content: m.website_legal_privacy_biometric_content
		},
		{
			id: 'hosting',
			title: m.website_legal_privacy_hosting_title,
			content: m.website_legal_privacy_hosting_content
		},
		{
			id: 'datasharing',
			title: m.website_legal_privacy_datasharing_title,
			content: m.website_legal_privacy_datasharing_content
		},
		{
			id: 'datasecurity',
			title: m.website_legal_privacy_datasecurity_title,
			content: m.website_legal_privacy_datasecurity_content
		},
		{
			id: 'retention',
			title: m.website_legal_privacy_retention_title,
			content: m.website_legal_privacy_retention_content
		},
		{
			id: 'rights',
			title: m.website_legal_privacy_rights_title,
			content: m.website_legal_privacy_rights_content
		},
		{
			id: 'changes',
			title: m.website_legal_privacy_changes_title,
			content: m.website_legal_privacy_changes_content
		}
	] as const;
</script>

<PageMeta title={m.website_legal_privacy_meta_title()} description={m.website_legal_privacy_meta_description()} />

<LegalDocument
	title={m.website_legal_privacy_title()}
	intro={m.website_legal_privacy_intro()}
	{sections}
	lastUpdated={m.website_legal_privacy_lastupdated()}
/>
