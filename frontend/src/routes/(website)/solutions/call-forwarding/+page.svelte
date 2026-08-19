<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { faqItems } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { buildFaqJsonLd, buildHowToJsonLd } from '$lib/seo';
	import { copyText } from '$lib/utils';
	import { toast } from 'svelte-sonner';
	import { Check, Copy, Gift, Hash, PhoneCall, PhoneForwarded, Server, Shield, Timer } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import HeroSection from '$lib/components/website/HeroSection.svelte';
	import HeroHeading from '$lib/components/website/HeroHeading.svelte';
	import TagBadge from '$lib/components/website/TagBadge.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import TrustBar from '$lib/components/website/TrustBar.svelte';
	import OperatorGrid from '$lib/components/website/OperatorGrid.svelte';
	import LiveDemoCall from '$lib/components/website/LiveDemoCall.svelte';
	import VoiceOrb from '$lib/components/ui/voice-orb/VoiceOrb.svelte';
	import { FORWARDING_CODES, FORWARDING_OPERATORS } from '$lib/data/forwarding-operators';

	let copied = $state<string | null>(null);

	async function copyCode(code: string) {
		if (!(await copyText(code))) {
			toast.error(m.website_forwarding_copy_failed());
			return;
		}
		copied = code;
		toast.success(m.website_forwarding_code_copied());
		setTimeout(() => (copied = null), 2000);
	}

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

	<LiveDemoCall context="call-forwarding" />
</HeroSection>

<TrustBar
	label={m.website_forwarding_hero_badge()}
	items={[
		{ icon: Shield, label: m.website_trust_152fz() },
		{ icon: Server, label: m.website_trust_ruhosted() },
		{ icon: Timer, label: m.website_trust_latency() },
		{ icon: Gift, label: m.website_trust_zerosetup(), iconClass: 'text-accent/70' }
	]}
/>

<Section ariaLabel={m.website_forwarding_steps_title()}>
	<div class="website-container">
		<SectionHeading class="mx-auto max-w-3xl">
			{#snippet title()}{m.website_forwarding_steps_title()}{/snippet}
			{#snippet subtitle()}{m.website_forwarding_steps_subtitle()}{/snippet}
		</SectionHeading>

		<div class="mt-12 grid gap-6 md:grid-cols-3">
			{#each steps as step, index (step.title)}
				<FeatureCard icon={step.icon} step="0{index + 1}" title={step.title()} description={step.description()} />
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

		<div class="glass-frosted shadow-soft mx-auto mt-12 max-w-2xl rounded-2xl p-6">
			<div class="flex flex-col gap-4 sm:hidden">
				{#each FORWARDING_CODES as row (row.mode)}
					<div class="border-border/50 not-first:border-t not-first:pt-4">
						<p class="text-foreground text-sm font-semibold">{row.mode}</p>
						<div class="mt-2 flex flex-col gap-1">
							{#each [[m.website_forwarding_codes_col_activate(), row.activate], [m.website_forwarding_codes_col_check(), row.check], [m.website_forwarding_codes_col_deactivate(), row.deactivate]] as [label, code] (label)}
								<button
									type="button"
									onclick={() => copyCode(code)}
									data-pressable
									aria-label={`${label}: ${m.website_forwarding_copy_code()}`}
									class="hover:bg-muted focus-visible:ring-ring flex min-h-11 w-full items-center justify-between gap-3 rounded-md px-2 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none"
								>
									<span class="text-muted-foreground shrink-0 text-xs">{label}</span>
									<span class="flex items-center gap-2 font-mono text-sm">
										{code}
										{#if copied === code}
											<Check class="text-success-700 h-4 w-4 shrink-0" aria-hidden="true" />
										{:else}
											<Copy class="text-muted-foreground h-4 w-4 shrink-0" aria-hidden="true" />
										{/if}
									</span>
								</button>
							{/each}
						</div>
					</div>
				{/each}
			</div>

			<div class="hidden overflow-x-auto sm:block">
				<table class="w-full text-sm">
					<thead>
						<tr class="text-muted-foreground text-left">
							<th class="pr-4 pb-3 font-medium">{m.website_forwarding_codes_col_mode()}</th>
							<th class="pr-4 pb-3 font-medium">{m.website_forwarding_codes_col_activate()}</th>
							<th class="pr-4 pb-3 font-medium">{m.website_forwarding_codes_col_check()}</th>
							<th class="pb-3 font-medium">{m.website_forwarding_codes_col_deactivate()}</th>
						</tr>
					</thead>
					<tbody class="text-foreground">
						{#each FORWARDING_CODES as row (row.mode)}
							<tr class="border-border/50 border-t">
								<td class="py-3 pr-4">{row.mode}</td>
								{#each [row.activate, row.check, row.deactivate] as code, i (i)}
									<td class={i === 2 ? 'py-3' : 'py-3 pr-4'}>
										<button
											type="button"
											onclick={() => copyCode(code)}
											data-pressable
											aria-label={m.website_forwarding_copy_code()}
											class="hover:bg-muted focus-visible:ring-ring inline-flex min-h-11 items-center gap-1.5 rounded-md px-1.5 font-mono text-xs transition-colors focus-visible:ring-2 focus-visible:outline-none sm:text-sm"
										>
											{code}
											{#if copied === code}
												<Check class="text-success-700 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
											{:else}
												<Copy class="text-muted-foreground h-3.5 w-3.5 shrink-0" aria-hidden="true" />
											{/if}
										</button>
									</td>
								{/each}
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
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

		<div class="mt-12">
			<OperatorGrid operators={FORWARDING_OPERATORS} showFallback />
		</div>
	</div>
</Section>

<FaqSection items={faqItems(FAQ_KEYS)} idPrefix="call-forwarding-faq" />

<CtaSection
	title={m.website_forwarding_cta_title()}
	subtitle={m.website_forwarding_cta_subtitle()}
	primaryHref={localizeHref('/register')}
	primaryLabel={m.website_missedcalls_hero_cta()}
	secondaryHref={localizeHref('/pricing')}
	secondaryLabel={m.website_missedcalls_hero_cta_secondary()}
/>
