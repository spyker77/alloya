<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { mcpIntegrationMessages } from '$lib/i18n/lookups-website';
	import { MCP_API_KEY_ENV } from '$lib/data/mcp-integrations';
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
		steps={[
			{
				text: m.website_mcp_integration_step_key(),
				hint: it.envHint,
				code: MCP_API_KEY_ENV,
				language: 'bash',
				note: m.website_mcp_integration_key_private()
			},
			{
				text: msgs.stepAdd(),
				hint: it.configHint,
				code: it.configCode,
				language: it.configLanguage,
				note: m.website_mcp_access_guidance()
			},
			{
				text: msgs.stepUse(),
				hint: m.website_mcp_integration_check(),
				code: it.verifyCommand,
				language: 'bash'
			}
		]}
		docsLabel={it.docsLabel}
		docsUrl={it.docsUrl}
	/>
{/if}
