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
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
	import PlatformFeature from '$lib/components/website/PlatformFeature.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
</script>

<PageMeta title={m.website_platform_meta_title()} description={m.website_platform_meta_description()} />

<PageHero title={m.website_platform_hero_title()} subtitle={m.website_platform_hero_subtitle()} />

<!-- ═══════════════════════════════════════════════════════════════════════════
     FEATURES — Alternating layout
     ═══════════════════════════════════════════════════════════════════════════ -->
<section class="py-20 sm:py-28 lg:py-32">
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
</section>

<!-- ═══════════════════════════════════════════════════════════════════════════
     BOTTOM CTA
     ═══════════════════════════════════════════════════════════════════════════ -->
<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	primaryHref={localizeHref('/pricing')}
/>
