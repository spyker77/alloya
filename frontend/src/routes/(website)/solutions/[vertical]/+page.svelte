<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { websiteVerticalMessages } from '$lib/i18n/lookups.js';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { cn } from '$lib/utils';
	import { ArrowRight, CircleCheck, Shield, Server, Timer, Gift } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import IndustryStatBar from '$lib/components/website/IndustryStatBar.svelte';
	import HeroAmbience from '$lib/components/website/HeroAmbience.svelte';

	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import RoleGrid from '$lib/components/website/RoleGrid.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import { ASSISTANT_ROLES, getRoleBySlug } from '$lib/data/assistant-roles';
	import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	const vertical = $derived(data.vertical);
	const msgs = $derived(websiteVerticalMessages(vertical.i18nKey));

	// Resolve relevant roles from slugs
	const relevantRoles = $derived(
		vertical.relevantRoles.map((slug) => getRoleBySlug(slug)).filter(Boolean) as typeof ASSISTANT_ROLES
	);

	// Other verticals for cross-sell
	const otherVerticals = $derived(INDUSTRY_VERTICALS.filter((v) => v.slug !== vertical.slug));

	// Use cases with alternating layout
	const useCaseIcons = $derived(relevantRoles.map((r) => ({ icon: r.icon, colorClass: r.colorClass })));

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		// Each ListItem MUST have `item` (URL) — no /solutions index route exists,
		// so we collapse to Home → Current rather than emit a phantom intermediate.
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: m.website_nav_home(), item: `${page.url.origin}/` },
			{
				'@type': 'ListItem',
				position: 2,
				name: msgs?.navLabel() ?? vertical.slug,
				item: `${page.url.origin}${page.url.pathname}`
			}
		]
	});

	// Service schema per vertical — helps LLMs surface the right vertical page
	// when end-customers search for "AI voice for clinics in Russia" type queries.
	const serviceJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Service',
		name: msgs?.heroTitle() ?? '',
		description: msgs?.metaDescription() ?? '',
		serviceType: 'AI Voice Assistant',
		category: msgs?.navLabel() ?? vertical.slug,
		provider: {
			'@type': 'Organization',
			name: 'ООО «Аллоя»',
			url: page.url.origin
		},
		areaServed: ['RU'],
		audience: {
			'@type': 'BusinessAudience',
			audienceType: msgs?.navLabel() ?? vertical.slug
		},
		hasOfferCatalog: {
			'@type': 'OfferCatalog',
			name: msgs?.navLabel() ?? '',
			itemListElement: relevantRoles.map((role) => ({
				'@type': 'Offer',
				itemOffered: {
					'@type': 'Service',
					name: role.slug,
					serviceType: 'AI Voice Assistant Role'
				}
			}))
		}
	});
</script>

<PageMeta title={msgs?.metaTitle() ?? ''} description={msgs?.metaDescription() ?? ''} />

<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={serviceJsonLd} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     1. HERO — Pain-first headline + LiveDemoCall
     ═══════════════════════════════════════════════════════════════════════════ -->
<section aria-label={m.website_sections_verticalhero()} class="relative overflow-hidden pb-16 sm:pb-20">
	<!-- Cursor-reactive mesh + cool-blue/warm-amber edge glows -->
	<HeroAmbience />

	<div class="website-container relative pt-16 sm:pt-32 lg:pt-40">
		<div class="mx-auto max-w-3xl text-center">
			<!-- Industry badge -->
			<div
				class="text-primary border-primary/20 bg-primary/5 mx-auto mb-6 inline-flex items-center gap-2 rounded-full border px-4 py-1.5 text-sm font-medium"
			>
				<vertical.icon class="h-4 w-4" aria-hidden="true" />
				{msgs?.heroBadge()}
			</div>

			<!-- Headline -->
			<h1 class="text-foreground text-3xl font-extrabold tracking-tight sm:text-4xl lg:text-5xl">
				{msgs?.heroTitle()}
			</h1>

			<!-- Subtitle -->
			<p class="text-muted-foreground mx-auto mt-4 max-w-2xl text-lg sm:text-xl">
				{msgs?.heroSubtitle()}
			</p>

			<!-- LiveDemoCall -->
			<div class="mx-auto mt-8 max-w-2xl">
				<LiveDemoCall context={vertical.slug} />
			</div>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     1b. TRUST SIGNALS BAR — Reuses existing trust keys from homepage
     ═══════════════════════════════════════════════════════════════════════════ -->
<TrustBar
	label={m.website_sections_verticaltrust()}
	items={[
		{ icon: Shield, label: m.website_trust_152fz() },
		{ icon: Server, label: m.website_trust_ruhosted(), delay: '0.5s' },
		{ icon: Timer, label: m.website_trust_latency(), iconClass: 'text-accent/70', delay: '1s' },
		{ icon: Gift, label: m.website_trust_freetrial(), delay: '1.5s' }
	]}
/>

