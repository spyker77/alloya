<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';

	import { Button } from '#lib/components/ui/button/index.js';
	import {
		Brain,
		UsersRound,
		Clock3,
		Headphones,
		AudioLines,
		ArrowRight,
		Server,
		Sparkles,
		Gift
	} from '@lucide/svelte';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import ComparisonSection from '#lib/components/website/ComparisonSection.svelte';
	import LifecycleSection from '#lib/components/website/LifecycleSection.svelte';
	import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';

	import VoiceOrb from '#lib/components/ui/voice-orb/VoiceOrb.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import TrustBar from '#lib/components/website/TrustBar.svelte';
	import HeroSection from '#lib/components/website/HeroSection.svelte';
	import TagBadge from '#lib/components/website/TagBadge.svelte';
	import TextReveal from '#lib/components/website/TextReveal.svelte';
</script>

<PageMeta title={m.website_meta_hometitle()} description={m.website_meta_homedescription()} />

<HeroSection ariaLabel={m.website_sections_hero()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
		/>
	{/snippet}

	<div class="mb-6 flex justify-center">
		<TagBadge icon={AudioLines} label={m.website_hero_badge()} />
	</div>

	<h1 class="text-foreground text-4xl font-extrabold tracking-tight text-balance sm:text-5xl lg:text-6xl xl:text-7xl">
		{m.website_hero_titleline1()}<TextReveal delay={600}
			><span class="text-primary">{m.website_hero_titlehighlight()}</span></TextReveal
		>
	</h1>

	<p class="text-foreground mx-auto mt-6 max-w-2xl font-serif text-base italic sm:text-lg">
		{m.website_hero_subtitle()}
	</p>

	<LiveDemoCall />

	<div class="mt-6 flex flex-wrap items-center justify-center gap-4">
		<Button href="/platform" variant="link" class="h-auto min-h-11 max-w-full gap-2 whitespace-normal">
			<span class="text-balance">{m.website_hero_secondarycta()}</span>
			<ArrowRight class="h-4 w-4" aria-hidden="true" />
		</Button>
	</div>
</HeroSection>

<TrustBar
	label={m.website_sections_trustsignals()}
	items={[
		{ icon: Server, label: m.website_trust_152fz() },
		{ icon: Clock3, label: m.website_trust_availability() },
		{ icon: AudioLines, label: m.website_trust_yandexai() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

<Section
	ariaLabel={m.website_sections_keydifferentiators()}
	class="[contain-intrinsic-size:auto_800px] [content-visibility:auto]"
>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_differentiators_title()}{/snippet}
			{#snippet subtitle()}{m.website_differentiators_subtitle()}{/snippet}
		</SectionHeading>

		<div class="grid grid-cols-1 gap-6 md:grid-cols-2">
			<FeatureCard
				icon={Sparkles}
				title={m.website_differentiators_selfimprove_title()}
				description={m.website_differentiators_selfimprove_description()}
				stat={m.website_differentiators_selfimprove_stat()}
				statLabel={m.website_differentiators_selfimprove_statlabel()}
				class="md:row-span-4 md:grid md:grid-rows-subgrid md:gap-y-0"
			/>
			<FeatureCard
				icon={UsersRound}
				title={m.website_differentiators_teams_title()}
				description={m.website_differentiators_teams_description()}
				stat={m.website_differentiators_teams_stat()}
				statLabel={m.website_differentiators_teams_statlabel()}
				class="md:row-span-4 md:grid md:grid-rows-subgrid md:gap-y-0"
			/>
			<FeatureCard
				icon={Headphones}
				title={m.website_differentiators_listening_title()}
				description={m.website_differentiators_listening_description()}
				stat={m.website_differentiators_listening_stat()}
				statLabel={m.website_differentiators_listening_statlabel()}
				class="md:row-span-4 md:grid md:grid-rows-subgrid md:gap-y-0"
			/>
			<FeatureCard
				icon={Brain}
				title={m.website_differentiators_sentiment_title()}
				description={m.website_differentiators_sentiment_description()}
				stat={m.website_differentiators_sentiment_stat()}
				statLabel={m.website_differentiators_sentiment_statlabel()}
				class="md:row-span-4 md:grid md:grid-rows-subgrid md:gap-y-0"
			/>
		</div>
	</div>
</Section>

<ComparisonSection />

<LifecycleSection heading={m.website_lifecycle_title()} />

<CtaSection
	title={m.website_cta_title()}
	subtitle={m.website_cta_subtitle()}
	compact
	primaryHref="/register"
	primaryLabel={m.website_pricing_alt_cta_register()}
	secondaryHref="/pricing"
	secondaryLabel={m.website_cta_primary()}
/>
