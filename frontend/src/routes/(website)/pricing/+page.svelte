<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';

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
	} from '@lucide/svelte';
	import { PRICING_FAQ_KEYS, faqEntryMessages, pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import { PRICING_TIERS } from '#lib/data/pricing.js';
	import { REGION } from '#lib/region.js';
	import { BRAND } from '#lib/identity.js';
	import { buildFaqJsonLd } from '#lib/seo.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import PricingTierCards from '#lib/components/website/PricingTierCards.svelte';
	import RoiCalculator from '#lib/components/website/RoiCalculator.svelte';
	import ScrollSteps from '#lib/components/website/ScrollSteps.svelte';
	import PageHero from '#lib/components/website/PageHero.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';

	const faqJsonLd = $derived(
		buildFaqJsonLd(
			PRICING_FAQ_KEYS.map((key) => {
				const e = faqEntryMessages(key);
				return { question: e?.q() ?? '', answer: e?.a() ?? '' };
			})
		)
	);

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

	const steps = [
		{
			icon: CreditCard,
			title: m.website_pricing_howitworks_step1_title,
			description: m.website_pricing_howitworks_step1_description,
			color: 'bg-arc-1'
		},
		{
			icon: Users,
			title: m.website_pricing_howitworks_step2_title,
			description: m.website_pricing_howitworks_step2_description,
			color: 'bg-arc-2'
		},
		{
			icon: Hash,
			title: m.website_pricing_howitworks_step3_title,
			description: m.website_pricing_howitworks_step3_description,
			color: 'bg-arc-4'
		}
	] as const;
</script>

<PageMeta title={m.website_pricing_meta_title()} description={m.website_pricing_meta_description()} />

<JsonLd value={faqJsonLd} />
<JsonLd value={pricingJsonLd} />

<PageHero title={m.website_pricing_hero_title()} subtitle={m.website_pricing_hero_subtitle()} subtitleVariant="aside" />

<Section>
	<div class="website-container">
		<div class="mx-auto max-w-5xl">
			<PricingTierCards />
		</div>
	</div>
</Section>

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

<RoiCalculator />

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_howitworks_title()}{/snippet}
		</SectionHeading>
		<ScrollSteps {steps} layout="three" />
	</div>
</Section>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_pricing_rails_title()}{/snippet}
			{#snippet subtitle()}{m.website_pricing_rails_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-5xl grid-cols-1 gap-6 md:grid-cols-3">
			<div class="surface-frosted border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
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

			<div class="surface-frosted border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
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

			<div class="surface-frosted border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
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

<FaqSection />

<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	primaryHref="/register"
	primaryLabel={m.website_pricing_alt_cta_register()}
	secondaryHref="/platform"
	secondaryLabel={m.website_pricing_alt_cta_platform()}
/>
