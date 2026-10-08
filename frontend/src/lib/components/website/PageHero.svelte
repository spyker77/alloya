<script lang="ts">
	import HeroSection from './HeroSection.svelte';
	import HeroHeading from './HeroHeading.svelte';

	interface Props {
		title: string;
		subtitle: string;
		subtitleVariant?: 'description' | 'aside';
	}

	let { title, subtitle, subtitleVariant = 'description' }: Props = $props();
</script>

<HeroSection ariaLabel={title}>
	<HeroHeading {title} {subtitle} {subtitleVariant} />
</HeroSection>
