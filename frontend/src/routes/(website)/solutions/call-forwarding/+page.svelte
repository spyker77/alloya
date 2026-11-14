<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { faqItems } from '#lib/i18n/lookups-website.js';

	import { page } from '$app/state';
	import { buildFaqJsonLd, buildHowToJsonLd } from '#lib/seo.js';
	import ForwardingCodes from '#lib/components/website/ForwardingCodes.svelte';
	import { Copy, Gift, Hash, PhoneCall, PhoneForwarded, Server, Clock3, AudioLines } from '@lucide/svelte';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import FeatureCard from '#lib/components/website/FeatureCard.svelte';
	import SectionHeading from '#lib/components/website/SectionHeading.svelte';
	import HeroSection from '#lib/components/website/HeroSection.svelte';
	import HeroHeading from '#lib/components/website/HeroHeading.svelte';
	import TagBadge from '#lib/components/website/TagBadge.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import TrustBar from '#lib/components/website/TrustBar.svelte';
	import OperatorGrid from '#lib/components/website/OperatorGrid.svelte';
	import LiveDemoCall from '#lib/components/website/LiveDemoCall.svelte';
	import VoiceOrb from '#lib/components/ui/voice-orb/VoiceOrb.svelte';
	import { FORWARDING_OPERATORS } from '#lib/data/forwarding-operators.js';

	const FAQ_KEYS = ['keepnumber', 'forwardingclient', 'forwardingcost', 'trial'] as const;

	const steps = [
		{ icon: Copy, title: m.website_forwarding_step1_title, description: m.website_forwarding_step1_description },
		{ icon: Hash, title: m.website_forwarding_step2_title, description: m.website_forwarding_step2_description },
		{
			icon: PhoneCall,
			title: m.website_forwarding_step3_title,
			description: m.website_forwarding_step3_description
		}
	];

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: m.website_nav_home(), item: `${page.url.origin}/` },
			{
				'@type': 'ListItem',
				position: 2,
				name: m.website_forwarding_hero_badge(),
				item: `${page.url.origin}/solutions/call-forwarding`
			}
		]
	});
	const faqJsonLd = buildFaqJsonLd(faqItems(FAQ_KEYS).map((e) => ({ question: e.q(), answer: e.a() })));
	const howToJsonLd = buildHowToJsonLd(
		m.website_forwarding_steps_title(),
		steps.map((s) => ({ name: s.title(), text: s.description() }))
	);
</script>

<PageMeta title={m.website_forwarding_meta_title()} description={m.website_forwarding_meta_description()} />

<JsonLd value={breadcrumbJsonLd} />
<JsonLd value={faqJsonLd} />
<JsonLd value={howToJsonLd} />

<HeroSection ariaLabel={m.website_forwarding_hero_badge()} size="immersive">
	{#snippet decoration()}
		<VoiceOrb
			class="absolute inset-0 [mask-image:radial-gradient(ellipse_90%_85%_at_50%_50%,black_30%,transparent_92%)]"
		/>
	{/snippet}

	<TagBadge icon={PhoneForwarded} label={m.website_forwarding_hero_badge()} class="mx-auto mb-6" />
	<HeroHeading title={m.website_forwarding_hero_title()} subtitle={m.website_forwarding_hero_subtitle()} />

	<LiveDemoCall />
</HeroSection>

<TrustBar
	label={m.website_forwarding_hero_badge()}
	items={[
		{ icon: Clock3, label: m.website_trust_availability() },
		{ icon: Server, label: m.website_trust_152fz() },
		{ icon: AudioLines, label: m.website_trust_yandexai() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

<Section ariaLabel={m.website_forwarding_steps_title()}>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_forwarding_steps_title()}{/snippet}
			{#snippet subtitle()}{m.website_forwarding_steps_subtitle()}{/snippet}
		</SectionHeading>

		<div class="grid gap-6 md:grid-cols-3">
			{#each steps as step (step.title)}
				<FeatureCard icon={step.icon} title={step.title()} description={step.description()} />
			{/each}
		</div>
	</div>
</Section>

<Section ariaLabel={m.website_forwarding_codes_title()}>
	<span id="codes" class="sr-only"></span>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_forwarding_codes_title()}{/snippet}
			{#snippet subtitle()}{m.website_forwarding_codes_subtitle()}{/snippet}
		</SectionHeading>

		<div class="surface-frosted border-surface-border shadow-soft mx-auto max-w-2xl rounded-2xl border p-6">
			<ForwardingCodes />
			<p class="text-muted-foreground mt-4 text-sm leading-relaxed">{m.website_forwarding_timer_note()}</p>
			<p class="text-muted-foreground mt-2 text-sm leading-relaxed">{m.website_forwarding_masteroff_note()}</p>
		</div>
	</div>
</Section>

<Section ariaLabel={m.website_forwarding_ops_title()}>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_forwarding_ops_title()}{/snippet}
			{#snippet subtitle()}{m.website_forwarding_ops_subtitle()}{/snippet}
		</SectionHeading>

		<OperatorGrid operators={FORWARDING_OPERATORS} showFallback />
	</div>
</Section>

<FaqSection items={faqItems(FAQ_KEYS)} idPrefix="call-forwarding-faq" />

<CtaSection
	title={m.website_forwarding_cta_title()}
	subtitle={m.website_forwarding_cta_subtitle()}
	primaryHref="/register"
	primaryLabel={m.website_missedcalls_hero_cta()}
	secondaryHref="/pricing"
	secondaryLabel={m.website_missedcalls_hero_cta_secondary()}
/>
