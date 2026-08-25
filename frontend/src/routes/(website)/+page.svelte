<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { Button } from '$lib/components/ui/button';
	import {
		Brain,
		UsersRound,
		Shield,
		Headphones,
		AudioLines,
		ArrowRight,
		Timer,
		Server,
		Sparkles,
		Gift
	} from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import ComparisonSection from '$lib/components/website/ComparisonSection.svelte';
	import LifecycleSection from '$lib/components/website/LifecycleSection.svelte';
	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
	import { demoCallOrb } from '$lib/stores/demo-call-orb.svelte';

	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import HeroSection from '$lib/components/website/HeroSection.svelte';
	import TagBadge from '$lib/components/website/TagBadge.svelte';
	import TextReveal from '$lib/components/website/TextReveal.svelte';
</script>

<PageMeta title={m.website_meta_hometitle()} description={m.website_meta_homedescription()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     HERO SECTION
     ═══════════════════════════════════════════════════════════════════════════ -->
<HeroSection ariaLabel={m.website_sections_hero()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
			amplitude={demoCallOrb.amplitude}
			reactive={demoCallOrb.active}
		/>
	{/snippet}

	<!-- Badge -->
	<div class="mb-6 flex justify-center">
		<TagBadge icon={AudioLines} label={m.website_hero_badge()} />
	</div>

	<h1 class="text-foreground text-4xl font-extrabold tracking-tight text-balance sm:text-5xl lg:text-6xl xl:text-7xl">
		{m.website_hero_titleline1()}<TextReveal delay={600}
			><span class="text-primary">{m.website_hero_titlehighlight()}</span></TextReveal
		>
	</h1>

	<!-- Footnote (Lebedev-style plakat addendum). `text-foreground` so it
	     auto-inverts visibly with theme; italic + serif + smaller size
	     keeps the secondary-aside character without relying on muting. -->
	<p class="text-foreground mx-auto mt-6 max-w-2xl font-serif text-base italic sm:text-lg">
		{m.website_hero_subtitle()}
	</p>

	<!-- Test Call Funnel -->
	<LiveDemoCall />

	<!-- Secondary CTAs -->
	<div class="mt-6 flex flex-wrap items-center justify-center gap-4">
		<Button href={localizeHref('/platform')} variant="link" class="text-muted-foreground hover:text-primary gap-2">
			{m.website_hero_secondarycta()}
			<ArrowRight class="h-4 w-4" aria-hidden="true" />
		</Button>
	</div>
</HeroSection>

<!-- ═══════════════════════════════════════════════════════════════════════════
     TRUST SIGNALS (lightweight, no client logos yet)
     ═══════════════════════════════════════════════════════════════════════════ -->
<TrustBar
	label={m.website_sections_trustsignals()}
	items={[
		{ icon: Server, label: m.website_trust_ruhosted() },
		{ icon: Shield, label: m.website_trust_152fz() },
		{ icon: Timer, label: m.website_trust_latency() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

<!-- ═══════════════════════════════════════════════════════════════════════════
     DIFFERENTIATORS — What makes us different (with quantified stats)
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section
	ariaLabel={m.website_sections_keydifferentiators()}
	class="[contain-intrinsic-size:auto_800px] [content-visibility:auto]"
>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_differentiators_title()}{/snippet}
			{#snippet subtitle()}{m.website_differentiators_subtitle()}{/snippet}
		</SectionHeading>

		<!-- 2×2 narrative grid: learns → team → control → feel -->
		<div class="grid grid-cols-1 gap-6 sm:grid-cols-2">
			<FeatureCard
				icon={Sparkles}
				title={m.website_differentiators_selfimprove_title()}
				description={m.website_differentiators_selfimprove_description()}
				stat={m.website_differentiators_selfimprove_stat()}
				statLabel={m.website_differentiators_selfimprove_statlabel()}
			/>
			<FeatureCard
				icon={UsersRound}
				title={m.website_differentiators_teams_title()}
				description={m.website_differentiators_teams_description()}
				stat={m.website_differentiators_teams_stat()}
				statLabel={m.website_differentiators_teams_statlabel()}
			/>
			<FeatureCard
				icon={Headphones}
				title={m.website_differentiators_listening_title()}
				description={m.website_differentiators_listening_description()}
				stat={m.website_differentiators_listening_stat()}
				statLabel={m.website_differentiators_listening_statlabel()}
			/>
			<FeatureCard
				icon={Brain}
				title={m.website_differentiators_sentiment_title()}
				description={m.website_differentiators_sentiment_description()}
				stat={m.website_differentiators_sentiment_stat()}
				statLabel={m.website_differentiators_sentiment_statlabel()}
			/>
		</div>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     VS LEGACY — Objection-handling against bad IVR memories
     ═══════════════════════════════════════════════════════════════════════════ -->
<ComparisonSection />

<!-- ═══════════════════════════════════════════════════════════════════════════
     LIFECYCLE — From onboarding to optimization
     ═══════════════════════════════════════════════════════════════════════════ -->
<LifecycleSection />

<!-- ═══════════════════════════════════════════════════════════════════════════
     FINAL CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection
	title={m.website_cta_title()}
	subtitle={m.website_cta_subtitle()}
	compact
	primaryHref={localizeHref('/pricing')}
/>
