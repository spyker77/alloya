<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { Banknote, FileText, Handshake } from 'lucide-svelte';
	import { LEGAL } from '$lib/legal';
	import { BRAND, CONTACTS } from '$lib/identity';
	import { buildFaqJsonLd } from '$lib/seo';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import PartnerTrackCards from '$lib/components/website/PartnerTrackCards.svelte';
	import PartnerEarningsProjector from '$lib/components/website/PartnerEarningsProjector.svelte';
	import ScrollSteps from '$lib/components/website/ScrollSteps.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import { Button } from '$lib/components/ui/button';
	import { PARTNER_TIERS } from '$lib/data/partner-tiers';

	const steps = [
		{
			icon: FileText,
			title: m.website_partners_howitworks_step1_title,
			description: m.website_partners_howitworks_step1_description,
			color: 'bg-arc-1'
		},
		{
			icon: Handshake,
			title: m.website_partners_howitworks_step2_title,
			description: m.website_partners_howitworks_step2_description,
			color: 'bg-arc-2'
		},
		{
			icon: Banknote,
			title: m.website_partners_howitworks_step3_title,
			description: m.website_partners_howitworks_step3_description,
			color: 'bg-arc-4'
		}
	] as const;

	const faqItems = [
		{ q: m.website_partners_faq_revshare_q, a: m.website_partners_faq_revshare_a },
		{ q: m.website_partners_faq_payout_q, a: m.website_partners_faq_payout_a },
		{ q: m.website_partners_faq_ownership_q, a: m.website_partners_faq_ownership_a },
		{ q: m.website_partners_faq_churn_q, a: m.website_partners_faq_churn_a },
		{ q: m.website_partners_faq_attribution_q, a: m.website_partners_faq_attribution_a },
		{ q: m.website_partners_faq_whitelabel_q, a: m.website_partners_faq_whitelabel_a }
	] as const;

	const faqJsonLd = $derived(buildFaqJsonLd(faqItems.map((entry) => ({ question: entry.q(), answer: entry.a() }))));

	const programJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Service',
		name: m.website_partners_jsonld_name({ brand: BRAND.NAME_RU }),
		serviceType: 'Affiliate / Reseller Program',
		provider: {
			'@type': 'Organization',
			name: BRAND.NAME_RU,
			legalName: LEGAL.ENTITY_NAME,
			url: page.url.origin,
			founder: [
				{
					'@type': 'Person',
					name: 'Покаташкин Евгений',
					jobTitle: 'CEO',
					sameAs: [CONTACTS.CEO_TELEGRAM_URL]
				},
				{
					'@type': 'Person',
					name: 'Саутин Евгений',
					jobTitle: 'CTO',
					sameAs: [CONTACTS.CTO_TELEGRAM_URL]
				}
			]
		},
		areaServed: ['RU'],
		offers: PARTNER_TIERS.map((tier) => {
			const pct = Math.round(tier.share * 100);
			const mrr = tier.threshold.toLocaleString('ru-RU');
			const name = {
				consultant: m.website_partners_track_consultant_name,
				integrator: m.website_partners_track_integrator_name,
				strategist: m.website_partners_track_strategist_name
			}[tier.key]();
			const description =
				tier.key === 'consultant'
					? m.website_partners_jsonld_desc_consultant({ pct })
					: tier.key === 'strategist'
						? m.website_partners_jsonld_desc_strategist({ pct, mrr })
						: m.website_partners_jsonld_desc_integrator({ pct, mrr });
			return { '@type': 'Offer', name, description, eligibleCustomerType: 'business' };
		})
	});
</script>

<PageMeta title={m.website_partners_meta_title()} description={m.website_partners_meta_description()} />

<JsonLd value={faqJsonLd} />
<JsonLd value={programJsonLd} />

<PageHero title={m.website_partners_hero_title()} subtitle={m.website_partners_hero_subtitle()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     TIERS
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section pad="bottom">
	<div class="website-container">
		<PartnerTrackCards />
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     HOW IT WORKS
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_partners_howitworks_title()}{/snippet}
		</SectionHeading>
		<div class="mt-10">
			<ScrollSteps {steps} layout="three" />
		</div>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     EARNINGS PROJECTOR
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_partners_projector_title()}{/snippet}
			{#snippet subtitle()}{m.website_partners_projector_subtitle()}{/snippet}
		</SectionHeading>
		<PartnerEarningsProjector />
		<p class="text-muted-foreground mx-auto mt-8 max-w-2xl text-center text-sm">
			{m.website_partners_projector_footnote()}
		</p>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     FAQ
     ═══════════════════════════════════════════════════════════════════════════ -->
<FaqSection
	heading={m.website_partners_faq_title()}
	subheading={m.website_partners_faq_subtitle()}
	items={faqItems}
	idPrefix="partners-faq"
/>

<!-- ═══════════════════════════════════════════════════════════════════════════
     BOTTOM CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection title={m.website_partners_alt_title()} subtitle={m.website_partners_alt_subtitle()} compact>
	<div class="mt-8 flex flex-col items-center justify-center gap-3 sm:flex-row">
		<Button href={localizeHref('/contacts')} variant="default" size="lg" class="rounded-xl px-8">
			{m.website_partners_alt_cta_apply()}
		</Button>
		<Button
			href={CONTACTS.CEO_TELEGRAM_URL}
			target="_blank"
			rel="noopener noreferrer"
			variant="outline"
			size="lg"
			class="rounded-xl px-8"
		>
			{m.website_partners_alt_cta_dm()}
		</Button>
	</div>
</CtaSection>
