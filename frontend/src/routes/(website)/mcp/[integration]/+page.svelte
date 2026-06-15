<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { mcpIntegrationMessages } from '$lib/i18n/lookups-website';
	import McpClientPage from '$lib/components/website/McpClientPage.svelte';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	const it = $derived(data.integration);
	const msgs = $derived(mcpIntegrationMessages(it.i18nKey));
</script>

{#if msgs}
	<McpClientPage
		name={it.name}
		slug={it.slug}
		metaTitle={msgs.metaTitle()}
		metaDescription={msgs.metaDescription()}
		heroTitle={msgs.heroTitle()}
		heroSubtitle={msgs.heroSubtitle()}
		intro={msgs.intro()}
		steps={[m.website_mcp_integration_step_key(), msgs.stepAdd(), msgs.stepUse()]}
		configHint={it.configHint}
		configCode={it.configCode}
		docsLabel={it.docsLabel}
		docsUrl={it.docsUrl}
	/>
{/if}
