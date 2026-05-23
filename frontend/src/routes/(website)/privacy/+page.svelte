<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { privacySectionMessages } from '$lib/i18n/lookups-website';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import LegalDocument from '$lib/components/website/LegalDocument.svelte';

	const sectionKeys = [
		'operator',
		'registry',
		'personaldata',
		'serverlogs',
		'cookies',
		'contactforms',
		'democalls',
		'aitransparency',
		'biometric',
		'hosting',
		'datasharing',
		'datasecurity',
		'retention',
		'rights',
		'changes'
	] as const;

	// Resolve once — `LegalDocument` doesn't know about lookup tables.
	const sections = sectionKeys.map((k) => {
		const s = privacySectionMessages(k);
		return { id: k, title: s?.title ?? (() => k), content: s?.content ?? (() => '') };
	});
</script>

<PageMeta title={m.website_legal_privacy_meta_title()} description={m.website_legal_privacy_meta_description()} />

<LegalDocument
	title={m.website_legal_privacy_title()}
	intro={m.website_legal_privacy_intro()}
	{sections}
	lastUpdated={m.website_legal_privacy_lastupdated()}
/>