<!-- ═══════════════════════════════════════════════════════════════════════════
     2. INDUSTRY STATISTICS BAR
     ═══════════════════════════════════════════════════════════════════════════ -->
{#if msgs}
	<section aria-label={m.website_sections_verticalstats()} class="py-20 sm:py-28 lg:py-32">
		<div class="website-container">
			<IndustryStatBar
				stats={msgs.stats.map((s) => ({ value: s.value(), label: s.label() }))}
				sourceLinks={vertical.sourceLinks}
				class="mx-auto max-w-3xl"
			/>
		</div>
	</section>
{/if}

<!-- ═══════════════════════════════════════════════════════════════════════════
     3. USE CASES — Alternating layout
     ═══════════════════════════════════════════════════════════════════════════ -->
{#if msgs}
	<section aria-label={m.website_sections_verticalusecases()} class="py-20 sm:py-28 lg:py-32">
		<div class="website-container">
			<SectionHeading>
				{#snippet title()}{msgs.usecasesTitle()}{/snippet}
			</SectionHeading>

			<div class="space-y-20 sm:space-y-28 lg:space-y-32">
				{#each msgs.usecases as useCase, i (i)}
					{@const iconData = useCaseIcons[i] ?? useCaseIcons[0]}
					{@const reverse = i % 2 !== 0}
					<div class="grid grid-cols-1 items-center gap-8 lg:grid-cols-2 lg:gap-16">
						<!-- Text side -->
						<div>
							<div
								class="text-primary border-primary/20 bg-primary/5 mb-3 inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium"
							>
								<iconData.icon class="h-3.5 w-3.5" aria-hidden="true" />
								{useCase.label()}
							</div>
							<h3 class="text-foreground mb-3 text-2xl font-bold tracking-tight sm:text-3xl">
								{useCase.title()}
							</h3>
							<p class="text-muted-foreground mb-6 text-base leading-relaxed sm:text-lg">
								{useCase.description()}
							</p>
							<ul class="space-y-3">
								{#each useCase.features as featureFn (featureFn)}
									<li class="flex items-start gap-3">
										<CircleCheck class="text-success mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
										<span class="text-foreground text-sm">{featureFn()}</span>
									</li>
								{/each}
							</ul>
						</div>

						<!-- Visual side -->
						<div class={cn('flex justify-center', reverse && 'lg:order-first')}>
							<div
								class="glass-subtle relative flex aspect-square w-full max-w-sm items-center justify-center rounded-3xl"
							>
								<div class="bg-primary/10 absolute inset-0 rounded-3xl"></div>
								<div class="relative flex flex-col items-center gap-4">
									<div
										class={cn(
											'shadow-soft flex h-20 w-20 items-center justify-center rounded-2xl text-white',
											iconData.colorClass
										)}
									>
										<iconData.icon class="h-10 w-10" aria-hidden="true" />
									</div>
									<span class="text-muted-foreground text-sm font-medium">{useCase.label()}</span>
								</div>
							</div>
						</div>
					</div>
				{/each}
			</div>
		</div>
	</section>
{/if}

<!-- ═══════════════════════════════════════════════════════════════════════════
     4. RELATED ROLES GRID
     ═══════════════════════════════════════════════════════════════════════════ -->
{#if msgs}
	<section aria-label={m.website_sections_verticalroles()} class="py-20 sm:py-28 lg:py-32">
		<div class="website-container">
			<SectionHeading>
				{#snippet title()}{msgs.rolesTitle()}{/snippet}
			</SectionHeading>

			<RoleGrid roles={relevantRoles} />
		</div>
	</section>
{/if}

<!-- ═══════════════════════════════════════════════════════════════════════════
     6. CROSS-SELL OTHER VERTICALS
     ═══════════════════════════════════════════════════════════════════════════ -->
<section aria-label={m.website_sections_verticalcrosssell()} class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_verticals_crosssell_title()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-2xl grid-cols-1 gap-6 sm:grid-cols-2">
			{#each otherVerticals as other (other.slug)}
				{@const otherMsgs = websiteVerticalMessages(other.i18nKey)}
				<a
					href={localizeHref(`/solutions/${other.slug}`)}
					data-pressable
					class="glass group hover:shadow-soft-sm flex items-center gap-4 rounded-xl p-5 transition-all duration-300 hover:-translate-y-0.5"
				>
					<div
						class={cn('flex h-12 w-12 shrink-0 items-center justify-center rounded-xl text-white', other.colorClass)}
					>
						<other.icon class="h-6 w-6" aria-hidden="true" />
					</div>
					<div class="min-w-0 flex-1">
						<p class="text-foreground text-sm font-semibold">
							{otherMsgs?.navLabel()}
						</p>
						<p class="text-muted-foreground truncate text-xs">
							{otherMsgs?.navTagline()}
						</p>
					</div>
					<ArrowRight
						class="text-muted-foreground h-4 w-4 shrink-0 transition-transform group-hover:translate-x-1"
						aria-hidden="true"
					/>
				</a>
			{/each}
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     7. BOTTOM CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection
	title={msgs?.ctaTitle() ?? m.website_pricing_alt_title()}
	subtitle={msgs?.ctaSubtitle() ?? m.website_pricing_alt_subtitle()}
	compact
	primaryHref={localizeHref('/pricing')}
/>
