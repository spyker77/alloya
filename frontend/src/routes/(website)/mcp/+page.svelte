<script lang="ts">
	import { page } from '$app/state';
	import * as m from '#lib/i18n/messages-website.js';

	import { BRAND } from '#lib/identity.js';
	import { buildFaqJsonLd } from '#lib/seo.js';
	import { cn } from '#lib/utils/index.js';
	import {
		PhoneOutgoing,
		PhoneOff,
		List,
		PhoneCall,
		FileText,
		Mic,
		Bot,
		Search,
		Hash,
		ArrowRight,
		ExternalLink
	} from '@lucide/svelte';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import PageHero from '#lib/components/website/PageHero.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import McpCallJourney from '#lib/components/website/McpCallJourney.svelte';
	import McpSetupSteps from '#lib/components/website/McpSetupSteps.svelte';
	import { TabNavigation } from '#lib/components/ui/tab-navigation/index.js';
	import { MCP_INTEGRATIONS, MCP_CLIENT_CONFIGS, CLAUDE_CALL_APPROVAL } from '#lib/data/mcp-integrations.js';
	import { mcpIntegrationMessages } from '#lib/i18n/lookups-website.js';

	const tools = [
		{
			icon: PhoneOutgoing,
			title: m.website_mcp_tool_makecall_title(),
			description: m.website_mcp_tool_makecall_desc()
		},
		{
			icon: List,
			title: m.website_mcp_tool_calls_title(),
			description: m.website_mcp_tool_calls_desc()
		},
		{
			icon: PhoneCall,
			title: m.website_mcp_tool_call_title(),
			description: m.website_mcp_tool_call_desc()
		},
		{
			icon: FileText,
			title: m.website_mcp_tool_transcript_title(),
			description: m.website_mcp_tool_transcript_desc()
		},
		{
			icon: Mic,
			title: m.website_mcp_tool_recording_title(),
			description: m.website_mcp_tool_recording_desc()
		},
		{
			icon: Bot,
			title: m.website_mcp_tool_assistants_title(),
			description: m.website_mcp_tool_assistants_desc()
		},
		{
			icon: PhoneOff,
			title: m.website_mcp_tool_cancel_title(),
			description: m.website_mcp_tool_cancel_desc()
		},
		{
			icon: Search,
			title: m.website_mcp_tool_search_title(),
			description: m.website_mcp_tool_search_desc()
		},
		{
			icon: Hash,
			title: m.website_mcp_tool_numbers_title(),
			description: m.website_mcp_tool_numbers_desc()
		}
	];

	const configTabs = MCP_CLIENT_CONFIGS.map((c) => ({ id: c.id, label: c.label }));
	let activeConfig = $state(MCP_CLIENT_CONFIGS[0].id);
	const active = $derived(MCP_CLIENT_CONFIGS.find((c) => c.id === activeConfig) ?? MCP_CLIENT_CONFIGS[0]);

	const integrations = MCP_INTEGRATIONS.map((i) => ({
		slug: i.slug,
		name: i.name,
		desc: mcpIntegrationMessages(i.i18nKey)?.cardDesc() ?? ''
	}));

	const faq = [
		{ q: m.website_mcp_faq_q1, a: m.website_mcp_faq_a1 },
		{ q: m.website_mcp_faq_q2, a: m.website_mcp_faq_a2 },
		{ q: m.website_mcp_faq_q3, a: m.website_mcp_faq_a3 },
		{ q: m.website_mcp_faq_q4, a: m.website_mcp_faq_a4 },
		{ q: m.website_mcp_faq_q5, a: m.website_mcp_faq_a5 },
		{ q: m.website_mcp_faq_q6, a: m.website_mcp_faq_a6 },
		{ q: m.website_mcp_faq_q7, a: m.website_mcp_faq_a7 },
		{ q: m.website_mcp_faq_q8, a: m.website_mcp_faq_a8 }
	];

	const faqJsonLd = buildFaqJsonLd(faq.map((e) => ({ question: e.q(), answer: e.a() })));
	const appJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'SoftwareApplication',
		name: `${BRAND.NAME_RU} MCP-сервер`,
		applicationCategory: 'DeveloperApplication',
		operatingSystem: 'Any',
		url: `${page.url.origin}/mcp`,
		description: m.website_mcp_meta_description(),
		featureList: tools.map((t) => t.title),
		provider: { '@type': 'Organization', name: BRAND.NAME_RU }
	});
	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: 'Главная', item: `${page.url.origin}/` },
			{ '@type': 'ListItem', position: 2, name: 'MCP-сервер', item: `${page.url.origin}/mcp` }
		]
	});
