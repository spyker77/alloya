<script lang="ts">
	import { page } from '$app/state';
	import * as m from '$lib/i18n/messages-website';

	import { ExternalLink } from '@lucide/svelte';
	import PageMeta from './PageMeta.svelte';
	import PageHero from './PageHero.svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import JsonLd from './JsonLd.svelte';
	import { CodeBlock, type CodeLanguage } from '$lib/components/ui/code-block';
	import CtaSection from './CtaSection.svelte';

	interface Props {
		name: string;
		slug: string;
		metaTitle: string;
		metaDescription: string;
		heroTitle: string;
		heroSubtitle: string;
		intro: string;
		steps: {
			text: string;
			code?: { value: string; language: CodeLanguage; hint: string };
			note?: string;
		}[];
		docsLabel: string;
		docsUrl: string;
	}

	let { name, slug, metaTitle, metaDescription, heroTitle, heroSubtitle, intro, steps, docsLabel, docsUrl }: Props =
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

<Section pad="bottom">
	<div class="website-container">
		<div class="surface border-surface-border shadow-soft-lg mx-auto max-w-3xl rounded-3xl border p-8 sm:p-12">
			<p class="text-muted-foreground text-base leading-relaxed sm:text-lg">{intro}</p>
		</div>
	</div>
</Section>

<Section pad="bottom">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_mcp_integration_steps_title()}{/snippet}
		</SectionHeading>
		<div class="mx-auto max-w-3xl">
			<ol class="space-y-8">
				{#each steps as step, i (i)}
					<li class="space-y-4">
						<div class="flex items-start gap-4">
							<span
								class="bg-primary/10 text-primary flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-sm font-semibold"
								aria-hidden="true">{i + 1}</span
							>
							<p class="text-muted-foreground min-w-0 pt-1 text-base leading-relaxed wrap-break-word">{step.text}</p>
						</div>
						{#if step.code}
							<CodeBlock code={step.code.value} language={step.code.language} label={step.code.hint} variant="block" />
						{/if}
						{#if step.note}
							<p class="text-muted-foreground text-sm leading-relaxed">{step.note}</p>
						{/if}
					</li>
				{/each}
			</ol>

			<p class="text-muted-foreground mt-6 text-sm">
				{m.website_mcp_integration_docs_prefix()}
				<a
					href={docsUrl}
					target="_blank"
					rel="noopener noreferrer"
					class="text-primary hover:text-primary/80 inline-flex items-center gap-1 font-medium transition-colors"
				>
					{docsLabel}
					<ExternalLink class="h-3.5 w-3.5" aria-hidden="true" />
				</a>
			</p>
		</div>
	</div>
</Section>

<CtaSection
	title={m.website_mcp_cta_title()}
	subtitle={m.website_mcp_cta_subtitle()}
	compact
	primaryHref="/dashboard/settings?tab=apikeys"
	primaryLabel={m.website_mcp_cta_button()}
/>
