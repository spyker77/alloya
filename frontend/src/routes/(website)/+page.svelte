<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { localizeHref } from '$lib/i18n/runtime';
	import { Button } from '$lib/components/ui/button';
	import {
		Brain,
		MessageCircle,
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
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import LifecycleSection from '$lib/components/website/LifecycleSection.svelte';
	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';

	import InteractiveWaveform from '$lib/components/website/InteractiveWaveform.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import HeroAmbience from '$lib/components/website/HeroAmbience.svelte';
	import TextReveal from '$lib/components/website/TextReveal.svelte';
</script>

<PageMeta title={m.website_meta_hometitle()} description={m.website_meta_homedescription()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     HERO SECTION
     ═══════════════════════════════════════════════════════════════════════════ -->
<section aria-label={m.website_sections_hero()} class="relative min-h-[85dvh] overflow-hidden pb-20 sm:pb-28 lg:pb-32">
	<!-- Cursor-reactive mesh + cool-blue/warm-amber edge glows -->
	<HeroAmbience />

	<!-- Interactive canvas waveform — reactive to pointer position -->
	<InteractiveWaveform class="absolute right-0 bottom-0 left-0 h-40 opacity-70 sm:h-56 lg:h-64" />

	<div class="website-container relative pt-20 sm:pt-40 lg:pt-52">
		<div class="mx-auto max-w-3xl text-center">
			<!-- Badge -->
			<div class="mb-6 flex justify-center">
				<div
					class="border-primary/20 bg-primary/5 text-primary inline-flex items-center gap-2 rounded-full border px-4 py-1.5 text-sm font-medium"
				>
					<AudioLines class="h-4 w-4" aria-hidden="true" />
					{m.website_hero_badge()}
				</div>
			</div>

			<!-- Headline: «Алло, я слушаю.» / "Hello, I'm listening." -->
			<h1 class="text-foreground text-4xl font-extrabold tracking-tight sm:text-5xl lg:text-6xl xl:text-7xl">
				{m.website_hero_titleline1()}<TextReveal delay={600}
					><span class="gradient-text">{m.website_hero_titlehighlight()}</span></TextReveal
				>
			</h1>

			<!-- Footnote (Lebedev-style plakat addendum) -->
			<p class="text-muted-foreground/80 mx-auto mt-6 max-w-2xl font-serif text-base italic sm:text-lg">
				{m.website_hero_subtitle()}
			</p>

			<!-- Test Call Funnel -->
			<div class="mx-auto mt-10 max-w-2xl">
				<LiveDemoCall />
			</div>

			<!-- Secondary CTAs -->
			<div class="mt-6 flex flex-wrap items-center justify-center gap-4">
				<Button href={localizeHref('/platform')} variant="link" class="text-muted-foreground hover:text-primary gap-2">
					{m.website_hero_secondarycta()}
					<ArrowRight class="h-4 w-4" aria-hidden="true" />
				</Button>
			</div>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     TRUST SIGNALS (lightweight, no client logos yet)
     ═══════════════════════════════════════════════════════════════════════════ -->
<TrustBar
	label={m.website_sections_trustsignals()}
	items={[
		{ icon: Server, label: m.website_trust_ruhosted(), delay: '0.5s' },
		{ icon: Shield, label: m.website_trust_152fz(), delay: '1s' },
		{ icon: Timer, label: m.website_trust_latency(), iconClass: 'text-accent/70', delay: '1.5s' },
		{ icon: Gift, label: m.website_trust_freetrial(), delay: '2s' }
	]}
/>

<!-- ═══════════════════════════════════════════════════════════════════════════
     DIFFERENTIATORS — What makes us different (with quantified stats)
     ═══════════════════════════════════════════════════════════════════════════ -->
<section
	aria-label={m.website_sections_keydifferentiators()}
	class="py-20 [contain-intrinsic-size:auto_800px] [content-visibility:auto] sm:py-28 lg:py-32"
>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_differentiators_title()}{/snippet}
			{#snippet subtitle()}{m.website_differentiators_subtitle()}{/snippet}
		</SectionHeading>

		<!-- 2×2 narrative grid: learn → listen → coach → feel -->
		<div class="grid grid-cols-1 gap-6 sm:grid-cols-2">
			<FeatureCard
				icon={Sparkles}
				title={m.website_differentiators_selfimprove_title()}
				description={m.website_differentiators_selfimprove_description()}
				stat={m.website_differentiators_selfimprove_stat()}
				statLabel={m.website_differentiators_selfimprove_statlabel()}
			/>
			<FeatureCard
				icon={Headphones}
				title={m.website_differentiators_listening_title()}
				description={m.website_differentiators_listening_description()}
				stat={m.website_differentiators_listening_stat()}
				statLabel={m.website_differentiators_listening_statlabel()}
			/>
			<FeatureCard
				icon={MessageCircle}
				title={m.website_differentiators_monitoring_title()}
				description={m.website_differentiators_monitoring_description()}
				stat={m.website_differentiators_monitoring_stat()}
				statLabel={m.website_differentiators_monitoring_statlabel()}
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
</section>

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
