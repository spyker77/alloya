<script lang="ts">
	import { Card } from '$lib/components/ui/card';
	import HeroAmbience from '$lib/components/website/HeroAmbience.svelte';

	let { children } = $props();
</script>

<div class="bg-background relative flex min-h-dvh flex-col items-center justify-center overflow-hidden p-4">
	<!-- Cursor-reactive mesh + cool-blue/warm-amber edge glows -->
	<HeroAmbience />

	<!-- Noise texture overlay -->
	<div
		class="pointer-events-none absolute inset-0 opacity-[0.02] dark:opacity-[0.015]"
		style="background-image: url('data:image/svg+xml,%3Csvg viewBox=%220 0 256 256%22 xmlns=%22http://www.w3.org/2000/svg%22%3E%3Cfilter id=%22noise%22%3E%3CfeTurbulence type=%22fractalNoise%22 baseFrequency=%220.9%22 numOctaves=%224%22 stitchTiles=%22stitch%22/%3E%3C/filter%3E%3Crect width=%22100%25%22 height=%22100%25%22 filter=%22url(%23noise)%22/%3E%3C/svg%3E');"
	></div>

	<Card
		class="glass shadow-soft-lg border-border/50 relative w-full max-w-md dark:border-white/10 dark:bg-white/[0.03]"
	>
		<!-- Subtle gradient border effect -->
		<div class="bg-primary/20 absolute -inset-[1px] -z-10 rounded-xl"></div>

		{@render children()}
	</Card>
</div>
