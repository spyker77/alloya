<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { mcpIntegrationMessages } from '#lib/i18n/lookups-website.js';
	import { MCP_API_KEY_ENV } from '#lib/data/mcp-integrations.js';
	import McpClientPage from '#lib/components/website/McpClientPage.svelte';
	import McpSetupSteps, { type McpSetupStep } from '#lib/components/website/McpSetupSteps.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	const it = $derived(data.integration);
	const msgs = $derived(mcpIntegrationMessages(it.i18nKey));
	const steps = $derived.by((): McpSetupStep[] => {
		if (!msgs) return [];
		const connection = { value: it.configCode, language: it.configLanguage, hint: it.configHint };
		if (it.slug === 'n8n')
			return [
				{
					title: m.website_mcp_n8n_import_title(),
					text: m.website_mcp_n8n_import(),
					download: {
						href: '/integrations/n8n/alloya-call.json',
						label: m.website_mcp_n8n_download(),
						filename: 'alloya-call.json'
					}
				},
				{
					title: m.website_mcp_setup_key_title(),
					text: `${msgs.stepKey()} ${msgs.stepAdd()}`,
					note: m.website_mcp_n8n_key_note(),
					code: connection
				},
				{ title: m.website_mcp_setup_verify_title(), text: msgs.stepUse() }
			];
		return [
			it.envHint === null
				? { title: m.website_mcp_setup_key_title(), text: msgs.stepKey(), note: m.website_mcp_aistudio_key_note() }
				: {
						title: m.website_mcp_setup_key_title(),
						text: msgs.stepKey(),
						code: { value: MCP_API_KEY_ENV, language: 'bash', hint: it.envHint },
						note: m.website_mcp_integration_key_private()
					},
			{ title: m.website_mcp_setup_connection_title(), text: msgs.stepAdd(), code: connection },
			it.verifyCommand === null
				? { title: m.website_mcp_setup_verify_title(), text: msgs.stepUse() }
				: {
						title: m.website_mcp_setup_verify_title(),
						text: msgs.stepUse(),
						code: { value: it.verifyCommand, language: 'bash', hint: m.website_mcp_integration_check() }
					}
		];
	});
	const workflowFaq = [
		{ q: m.website_mcp_n8n_faq_q1, a: m.website_mcp_n8n_faq_a1 },
		{ q: m.website_mcp_n8n_faq_q2, a: m.website_mcp_n8n_faq_a2 },
		{ q: m.website_mcp_n8n_faq_q3, a: m.website_mcp_n8n_faq_a3 },
		{ q: m.website_mcp_n8n_faq_q4, a: m.website_mcp_n8n_faq_a4 }
	];
</script>

{#snippet workflowJourney()}
	<Section>
		<div class="website-container">
			<SectionHeading>
				{#snippet title()}{m.website_mcp_n8n_workflow_title()}{/snippet}
				{#snippet subtitle()}{m.website_mcp_n8n_workflow_subtitle()}{/snippet}
			</SectionHeading>
			<div class="mx-auto max-w-3xl">
				<McpSetupSteps
					steps={[
						{
							title: m.website_mcp_n8n_review_title(),
							text: m.website_mcp_n8n_review(),
							note: m.website_mcp_n8n_review_note()
						},
						{
							title: m.website_mcp_n8n_result_title(),
							text: m.website_mcp_n8n_result(),
							note: m.website_mcp_n8n_result_note()
						}
					]}
				/>
			</div>
		</div>
	</Section>
	<FaqSection
		heading={m.website_mcp_n8n_faq_title()}
		subheading={m.website_mcp_n8n_faq_subtitle()}
		items={workflowFaq}
		idPrefix="n8n-faq"
	/>
{/snippet}

{#if msgs}
	<McpClientPage
		name={it.name}
		slug={it.slug}
		metaTitle={msgs.metaTitle()}
		metaDescription={msgs.metaDescription()}
		heroTitle={msgs.heroTitle()}
		heroSubtitle={msgs.heroSubtitle()}
		intro={msgs.intro()}
		{steps}
		docsUrl={it.docsUrl}
		journey={it.slug === 'n8n' ? workflowJourney : undefined}
	/>
{/if}