</script>

<PageMeta title={m.website_mcp_meta_title()} description={m.website_mcp_meta_description()} />
<JsonLd value={appJsonLd} />
<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={faqJsonLd} />

<PageHero title={m.website_mcp_hero_title()} subtitle={m.website_mcp_hero_subtitle()} />

<Section>
	<div class="website-container">
		<p class="website-lead">
			{m.website_mcp_intro()}
		</p>
	</div>
</Section>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_integrations_title()}{/snippet}
			{#snippet subtitle()}{m.website_mcp_integrations_subtitle()}{/snippet}
		</SectionHeading>
		<div class="mx-auto grid max-w-3xl gap-6 sm:grid-cols-2">
			{#each integrations as it, index (it.slug)}
				<a
					href={`/mcp/${it.slug}`}
					class={cn(
						'surface border-surface-border shadow-soft hover:shadow-soft-lg group card-interactive flex items-center justify-between gap-4 rounded-3xl border p-6',
						index === 0 && integrations.length % 2 === 1 && 'sm:col-span-2'
					)}
				>
					<div class="min-w-0">
						<h3 class="text-foreground text-lg font-semibold">{it.name}</h3>
						<p class="text-muted-foreground mt-1 text-sm">{it.desc}</p>
					</div>
					<ArrowRight
						class="text-muted-foreground group-hover:text-primary h-5 w-5 shrink-0 transition-colors"
						aria-hidden="true"
					/>
				</a>
			{/each}
		</div>
	</div>
</Section>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_connect_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto max-w-3xl">
			<TabNavigation tabs={configTabs} activeTab={activeConfig} onTabChange={(id) => (activeConfig = id)} />
			<div class="mt-8">
				<McpSetupSteps
					steps={[
						active.keySetup === null
							? {
									title: m.website_mcp_setup_key_title(),
									text: m.website_mcp_connect_desc(),
									note: m.website_mcp_client_key_input()
								}
							: {
									title: m.website_mcp_setup_key_title(),
									text: m.website_mcp_connect_desc(),
									code: { ...active.keySetup, language: 'bash' },
									note: m.website_mcp_client_key_env()
								},
						{
							title: m.website_mcp_setup_connection_title(),
							text: m.website_mcp_client_config(),
							code: { value: active.code, language: active.language, hint: active.hint }
						},
						activeConfig === 'claude-code'
							? {
									title: m.website_mcp_setup_approval_title(),
									text: m.website_mcp_claude_setup(),
									code: { value: CLAUDE_CALL_APPROVAL, language: 'json', hint: '.claude/settings.local.json' }
								}
							: { title: m.website_mcp_setup_verify_title(), text: m.website_mcp_client_verify() }
					]}
				/>
			</div>
			{#if activeConfig === 'claude-code'}
				<p class="text-muted-foreground mt-8 text-center text-sm">
					<a
						href="https://code.claude.com/docs/en/mcp"
						target="_blank"
						rel="noopener noreferrer"
						class="website-text-link inline-flex items-center gap-1"
					>
						{m.website_mcp_docs({ client: active.label })}
						<ExternalLink class="h-3.5 w-3.5" aria-hidden="true" />
					</a>
				</p>
			{/if}
		</div>
	</div>
</Section>

<McpCallJourney />

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_tools_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto grid max-w-5xl gap-6 sm:grid-cols-2 lg:grid-cols-3">
			{#each tools as tool (tool.title)}
				<FeatureCard icon={tool.icon} title={tool.title} description={tool.description} />
			{/each}
		</div>
	</div>
</Section>

<FaqSection
	heading={m.website_mcp_faq_title()}
	subheading={m.website_mcp_faq_subtitle()}
	items={faq}
	idPrefix="mcp-faq"
/>

<CtaSection
	title={m.website_mcp_cta_title()}
	subtitle={m.website_mcp_cta_subtitle()}
	compact
	primaryHref="/dashboard/settings?tab=apikeys"
	primaryLabel={m.website_mcp_cta_button()}
/>
