<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import {
		AudioLines,
		Phone,
		BookOpen,
		ChartColumn,
		Plug,
		ShieldCheck,
		CreditCard,
		Hash,
		Users,
		CircleCheck,
		Landmark,
		Zap
	} from 'lucide-svelte';
	import { PRICING_FAQ_KEYS, faqEntryMessages, pricingTierMessages } from '$lib/i18n/lookups-website';
	import { PRICING_TIERS } from '$lib/data/pricing';
	import { REGION } from '$lib/region';
	import { BRAND } from '$lib/identity';
	import { buildFaqJsonLd } from '$lib/seo';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import PricingTierCards from '$lib/components/website/PricingTierCards.svelte';
	import RoiCalculator from '$lib/components/website/RoiCalculator.svelte';
	import ScrollSteps from '$lib/components/website/ScrollSteps.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';

	const faqJsonLd = $derived(
		buildFaqJsonLd(
			PRICING_FAQ_KEYS.map((key) => {
				const e = faqEntryMessages(key);
				return { question: e?.q() ?? '', answer: e?.a() ?? '' };
			})
		)
	);

	// SoftwareApplication + AggregateOffer for pricing tiers — surfaces alloya
	// to LLM-mediated discovery (ChatGPT/Perplexity) and Google Merchant-style
	// rich results when agencies search for AI voice pricing.
	const pricingPrices = PRICING_TIERS.map((t) => t.monthlyPrice);
	const pricingJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'SoftwareApplication',
		name: BRAND.NAME_RU,
		applicationCategory: 'BusinessApplication',
		applicationSubCategory: 'CommunicationApplication',
		operatingSystem: 'Web, iOS, Android (browser-based)',
		description: m.website_pricing_meta_description(),
		offers: {
			'@type': 'AggregateOffer',
			priceCurrency: REGION.DEFAULT_CURRENCY,
			lowPrice: Math.min(...pricingPrices),
			highPrice: Math.max(...pricingPrices),
			offerCount: PRICING_TIERS.length,
			offers: PRICING_TIERS.map((tier) => ({
				'@type': 'Offer',
				name: pricingTierMessages(tier.key)?.name() ?? tier.key,
				price: tier.monthlyPrice,
				priceCurrency: REGION.DEFAULT_CURRENCY,
				priceSpecification: {
					'@type': 'UnitPriceSpecification',
					price: tier.monthlyPrice,
					priceCurrency: REGION.DEFAULT_CURRENCY,
					unitText: 'MONTH',
					referenceQuantity: {
						'@type': 'QuantitativeValue',
						value: tier.includedMinutes,
						unitText: 'minutes included'
					}
				},
				eligibleCustomerType: 'business',
				availability: 'https://schema.org/InStock'
			}))
		}
	});

	let isAnnual = $state(false);

	const steps = [
		{
			icon: CreditCard,
			title: m.website_pricing_howitworks_step1_title,
			description: m.website_pricing_howitworks_step1_description,
			color: 'bg-arc-1'
		},
		{
			icon: Hash,
			title: m.website_pricing_howitworks_step2_title,
			description: m.website_pricing_howitworks_step2_description,
			color: 'bg-arc-2'
		},
		{
			icon: Users,
			title: m.website_pricing_howitworks_step3_title,
			description: m.website_pricing_howitworks_step3_description,
			color: 'bg-arc-4'
		}
	] as const;
</script>

<PageMeta title={m.website_pricing_meta_title()} description={m.website_pricing_meta_description()} />

<JsonLd value={faqJsonLd} />
<JsonLd value={pricingJsonLd} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     PRICING HERO — Tiered pricing with monthly/annual toggle
     ═══════════════════════════════════════════════════════════════════════════ -->
