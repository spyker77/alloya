<script lang="ts">
	import HeroSection from './HeroSection.svelte';

	interface Props {
		title: string;
		subtitle: string;
	}

	let { title, subtitle }: Props = $props();
</script>

<HeroSection ariaLabel={title}>
	<h1 class="text-foreground text-3xl font-extrabold tracking-tight sm:text-4xl lg:text-5xl">
		{title}
	</h1>
	<p class="text-muted-foreground mx-auto mt-6 max-w-2xl text-lg sm:text-xl">
		{subtitle}
	</p>
</HeroSection>
