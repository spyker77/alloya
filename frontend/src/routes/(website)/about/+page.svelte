<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { aboutValueMessages } from '$lib/i18n/lookups-website';
	import { MapPin, Shield, Heart, Zap, ShieldCheck } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import FeatureCard from '$lib/components/website/FeatureCard.svelte';
	import FounderCard from '$lib/components/website/FounderCard.svelte';
	import { CONTACTS } from '$lib/identity';
	const values = [
		{ key: 'humanity', icon: Heart },
		{ key: 'simplicity', icon: Zap },
		{ key: 'reliability', icon: ShieldCheck }
	] as const;
</script>

<PageMeta title={m.website_about_meta_title()} description={m.website_about_meta_description()} />

<PageHero title={m.website_about_hero_title()} subtitle={m.website_about_hero_subtitle()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     MISSION
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="pb-20 sm:pb-28 lg:pb-32">
	<div class="website-container">
		<div class="glass shadow-soft-lg mx-auto max-w-3xl rounded-3xl p-8 sm:p-12">
			<h2 class="text-foreground mb-4 text-2xl font-bold tracking-tight sm:text-3xl">
				{m.website_about_mission_title()}
			</h2>
			<p class="text-muted-foreground text-base leading-relaxed sm:text-lg">
				{m.website_about_mission_description()}
			</p>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     VALUES
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_about_values_title()}{/snippet}
		</SectionHeading>

		<div class="mx-auto max-w-4xl">
			<div class="grid grid-cols-1 gap-6 sm:grid-cols-3">
				{#each values as value (value.key)}
					<FeatureCard
						icon={value.icon}
						title={aboutValueMessages(value.key)?.title() ?? ''}
						description={aboutValueMessages(value.key)?.description() ?? ''}
					/>
				{/each}
			</div>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     FOUNDERS
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_about_founders_title()}{/snippet}
		</SectionHeading>

		<div class="mx-auto grid max-w-4xl grid-cols-1 gap-6 lg:grid-cols-2">
			<FounderCard
				name={m.website_about_founder1_name()}
				role={m.website_about_founder1_role()}
				bio={m.website_about_founder1_bio()}
				initials="EP"
				photo="/images/team/EP.webp"
				telegram={CONTACTS.CEO_TELEGRAM_URL}
			/>
			<FounderCard
				name={m.website_about_founder2_name()}
				role={m.website_about_founder2_role()}
				bio={m.website_about_founder2_bio()}
				initials="ES"
				photo="/images/team/ES.webp"
				telegram={CONTACTS.CTO_TELEGRAM_URL}
			/>
		</div>
	</div>
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     LOCATION
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<div
			class="glass shadow-soft-lg mx-auto flex max-w-3xl flex-col items-center gap-6 rounded-3xl p-8 text-center sm:p-12"
		>
			<div class="bg-primary/10 flex h-16 w-16 items-center justify-center rounded-2xl">
				<MapPin class="text-primary h-8 w-8" aria-hidden="true" />
			</div>
			<div>
				<h2 class="text-foreground mb-3 text-2xl font-bold tracking-tight sm:text-3xl">
					{m.website_about_location_title()}
				</h2>
				<p class="text-muted-foreground text-base leading-relaxed sm:text-lg">
					{m.website_about_location_description()}
				</p>
			</div>
			<div class="flex items-center gap-2 text-sm">
				<Shield class="text-primary h-4 w-4" aria-hidden="true" />
				<span class="text-muted-foreground">{m.website_trust_152fz()}</span>
			</div>
		</div>
	</div>
</section>