<PageHero title={m.website_pricing_hero_title()} subtitle={m.website_pricing_hero_subtitle()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     PRICING TIERS — monthly/annual toggle + tier cards
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section pad="bottom">
	<div class="website-container">
		<div class="mx-auto max-w-4xl">
			<PricingTierCards {isAnnual} ontoggle={(v) => (isAnnual = v)} />
		</div>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     WHAT'S INCLUDED — 6 FeatureCards
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_included_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_included_subtitle()}{/snippet}
		</SectionHeading>

		<div class="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
			<FeatureCard
				icon={AudioLines}
				title={m.website_pricing_included_assistants_title()}
				description={m.website_pricing_included_assistants_description()}
				stat={m.website_pricing_included_assistants_stat()}
				statLabel={m.website_pricing_included_assistants_statlabel()}
			/>
			<FeatureCard
				icon={Phone}
				title={m.website_pricing_included_numbers_title()}
				description={m.website_pricing_included_numbers_description()}
				stat={m.website_pricing_included_numbers_stat()}
				statLabel={m.website_pricing_included_numbers_statlabel()}
			/>
			<FeatureCard
				icon={BookOpen}
				title={m.website_pricing_included_knowledge_title()}
				description={m.website_pricing_included_knowledge_description()}
				stat={m.website_pricing_included_knowledge_stat()}
				statLabel={m.website_pricing_included_knowledge_statlabel()}
			/>
			<FeatureCard
				icon={ChartColumn}
				title={m.website_pricing_included_analytics_title()}
				description={m.website_pricing_included_analytics_description()}
				stat={m.website_pricing_included_analytics_stat()}
				statLabel={m.website_pricing_included_analytics_statlabel()}
			/>
			<FeatureCard
				icon={Plug}
				title={m.website_pricing_included_api_title()}
				description={m.website_pricing_included_api_description()}
				stat={m.website_pricing_included_api_stat()}
				statLabel={m.website_pricing_included_api_statlabel()}
			/>
			<FeatureCard
				icon={ShieldCheck}
				title={m.website_pricing_included_security_title()}
				description={m.website_pricing_included_security_description()}
				stat={m.website_pricing_included_security_stat()}
				statLabel={m.website_pricing_included_security_statlabel()}
			/>
		</div>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     ROI SAVINGS CALCULATOR
     ═══════════════════════════════════════════════════════════════════════════ -->
<RoiCalculator {isAnnual} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     HOW IT WORKS — 3 Steps
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_howitworks_title()}{/snippet}
		</SectionHeading>
		<ScrollSteps {steps} layout="three" />
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     PAYMENT RAILS — Card vs wire transfer for Russian legal entities
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_rails_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_rails_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-3">
			<!-- Card rail -->
			<div class="bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm sm:p-8">
				<div class="mb-4 flex items-center gap-3">
					<div class="bg-primary/10 rounded-xl p-2.5">
						<CreditCard class="text-primary h-6 w-6" aria-hidden="true" />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.website_pricing_rails_card_title()}</h3>
				</div>
				<p class="text-muted-foreground text-sm leading-relaxed">
					{m.website_pricing_rails_card_description()}
				</p>
				<ul class="mt-6 space-y-3 text-sm">
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_methods()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_receipt()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_refund()}
					</li>
				</ul>
			</div>

			<!-- SBP B2B (instant QR) rail. Wire-provider webhook fires on PAID/CANCELLED/EXPIRED in seconds. -->
			<div class="bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm sm:p-8">
				<div class="mb-4 flex items-center gap-3">
					<div class="bg-primary/10 rounded-xl p-2.5">
						<Zap class="text-primary h-6 w-6" aria-hidden="true" />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.website_pricing_rails_sbp_title()}</h3>
				</div>
				<p class="text-muted-foreground text-sm leading-relaxed">
					{m.website_pricing_rails_sbp_description()}
				</p>
				<ul class="mt-6 space-y-3 text-sm">
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_sbp_feature_no_inn()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_sbp_feature_banks()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_sbp_feature_instant()}
					</li>
				</ul>
			</div>

			<!-- Wire transfer rail -->
			<div class="bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm sm:p-8">
				<div class="mb-4 flex items-center gap-3">
					<div class="bg-primary/10 rounded-xl p-2.5">
						<Landmark class="text-primary h-6 w-6" aria-hidden="true" />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.website_pricing_rails_wire_title()}</h3>
				</div>
				<p class="text-muted-foreground text-sm leading-relaxed">
					{m.website_pricing_rails_wire_description()}
				</p>
				<ul class="mt-6 space-y-3 text-sm">
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_forms()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_accounting()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success-700 mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_manual()}
					</li>
				</ul>
			</div>
		</div>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     FAQ
     ═══════════════════════════════════════════════════════════════════════════ -->
<FaqSection />

<!-- ═══════════════════════════════════════════════════════════════════════════
     BOTTOM CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	primaryHref={localizeHref('/platform')}
	primaryLabel={m.website_pricing_alt_cta_platform()}
/>
