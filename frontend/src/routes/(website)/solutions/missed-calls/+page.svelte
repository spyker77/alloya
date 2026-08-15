<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { faqItems } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { Headset, PhoneForwarded, Shield, Timer, Gift, BookOpen, Send } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import ComparisonSection from '$lib/components/website/ComparisonSection.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import VerticalLossCalculator from '$lib/components/website/VerticalLossCalculator.svelte';
	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import TagBadge from '$lib/components/website/TagBadge.svelte';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import HeroSection from '$lib/components/website/HeroSection.svelte';
	import HeroHeading from '$lib/components/website/HeroHeading.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	const calcVertical = {
		lossCalc: {
			missedPerMonth: { min: 10, max: 300, step: 5, default: 60 },
			avgCheck: { min: 500, max: 50_000, step: 500, default: 3000 },
			bookingShare: 0.5
		}
	};

	const FAQ_KEYS = ['keepnumber', 'transfer', 'setup', 'trial'] as const;

	const steps = [
		{
			icon: PhoneForwarded,
			title: m.website_missedcalls_step1_title,
			description: m.website_missedcalls_step1_description
		},
		{ icon: BookOpen, title: m.website_missedcalls_step2_title, description: m.website_missedcalls_step2_description },
		{ icon: Send, title: m.website_missedcalls_step3_title, description: m.website_missedcalls_step3_description }
	];

	const trustItems = [
		{ icon: Headset, label: m.website_missedcalls_trust_transfer() },
		{ icon: Shield, label: m.website_missedcalls_trust_number() },
		{ icon: Timer, label: m.website_missedcalls_trust_law() },
		{ icon: Gift, label: m.website_missedcalls_trust_trial() }
	];

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: 'Главная', item: `${page.url.origin}/` },
			{
				'@type': 'ListItem',
				position: 2,
				name: m.website_missedcalls_hero_badge(),
				item: `${page.url.origin}/solutions/missed-calls`
			}
		]
	});

	const faqJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'FAQPage',
		mainEntity: faqItems(FAQ_KEYS).map((entry) => ({
			'@type': 'Question',
			name: entry.q(),
			acceptedAnswer: { '@type': 'Answer', text: entry.a() }
		}))
	});
</script>

<PageMeta title={m.website_missedcalls_meta_title()} description={m.website_missedcalls_meta_description()} />

<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={faqJsonLd} />

<HeroSection ariaLabel={m.website_missedcalls_hero_badge()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
		/>
	{/snippet}

	<TagBadge icon={PhoneForwarded} label={m.website_missedcalls_hero_badge()} class="mx-auto mb-6" />

	<HeroHeading title={m.website_missedcalls_hero_title()} subtitle={m.website_missedcalls_hero_subtitle()} />

	<div class="mx-auto mt-10 max-w-2xl">
		<LiveDemoCall context="missed-calls" />
	</div>
</HeroSection>

<TrustBar items={trustItems} label={m.website_missedcalls_hero_badge()} />

<Section>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_missedcalls_steps_title()}{/snippet}
			{#snippet subtitle()}{m.website_missedcalls_steps_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mt-12 grid gap-6 md:grid-cols-3">
			{#each steps as step, index (step.title)}
				<div class="bg-card/50 shadow-soft rounded-2xl p-6 backdrop-blur-sm">
					<div class="flex items-center gap-3">
						<div class="bg-primary/15 flex h-10 w-10 items-center justify-center rounded-xl">
							<step.icon class="text-primary h-5 w-5" />
						</div>
						<span class="text-muted-foreground text-sm font-semibold tracking-wide">0{index + 1}</span>
					</div>
					<h3 class="text-foreground mt-4 font-semibold">{step.title()}</h3>
					<p class="text-muted-foreground mt-2 text-sm leading-relaxed">{step.description()}</p>
				</div>
			{/each}
		</div>
	</div>
</Section>

<ComparisonSection />

<VerticalLossCalculator vertical={calcVertical} />

<FaqSection items={faqItems(FAQ_KEYS)} idPrefix="missed-calls-faq" />

<CtaSection
	title={m.website_missedcalls_cta_title()}
	subtitle={m.website_missedcalls_cta_subtitle()}
	primaryHref={localizeHref('/register')}
	primaryLabel={m.website_missedcalls_hero_cta()}
	secondaryHref={localizeHref('/pricing')}
	secondaryLabel={m.website_missedcalls_hero_cta_secondary()}
/>
