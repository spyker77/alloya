<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { localizeHref } from '$lib/i18n/runtime';
	import {
		AudioLines,
		Phone,
		BookOpen,
		BarChart3,
		Plug,
		ShieldCheck,
		UserPlus,
		CreditCard,
		CheckCircle2,
		Landmark
	} from 'lucide-svelte';
	import { cn } from '$lib/utils';
	import { faqEntryMessages, FAQ_KEYS_ORDERED, pricingTierMessages } from '$lib/i18n/lookups.js';
	import { PRICING_TIERS } from '$lib/data/pricing';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import HeroAmbience from '$lib/components/website/HeroAmbience.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import PricingTierCards from '$lib/components/website/PricingTierCards.svelte';
	import RoiCalculator from '$lib/components/website/RoiCalculator.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';

	// Order is the single source of truth in lookups.ts → FAQ_KEYS_ORDERED.
	// Both render (FaqSection) and JSON-LD schema (here) read the same list.
	const faqKeys = FAQ_KEYS_ORDERED;
	const faqJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'FAQPage',
		mainEntity: faqKeys.map((key) => ({
			'@type': 'Question',
			name: faqEntryMessages(key)?.q() ?? '',
			acceptedAnswer: {
				'@type': 'Answer',
				text: faqEntryMessages(key)?.a() ?? ''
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

	let stepsEl: HTMLElement | undefined = $state();
	let stepsProgress = $state(0);
	const stepThresholds = [0, 0.5, 1.0];

	function getStepLineProgress(segmentIndex: number): number {
		const start = stepThresholds[segmentIndex];
		const end = stepThresholds[segmentIndex + 1];
		if (stepsProgress <= start) return 0;
		if (stepsProgress >= end) return 1;
		return (stepsProgress - start) / (end - start);
	}

	$effect(() => {
		if (!stepsEl) return;

		function handleScroll() {
			if (!stepsEl) return;
			const rect = stepsEl.getBoundingClientRect();
			const viewH = window.innerHeight;
			const start = viewH * 0.8;
			const end = viewH * 0.2;

			if (rect.top >= start) {
				stepsProgress = 0;
			} else if (rect.top <= end) {
				stepsProgress = 1;
			} else {
				stepsProgress = (start - rect.top) / (start - end);
			}
		}

		handleScroll();
		window.addEventListener('scroll', handleScroll, { passive: true });
		return () => window.removeEventListener('scroll', handleScroll);
	});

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
				icon={BarChart3}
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
<section bind:this={stepsEl} class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_howitworks_title()}{/snippet}
		</SectionHeading>

		<div class="grid grid-cols-1 gap-8 sm:grid-cols-3 lg:gap-6">
			{#each steps as step, i (i)}
				{@const isActive = stepsProgress >= stepThresholds[i]}
				<div class="group relative text-center">
					<div class="mb-6 flex flex-col items-center">
						{#if i < steps.length - 1}
							<div class="absolute top-8 left-[calc(50%+2rem)] hidden h-0.5 w-[calc(100%-4rem)] sm:block">
								<div class="border-border/50 absolute inset-0 border-t-2 border-dashed"></div>
								<div
									class="bg-primary absolute inset-y-0 left-0 h-0.5 rounded-full transition-[width] duration-500 ease-out"
									style:width="{getStepLineProgress(i) * 100}%"
								></div>
							</div>
						{/if}

						<div
							class={cn(
								'shadow-soft relative flex h-16 w-16 items-center justify-center rounded-2xl transition-colors duration-300',
								isActive ? cn(step.color) : 'bg-muted border-border border'
							)}
						>
							<step.icon
								class={cn('h-7 w-7 transition-colors duration-300', isActive ? 'text-white' : 'text-muted-foreground')}
								aria-hidden="true"
							/>
							{#if isActive}
								<div
									class="glow-primary-ring absolute inset-0 rounded-2xl opacity-0 transition-opacity duration-300"
									class:opacity-40={isActive}
								></div>
							{/if}
							<div
								class={cn(
									'absolute -right-2 -bottom-2 flex h-6 w-6 items-center justify-center rounded-full border text-xs font-bold shadow-sm transition-all duration-300',
									isActive
										? 'border-primary/40 bg-background text-primary animate-lifecycle-pop shadow-md'
										: 'bg-background border-border text-muted-foreground'
								)}
							>
								{i + 1}
							</div>
						</div>
					</div>

					<h3
						class={cn(
							'mb-2 text-lg font-semibold transition-colors duration-300',
							isActive ? 'text-foreground' : 'text-muted-foreground'
						)}
					>
						{step.title()}
					</h3>
					<p class="text-muted-foreground mx-auto max-w-xs text-sm leading-relaxed">
						{step.description()}
					</p>
				</div>
			{/each}
		</div>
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
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_methods()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_receipt()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_card_feature_refund()}
					</li>
				</ul>
			</div>

			<!-- Wire transfer rail -->
			<div class="bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm sm:p-8">
				<div class="mb-4 flex items-center gap-3">
					<div class="bg-accent/10 rounded-xl p-2.5">
						<Landmark class="text-accent h-6 w-6" aria-hidden="true" />
					</div>
					<h3 class="text-foreground text-xl font-semibold">{m.website_pricing_rails_wire_title()}</h3>
				</div>
				<p class="text-muted-foreground text-sm leading-relaxed">
					{m.website_pricing_rails_wire_description()}
				</p>
				<ul class="mt-6 space-y-3 text-sm">
					<li class="text-foreground/90 flex items-start gap-2">
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_forms()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
						{m.website_pricing_rails_wire_feature_accounting()}
					</li>
					<li class="text-foreground/90 flex items-start gap-2">
						<CheckCircle2 class="text-success mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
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
