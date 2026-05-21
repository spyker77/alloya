<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import {
		AudioLines,
		BookOpen,
		ChartColumn,
		LayoutDashboard,
		Radio,
		Megaphone,
		Plug,
		ShieldCheck
	} from 'lucide-svelte';
	import { localizeHref } from '$lib/i18n/runtime';
	import { PLATFORM_FAQ_KEYS, faqItems, faqEntryMessages } from '$lib/i18n/lookups-website';
	import { buildFaqJsonLd } from '$lib/seo';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import PlatformFeature from '$lib/components/website/PlatformFeature.svelte';
	import FaqSection from '$lib/components/website/FaqSection.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';

	const platformFaqItems = faqItems(PLATFORM_FAQ_KEYS);
	const platformFaqJsonLd = $derived(
		buildFaqJsonLd(
			PLATFORM_FAQ_KEYS.map((key) => {
				const e = faqEntryMessages(key);
				return { question: e?.q() ?? '', answer: e?.a() ?? '' };
			})
		)
	);
</script>

<PageMeta title={m.website_platform_meta_title()} description={m.website_platform_meta_description()} />

<JsonLd value={platformFaqJsonLd} />

<PageHero title={m.website_platform_hero_title()} subtitle={m.website_platform_hero_subtitle()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     FEATURES — Alternating layout
     ═══════════════════════════════════════════════════════════════════════════ -->
<Section>
	<div class="website-container space-y-20 sm:space-y-28 lg:space-y-32">
		<!-- Voice Agents -->
		<PlatformFeature
			icon={AudioLines}
			label={m.website_platform_voiceagents_label()}
			title={m.website_platform_voiceagents_title()}
			description={m.website_platform_voiceagents_description()}
			features={[
				m.website_platform_voiceagents_feature1(),
				m.website_platform_voiceagents_feature2(),
				m.website_platform_voiceagents_feature3()
			]}
			image="/images/platform/assistants"
			imageAlt={m.website_platform_voiceagents_imagealt()}
		/>

		<!-- Knowledge Base -->
		<PlatformFeature
			icon={BookOpen}
			label={m.website_platform_knowledge_label()}
			title={m.website_platform_knowledge_title()}
			description={m.website_platform_knowledge_description()}
			features={[
				m.website_platform_knowledge_feature1(),
				m.website_platform_knowledge_feature2(),
				m.website_platform_knowledge_feature3()
			]}
			reverse
			image="/images/platform/knowledge"
			imageAlt={m.website_platform_knowledge_imagealt()}
		/>

		<!-- Dashboard Overview -->
		<PlatformFeature
			icon={LayoutDashboard}
			label={m.website_platform_dashboard_label()}
			title={m.website_platform_dashboard_title()}
			description={m.website_platform_dashboard_description()}
			features={[
				m.website_platform_dashboard_feature1(),
				m.website_platform_dashboard_feature2(),
				m.website_platform_dashboard_feature3()
			]}
			image="/images/platform/analytics"
			imageAlt={m.website_platform_dashboard_imagealt()}
		/>

		<!-- Analytics — Call Detail -->
		<PlatformFeature
			icon={ChartColumn}
			label={m.website_platform_analytics_label()}
			title={m.website_platform_analytics_title()}
			description={m.website_platform_analytics_description()}
			features={[
				m.website_platform_analytics_feature1(),
				m.website_platform_analytics_feature2(),
				m.website_platform_analytics_feature3()
			]}
			reverse
			image="/images/platform/call-detail"
			imageAlt={m.website_platform_analytics_imagealt()}
		/>

		<!-- Live Monitoring -->
		<PlatformFeature
			icon={Radio}
			label={m.website_platform_monitoring_label()}
			title={m.website_platform_monitoring_title()}
			description={m.website_platform_monitoring_description()}
			features={[
				m.website_platform_monitoring_feature1(),
				m.website_platform_monitoring_feature2(),
				m.website_platform_monitoring_feature3()
			]}
			image="/images/platform/live-monitoring"
			imageAlt={m.website_platform_monitoring_imagealt()}
		/>

		<!-- Campaigns -->
		<PlatformFeature
			icon={Megaphone}
			label={m.website_platform_campaigns_label()}
			title={m.website_platform_campaigns_title()}
			description={m.website_platform_campaigns_description()}
			features={[
				m.website_platform_campaigns_feature1(),
				m.website_platform_campaigns_feature2(),
				m.website_platform_campaigns_feature3()
			]}
			reverse
			image="/images/platform/campaigns"
			imageAlt={m.website_platform_campaigns_imagealt()}
		/>

		<!-- Security -->
		<PlatformFeature
			icon={ShieldCheck}
			label={m.website_platform_security_label()}
			title={m.website_platform_security_title()}
			description={m.website_platform_security_description()}
			features={[
				m.website_platform_security_feature1(),
				m.website_platform_security_feature2(),
				m.website_platform_security_feature3()
			]}
			image="/images/platform/security"
			imageAlt={m.website_platform_security_imagealt()}
		/>

		<!-- Integrations (last — light-themed Swagger UI screenshot) -->
		<PlatformFeature
			icon={Plug}
			label={m.website_platform_integrations_label()}
			title={m.website_platform_integrations_title()}
			description={m.website_platform_integrations_description()}
			features={[
				m.website_platform_integrations_feature1(),
				m.website_platform_integrations_feature2(),
				m.website_platform_integrations_feature3()
			]}
			reverse
			image="/images/platform/integrations"
			imageAlt={m.website_platform_integrations_imagealt()}
		/>
	</div>
</Section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     FAQ — product capabilities + legal/compliance
     ═══════════════════════════════════════════════════════════════════════════ -->
<FaqSection
	heading={m.website_platform_faq_title()}
	subheading={m.website_platform_faq_subtitle()}
	items={platformFaqItems}
	idPrefix="platform-faq"
/>

<!-- ═══════════════════════════════════════════════════════════════════════════
     BOTTOM CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	primaryHref={localizeHref('/pricing')}
/>
