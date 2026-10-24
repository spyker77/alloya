<script lang="ts">
	import { page } from '$app/state';
	import * as m from '#lib/i18n/messages-website.js';
	import type { Snippet } from 'svelte';

	import { ExternalLink } from '@lucide/svelte';
	import PageMeta from './PageMeta.svelte';
	import PageHero from './PageHero.svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import JsonLd from './JsonLd.svelte';
	import McpSetupSteps, { type McpSetupStep } from './McpSetupSteps.svelte';
	import CtaSection from './CtaSection.svelte';
	import McpCallJourney from './McpCallJourney.svelte';

	interface Props {
		name: string;
		slug: string;
		metaTitle: string;
		metaDescription: string;
		heroTitle: string;
		heroSubtitle: string;
		intro: string;
		steps: McpSetupStep[];
		docsUrl: string;
		journey?: Snippet;
	}

	let { name, slug, metaTitle, metaDescription, heroTitle, heroSubtitle, intro, steps, docsUrl, journey }: Props =
		$props();

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: 'Главная', item: `${page.url.origin}/` },
			{ '@type': 'ListItem', position: 2, name: 'MCP-сервер', item: `${page.url.origin}/mcp` },
			{ '@type': 'ListItem', position: 3, name, item: `${page.url.origin}/mcp/${slug}` }
		]
	});
</script>

<PageMeta title={metaTitle} description={metaDescription} />
<JsonLd value={breadcrumbJsonLd} />

<PageHero title={heroTitle} subtitle={heroSubtitle} />

<Section>
	<div class="website-container">
		<p class="website-lead">
			{intro}
		</p>
	</div>
</Section>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_integration_steps_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto max-w-3xl">
			<McpSetupSteps {steps} />

			<p class="text-muted-foreground mt-8 text-center text-sm">
				<a
					href={docsUrl}
					target="_blank"
					rel="noopener noreferrer"
					class="website-text-link inline-flex items-center gap-1"
				>
					{m.website_mcp_docs({ client: name })}
					<ExternalLink class="h-3.5 w-3.5" aria-hidden="true" />
				</a>
			</p>
		</div>
	</div>
</Section>

{#if journey}
	{@render journey()}
{:else}
	<McpCallJourney />
{/if}

<CtaSection
	title={m.website_mcp_cta_title()}
	subtitle={m.website_mcp_cta_subtitle()}
	compact
	primaryHref="/dashboard/settings?tab=apikeys"
	primaryLabel={m.website_mcp_cta_button()}
/>
