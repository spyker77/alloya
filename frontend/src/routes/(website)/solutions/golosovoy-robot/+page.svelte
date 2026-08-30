<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { faqItems } from '$lib/i18n/lookups-website';
	import { page } from '$app/state';
	import { localizeHref } from '$lib/i18n/runtime';
	import { buildFaqJsonLd } from '$lib/seo';
	import { Bot, Gift, MessageCircleQuestionMark, RefreshCw, Server, Shield, Sparkles, Volume2 } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import HeroSection from '$lib/components/website/HeroSection.svelte';
	import HeroHeading from '$lib/components/website/HeroHeading.svelte';
	import TagBadge from '$lib/components/website/TagBadge.svelte';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
	import ComparisonSection from '$lib/components/website/ComparisonSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';

	const FAQ_KEYS = ['scripts', 'aidetection', 'mistakes', 'transfer'] as const;

	const steps = [
		{
			icon: MessageCircleQuestionMark,
			title: m.website_voicerobot_step1_title,
			description: m.website_voicerobot_step1_description
		},
		{ icon: Volume2, title: m.website_voicerobot_step2_title, description: m.website_voicerobot_step2_description },
		{ icon: RefreshCw, title: m.website_voicerobot_step3_title, description: m.website_voicerobot_step3_description }
	];

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: m.website_nav_home(), item: `${page.url.origin}/` },
			{
				'@type': 'ListItem',
				position: 2,
				name: m.website_voicerobot_hero_badge(),
				item: `${page.url.origin}/solutions/golosovoy-robot`
			}
		]
	});
	const faqJsonLd = buildFaqJsonLd(faqItems(FAQ_KEYS).map((e) => ({ question: e.q(), answer: e.a() })));
</script>

<PageMeta title={m.website_voicerobot_meta_title()} description={m.website_voicerobot_meta_description()} />

<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={faqJsonLd} />

<HeroSection ariaLabel={m.website_voicerobot_hero_badge()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
		/>
	{/snippet}

	<TagBadge icon={Bot} label={m.website_voicerobot_hero_badge()} class="mx-auto mb-6" />

	<HeroHeading title={m.website_voicerobot_hero_title()} subtitle={m.website_voicerobot_hero_subtitle()} />

	<LiveDemoCall context="voice-robot" />
</HeroSection>

<TrustBar
	label={m.website_voicerobot_hero_badge()}
	items={[
		{ icon: Shield, label: m.website_trust_152fz() },
		{ icon: Server, label: m.website_trust_ruhosted() },
		{ icon: Sparkles, label: m.website_trust_yandexai() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

<Section>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_voicerobot_steps_title()}{/snippet}
			{#snippet subtitle()}{m.website_voicerobot_steps_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mt-12 grid gap-6 md:grid-cols-3">
			{#each steps as step, index (step.title)}
				<FeatureCard icon={step.icon} step="0{index + 1}" title={step.title()} description={step.description()} />
			{/each}
		</div>
	</div>
</Section>

<ComparisonSection />

<FaqSection items={faqItems(FAQ_KEYS)} idPrefix="voice-robot-faq" />

<CtaSection
	title={m.website_voicerobot_cta_title()}
	subtitle={m.website_voicerobot_cta_subtitle()}
	primaryHref={localizeHref('/register')}
	primaryLabel={m.website_missedcalls_hero_cta()}
	secondaryHref={localizeHref('/pricing')}
	secondaryLabel={m.website_missedcalls_hero_cta_secondary()}
/>
