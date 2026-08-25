<script lang="ts">
	import { page } from '$app/state';
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { BRAND } from '$lib/identity';
	import { buildFaqJsonLd } from '$lib/seo';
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
		Terminal,
		ArrowRight
	} from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import { CopyButton } from '$lib/components/ui/copy-button';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import { TabNavigation } from '$lib/components/ui/tab-navigation';
	import { MCP_INTEGRATIONS, MCP_CLIENT_CONFIGS } from '$lib/data/mcp-integrations';
	import { mcpIntegrationMessages } from '$lib/i18n/lookups-website';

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

	const inspectorCmd = 'npx @modelcontextprotocol/inspector';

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
		{ q: m.website_mcp_faq_q5, a: m.website_mcp_faq_a5 }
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

<!-- INTRO -->
<Section pad="bottom">
	<div class="website-container">
		<div class="glass shadow-soft-lg mx-auto max-w-3xl rounded-3xl p-8 sm:p-12">
			<p class="text-muted-foreground text-base leading-relaxed sm:text-lg">{m.website_mcp_intro()}</p>
		</div>
	</div>
</Section>

<!-- TOOLS -->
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

<!-- CONNECT -->
<Section pad="bottom">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_connect_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto max-w-3xl">
			<p class="text-muted-foreground mb-6 text-center text-base leading-relaxed">{m.website_mcp_connect_desc()}</p>

			<TabNavigation tabs={configTabs} activeTab={activeConfig} onTabChange={(id) => (activeConfig = id)} />
			<div class="glass shadow-soft-lg mt-4 rounded-3xl p-6 sm:p-8">
				<div class="mb-3 flex items-center justify-between gap-3">
					<span class="text-muted-foreground min-w-0 truncate font-mono text-xs">{active.hint}</span>
					<CopyButton text={active.code} showLabel class="shrink-0" />
				</div>
				<pre class="text-foreground overflow-x-auto text-sm leading-relaxed"><code>{active.code}</code></pre>
			</div>

			<!-- MCP Inspector: lightweight manual test -->
			<div class="glass shadow-soft mt-6 rounded-3xl p-6 sm:p-8">
				<div class="flex items-start gap-4">
					<div class="bg-primary/10 flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl">
						<Terminal class="text-primary h-6 w-6" aria-hidden="true" />
					</div>
					<div class="min-w-0 flex-1">
						<h3 class="text-foreground text-lg font-semibold">{m.website_mcp_inspector_title()}</h3>
						<p class="text-muted-foreground mt-1 text-sm leading-relaxed">{m.website_mcp_inspector_desc()}</p>
						<div class="mt-4 flex items-center gap-2">
							<code
								class="bg-background/60 text-foreground min-w-0 flex-1 overflow-x-auto rounded-lg px-3 py-2 font-mono text-sm whitespace-nowrap"
								>{inspectorCmd}</code
							>
							<CopyButton text={inspectorCmd} showLabel class="shrink-0" />
						</div>
					</div>
				</div>
			</div>
		</div>
	</div>
</Section>

<!-- INTEGRATIONS -->
<Section pad="bottom">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_integrations_title()}{/snippet}
			{#snippet subtitle()}{m.website_mcp_integrations_subtitle()}{/snippet}
		</SectionHeading>
		<div class="mx-auto grid max-w-3xl gap-6 sm:grid-cols-2">
			{#each integrations as it (it.slug)}
				<a
					href={localizeHref(`/mcp/${it.slug}`)}
					class="glass shadow-soft hover:shadow-soft-lg group card-interactive flex items-center justify-between gap-4 rounded-3xl p-6"
				>
					<div>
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

<!-- FAQ -->
<FaqSection
	heading={m.website_mcp_faq_title()}
	subheading={m.website_mcp_faq_subtitle()}
	items={faq}
	idPrefix="mcp-faq"
/>

<!-- CTA -->
<CtaSection
	title={m.website_mcp_cta_title()}
	subtitle={m.website_mcp_cta_subtitle()}
	compact
	primaryHref={localizeHref('/dashboard/settings')}
	primaryLabel={m.website_mcp_cta_button()}
/>
