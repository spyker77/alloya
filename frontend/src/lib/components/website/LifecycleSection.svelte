<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { UserPlus, Rocket, Activity, TrendingUp } from '@lucide/svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import ScrollSteps from './ScrollSteps.svelte';

	const steps = [
		{
			icon: UserPlus,
			title: m.website_lifecycle_configure_title,
			description: m.website_lifecycle_configure_description,
			color: 'bg-arc-1'
		},
		{
			icon: Rocket,
			title: m.website_lifecycle_deploy_title,
			description: m.website_lifecycle_deploy_description,
			color: 'bg-arc-2'
		},
		{
			icon: Activity,
			title: m.website_lifecycle_monitor_title,
			description: m.website_lifecycle_monitor_description,
			color: 'bg-arc-3'
		},
		{
			icon: TrendingUp,
			title: m.website_lifecycle_optimize_title,
			description: m.website_lifecycle_optimize_description,
			color: 'bg-arc-4'
		}
	];
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_lifecycle_title()}{/snippet}
			{#snippet subtitle()}{m.website_lifecycle_subtitle()}{/snippet}
		</SectionHeading>
		<ScrollSteps {steps} layout="four" />
	</div>
</Section>
