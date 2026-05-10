<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { localizeHref } from '$lib/i18n/runtime';
	import {
		AudioLines,
		Phone,
		BookOpen,
		ChartColumn,
		Plug,
		ShieldCheck,
		UserPlus,
		CreditCard,
		CircleCheck,
		Landmark
	} from 'lucide-svelte';
	import { faqEntryMessages, FAQ_KEYS_ORDERED, pricingTierMessages } from '$lib/i18n/lookups.js';
	import { PRICING_TIERS } from '$lib/data/pricing';
	import { isPaymentRailComingSoon } from '$lib/data/payment-rail-status';
	import { Badge } from '$lib/components/ui/badge';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import HeroAmbience from '$lib/components/website/HeroAmbience.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import PricingTierCards from '$lib/components/website/PricingTierCards.svelte';
	import RoiCalculator from '$lib/components/website/RoiCalculator.svelte';
	import ScrollSteps from '$lib/components/website/ScrollSteps.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';

	const wireSoon = isPaymentRailComingSoon('wire');

	// Order is the single source of truth in lookups.ts → FAQ_KEYS_ORDERED.
	// Both render (FaqSection) and JSON-LD schema (here) read the same list.
	// When wire is coming-soon the legalentity Q&A is dropped and the
	// paymentmethods answer is swapped to the card-only variant.
	const faqKeys = wireSoon ? FAQ_KEYS_ORDERED.filter((k) => k !== 'legalentity') : FAQ_KEYS_ORDERED;
	const faqAnswerFor = (key: string) =>
		wireSoon && key === 'paymentmethods'
			? m.website_pricing_faq_paymentmethods_a_card_only
			: (faqEntryMessages(key)?.a ?? (() => ''));
	const faqQuestionFor = (key: string) => faqEntryMessages(key)?.q ?? (() => '');
	const customFaqItems = wireSoon
		? faqKeys.map((key) => ({ q: faqQuestionFor(key), a: faqAnswerFor(key) }))
		: undefined;
	const faqJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'FAQPage',
		mainEntity: faqKeys.map((key) => ({
			'@type': 'Question',
			name: faqQuestionFor(key)(),
			acceptedAnswer: {
				'@type': 'Answer',
				text: faqAnswerFor(key)()
			}
		}))
	});

	// SoftwareApplication + AggregateOffer for pricing tiers — surfaces alloya
	// to LLM-mediated discovery (ChatGPT/Perplexity) and Google Merchant-style
	// rich results when agencies search for AI voice pricing.
	const pricingPrices = PRICING_TIERS.map((t) => t.monthlyPrice);
	const pricingJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'SoftwareApplication',
		name: 'аллоя',
		applicationCategory: 'BusinessApplication',
		applicationSubCategory: 'CommunicationApplication',
		operatingSystem: 'Web, iOS, Android (browser-based)',
		description: m.website_pricing_meta_description(),
		offers: {
			'@type': 'AggregateOffer',
			priceCurrency: 'RUB',
			lowPrice: Math.min(...pricingPrices),
			highPrice: Math.max(...pricingPrices),
			offerCount: PRICING_TIERS.length,
			offers: PRICING_TIERS.map((tier) => ({
				'@type': 'Offer',
				name: pricingTierMessages(tier.key)?.name() ?? tier.key,
				price: tier.monthlyPrice,
				priceCurrency: 'RUB',
				priceSpecification: {
					'@type': 'UnitPriceSpecification',
					price: tier.monthlyPrice,
					priceCurrency: 'RUB',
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
			icon: UserPlus,
			title: m.website_pricing_howitworks_step1_title,
			description: m.website_pricing_howitworks_step1_description,
			color: 'bg-arc-1'
		},
		{
			icon: Phone,
			title: m.website_pricing_howitworks_step2_title,
			description: m.website_pricing_howitworks_step2_description,
			color: 'bg-arc-2'
		},
		{
			icon: CreditCard,
			title: m.website_pricing_howitworks_step3_title,
			description: m.website_pricing_howitworks_step3_description,
			color: 'bg-arc-4'
		}
	];
</script>

<PageMeta title={m.website_pricing_meta_title()} description={m.website_pricing_meta_description()} />

<JsonLd value={faqJsonLd} />
<JsonLd value={pricingJsonLd} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     PRICING HERO — Tiered pricing with monthly/annual toggle
     ═══════════════════════════════════════════════════════════════════════════ -->
<section aria-label={m.website_pricing_hero_title()} class="relative overflow-hidden pb-20 sm:pb-28 lg:pb-36">
	<HeroAmbience />

	<div class="website-container relative pt-20 sm:pt-40 lg:pt-48">
		<div class="mx-auto max-w-4xl text-center">
			<h1 class="text-foreground text-4xl font-extrabold tracking-tight sm:text-5xl lg:text-6xl">
				{m.website_pricing_hero_title()}
			</h1>
			<p class="text-muted-foreground/80 mx-auto mt-6 max-w-2xl font-serif text-base italic sm:text-lg">
				{m.website_pricing_hero_subtitle()}
			</p>

			<PricingTierCards {isAnnual} ontoggle={(v) => (isAnnual = v)} />
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     WHAT'S INCLUDED — 6 FeatureCards
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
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
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     ROI SAVINGS CALCULATOR
     ═══════════════════════════════════════════════════════════════════════════ -->
<RoiCalculator {isAnnual} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     HOW IT WORKS — 3 Steps
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_howitworks_title()}{/snippet}
		</SectionHeading>
		<ScrollSteps {steps} layout="three" />
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     PAYMENT RAILS — Card vs wire transfer for Russian legal entities
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_rails_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_rails_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-4xl gap-6 sm:grid-cols-2">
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
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_methods()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_receipt()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_refund()}
					</li>
				</ul>
			</div>

			<!-- Wire transfer rail -->
			<div
				class={wireSoon
					? 'bg-card/50 shadow-soft rounded-2xl p-6 opacity-60 backdrop-blur-sm sm:p-8'
					: 'bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm sm:p-8'}
				aria-disabled={wireSoon || undefined}
			>
				<div class="mb-4 flex items-center gap-3">
					<div class={wireSoon ? 'bg-accent/10 rounded-xl p-2.5 grayscale' : 'bg-accent/10 rounded-xl p-2.5'}>
						<Landmark class="text-accent h-6 w-6" aria-hidden="true" />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.website_pricing_rails_wire_title()}</h3>
					{#if wireSoon}
						<Badge variant="secondary">{m.integrations_comingsoon()}</Badge>
					{/if}
				</div>
				<p class="text-muted-foreground text-sm leading-relaxed">
					{m.website_pricing_rails_wire_description()}
				</p>
				<ul class="mt-6 space-y-3 text-sm">
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_forms()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_accounting()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CircleCheck class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_manual()}
					</li>
				</ul>
			</div>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     FAQ
     ═══════════════════════════════════════════════════════════════════════════ -->
<FaqSection items={customFaqItems} />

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
