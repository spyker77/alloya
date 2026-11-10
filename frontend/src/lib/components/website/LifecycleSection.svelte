<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { UserPlus, AudioLines, Phone } from '@lucide/svelte';
	import Section from './Section.svelte';
	import SectionHeading from './SectionHeading.svelte';
	import ScrollSteps from './ScrollSteps.svelte';

	let { heading }: { heading: string } = $props();

	const steps = [
		{
			icon: UserPlus,
			title: m.website_lifecycle_configure_title,
			description: m.website_lifecycle_configure_description,
			color: 'bg-arc-1'
		},
		{
			icon: AudioLines,
			title: m.website_lifecycle_trial_title,
			description: m.website_lifecycle_trial_description,
			color: 'bg-arc-2'
		},
		{
			icon: Phone,
			title: m.website_lifecycle_deploy_title,
			description: m.website_lifecycle_deploy_description,
			color: 'bg-arc-3'
		}
	];
</script>

<Section>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{heading}{/snippet}
		</SectionHeading>
		<ScrollSteps {steps} layout="three" />
	</div>
</Section>
