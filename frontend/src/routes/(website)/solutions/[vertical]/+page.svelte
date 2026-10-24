<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { websiteRoleMessages, websiteVerticalMessages } from '#lib/i18n/lookups-website.js';

	import { page } from '$app/state';
	import { cn } from '#lib/utils/index.js';
	import { ArrowRight, CircleCheck, Shield, Server, Sparkles, Gift } from '@lucide/svelte';
	import { LEGAL } from '#lib/legal.js';
	import { BRAND } from '#lib/identity.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import IndustryStatBar from '#lib/components/website/IndustryStatBar.svelte';
	import VerticalLossCalculator from '#lib/components/website/VerticalLossCalculator.svelte';
	import VoiceOrb from '#lib/components/ui/voice-orb/VoiceOrb.svelte';

	import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import TrustBar from '#lib/components/website/TrustBar.svelte';
	import RoleGrid from '#lib/components/website/RoleGrid.svelte';
	import TagBadge from '#lib/components/website/TagBadge.svelte';
	import HeroSection from '#lib/components/website/HeroSection.svelte';
	import HeroHeading from '#lib/components/website/HeroHeading.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import { faqItems } from '#lib/i18n/lookups-website.js';
	import { buildFaqJsonLd } from '#lib/seo.js';
	import { ASSISTANT_ROLES, getRoleBySlug } from '#lib/data/assistant-roles.js';
	import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	const vertical = $derived(data.vertical);
	const msgs = $derived(websiteVerticalMessages(vertical.i18nKey));

	const relevantRoles = $derived(
		vertical.relevantRoles
			.map((slug) => getRoleBySlug(slug))
			.filter((r): r is (typeof ASSISTANT_ROLES)[number] => r !== undefined)
	);

	const otherVerticals = $derived(INDUSTRY_VERTICALS.filter((v) => v.slug !== vertical.slug));

	const useCaseIcons = $derived(relevantRoles.map((r) => ({ icon: r.icon, colorClass: r.colorClass })));

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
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

	const FAQ_KEYS = ['keepnumber', 'setup', 'transfer', 'trial'] as const;

	const faqJsonLd = buildFaqJsonLd(faqItems(FAQ_KEYS).map((e) => ({ question: e.q(), answer: e.a() })));

	const serviceJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Service',
		name: msgs?.heroTitle() ?? '',
		description: msgs?.metaDescription() ?? '',
		serviceType: 'AI Voice Assistant',
		category: msgs?.navLabel() ?? vertical.slug,
		provider: {
			'@type': 'Organization',
			name: BRAND.NAME_RU,
			legalName: LEGAL.ENTITY_NAME,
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
			itemListElement: relevantRoles.map((role, idx) => ({
				'@type': 'ListItem',
				position: idx + 1,
				item: {
					'@type': 'Offer',
					itemOffered: {
						'@type': 'Service',
						name: websiteRoleMessages(role.i18nKey)?.name() ?? role.slug,
						serviceType: 'AI Voice Assistant Role'
					}
				}
			}))
		}
	});
</script>

<PageMeta title={msgs?.metaTitle() ?? ''} description={msgs?.metaDescription() ?? ''} />

<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={serviceJsonLd} />
<JsonLd value={faqJsonLd} />

<HeroSection ariaLabel={m.website_sections_verticalhero()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
		/>
	{/snippet}

	<TagBadge icon={vertical.icon} label={msgs?.heroBadge() ?? ''} class="mx-auto mb-6" />

	<HeroHeading title={msgs?.heroTitle() ?? ''} subtitle={msgs?.heroSubtitle() ?? ''} />

	<LiveDemoCall context={vertical.slug} />
</HeroSection>

<TrustBar
	label={m.website_sections_verticaltrust()}
	items={[
		{ icon: Shield, label: m.website_trust_152fz() },
		{ icon: Server, label: m.website_trust_ruhosted() },
		{ icon: Sparkles, label: m.website_trust_yandexai() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

{#if msgs}
	<Section ariaLabel={m.website_sections_verticalstats()}>
		<div class="website-container">
			<IndustryStatBar
				stats={msgs.stats.map((s) => ({ value: s.value(), label: s.label() }))}
				source={msgs.statsSource()}
				sourceLinks={vertical.sourceLinks}
				class="mx-auto max-w-3xl"
			/>
		</div>
	</Section>
{/if}

<VerticalLossCalculator config={vertical.lossCalc} />

{#if msgs}
	<Section ariaLabel={m.website_sections_verticalusecases()}>
		<div class="website-container">
			<SectionHeading>
				{#snippet title()}{msgs.usecasesTitle()}{/snippet}
			</SectionHeading>

			<div class="space-y-20 sm:space-y-28 lg:space-y-32">
				{#each msgs.usecases as useCase, i (i)}
					{@const iconData = useCaseIcons[i] ?? useCaseIcons[0]}
					{@const reverse = i % 2 !== 0}
					<div class="grid grid-cols-1 items-center gap-8 lg:grid-cols-2 lg:gap-16">
						<div>
							<TagBadge icon={iconData.icon} label={useCase.label()} size="sm" class="mb-3" />
							<h3 class="text-foreground mb-3 text-2xl font-bold tracking-tight sm:text-3xl">
								{useCase.title()}
							</h3>
							<p class="text-muted-foreground mb-6 text-base leading-relaxed sm:text-lg">
								{useCase.description()}
							</p>
							<ul class="space-y-3">
								{#each useCase.features as featureFn (featureFn)}
									<li class="flex items-start gap-3">
										<CircleCheck class="text-success-700 mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
										<span class="text-foreground text-sm">{featureFn()}</span>
									</li>
								{/each}
							</ul>
						</div>

						<div class={cn('flex justify-center', reverse && 'lg:order-first')}>
							<div
								class="surface-frosted border-surface-border relative flex aspect-square w-full max-w-sm items-center justify-center rounded-3xl border"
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
	</Section>
{/if}

{#if msgs}
	<Section ariaLabel={m.website_sections_verticalroles()}>
		<div class="website-container">
			<SectionHeading>
				{#snippet title()}{msgs.rolesTitle()}{/snippet}
			</SectionHeading>

			<RoleGrid roles={relevantRoles} />
		</div>
	</Section>
{/if}

<FaqSection items={faqItems(FAQ_KEYS)} />

<Section ariaLabel={m.website_sections_verticalcrosssell()}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_verticals_crosssell_title()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-2xl grid-cols-1 gap-6 sm:grid-cols-2">
			{#each otherVerticals as other (other.slug)}
				{@const otherMsgs = websiteVerticalMessages(other.i18nKey)}
				<a
					href={`/solutions/${other.slug}`}
					data-pressable
					class="surface border-surface-border group hover:shadow-soft-sm duration-slow flex items-center gap-4 rounded-xl border p-5 transition-[transform,box-shadow] hover:-translate-y-0.5"
				>
					<div
						class={cn('flex h-12 w-12 shrink-0 items-center justify-center rounded-full text-white', other.colorClass)}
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
</Section>

<CtaSection
	title={msgs?.ctaTitle() ?? m.website_pricing_alt_title()}
	subtitle={msgs?.ctaSubtitle() ?? m.website_pricing_alt_subtitle()}
	compact
	primaryHref="/register"
	primaryLabel={m.website_pricing_tier_cta()}
	secondaryHref="/pricing"
	secondaryLabel={m.website_cta_primary()}
/>
