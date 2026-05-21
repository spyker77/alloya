<script lang="ts">
	import HeroSection from './HeroSection.svelte';
	import HeroHeading from './HeroHeading.svelte';

	interface Props {
		title: string;
		subtitle: string;
	}

	let { title, subtitle }: Props = $props();
</script>

<HeroSection ariaLabel={title}>
	<HeroHeading {title} {subtitle} />
</HeroSection>
