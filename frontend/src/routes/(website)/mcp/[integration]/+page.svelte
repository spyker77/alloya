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
			it.envHint === null
				? { text: msgs.stepKey(), note: m.website_mcp_aistudio_key_note() }
				: {
						text: msgs.stepKey(),
						code: { value: MCP_API_KEY_ENV, language: 'bash', hint: it.envHint },
						note: m.website_mcp_integration_key_private()
					},
			{
				text: msgs.stepAdd(),
				code: { value: it.configCode, language: it.configLanguage, hint: it.configHint }
			},
			it.verifyCommand === null
				? { text: msgs.stepUse() }
				: {
						text: msgs.stepUse(),
						code: { value: it.verifyCommand, language: 'bash', hint: m.website_mcp_integration_check() }
					}
		]}
		docsLabel={it.docsLabel}
		docsUrl={it.docsUrl}
	/>
{/if}
