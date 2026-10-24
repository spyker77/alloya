<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import {
		AudioLines,
		BookOpen,
		ChartColumn,
		Hash,
		LayoutDashboard,
		Phone,
		Radio,
		Megaphone,
		ShieldCheck,
		Users
	} from '@lucide/svelte';

	import { PLATFORM_FAQ_KEYS, faqItems, faqEntryMessages } from '#lib/i18n/lookups-website.js';
	import { buildFaqJsonLd } from '#lib/seo.js';
	import PageMeta from '#lib/components/website/PageMeta.svelte';
	import PageHero from '#lib/components/website/PageHero.svelte';
	import Section from '#lib/components/website/Section.svelte';
	import PlatformFeature from '#lib/components/website/PlatformFeature.svelte';
	import FaqSection from '#lib/components/website/FaqSection.svelte';
	import CtaSection from '#lib/components/website/CtaSection.svelte';
	import JsonLd from '#lib/components/website/JsonLd.svelte';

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

<Section>
	<div class="website-container space-y-24 sm:space-y-36 lg:space-y-48">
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

		<PlatformFeature
			icon={Hash}
			label={m.website_platform_numbers_label()}
			title={m.website_platform_numbers_title()}
			description={m.website_platform_numbers_description()}
			features={[
				m.website_platform_numbers_feature1(),
				m.website_platform_numbers_feature2(),
				m.website_platform_numbers_feature3()
			]}
			image="/images/platform/numbers"
			imageAlt={m.website_platform_numbers_imagealt()}
		/>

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
			reverse
		/>

		<PlatformFeature
			icon={Phone}
			label={m.website_platform_calls_label()}
			title={m.website_platform_calls_title()}
			description={m.website_platform_calls_description()}
			features={[
				m.website_platform_calls_feature1(),
				m.website_platform_calls_feature2(),
				m.website_platform_calls_feature3()
			]}
			image="/images/platform/calls"
			imageAlt={m.website_platform_calls_imagealt()}
		/>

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
			image="/images/platform/call-detail"
			imageAlt={m.website_platform_analytics_imagealt()}
			reverse
		/>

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
			image="/images/platform/campaigns"
			imageAlt={m.website_platform_campaigns_imagealt()}
			reverse
		/>

		<PlatformFeature
			icon={Users}
			label={m.website_platform_teams_label()}
			title={m.website_platform_teams_title()}
			description={m.website_platform_teams_description()}
			features={[
				m.website_platform_teams_feature1(),
				m.website_platform_teams_feature2(),
				m.website_platform_teams_feature3()
			]}
			image="/images/platform/teams"
			imageAlt={m.website_platform_teams_imagealt()}
		/>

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
			reverse
		/>
	</div>
</Section>

<FaqSection
	heading={m.website_platform_faq_title()}
	subheading={m.website_platform_faq_subtitle()}
	items={platformFaqItems}
	idPrefix="platform-faq"
/>

<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	primaryHref="/register"
	primaryLabel={m.website_pricing_alt_cta_register()}
	secondaryHref="/pricing"
	secondaryLabel={m.website_cta_primary()}
/>
