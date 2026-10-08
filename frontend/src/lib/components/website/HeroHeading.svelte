<script lang="ts">
	interface Props {
		title: string;
		subtitle?: string;
		subtitleVariant?: 'description' | 'aside';
	}

	let { title, subtitle, subtitleVariant = 'description' }: Props = $props();
</script>

<h1 class="text-foreground text-3xl font-extrabold tracking-tight text-balance sm:text-4xl lg:text-5xl">
	{title}
</h1>
{#if subtitle}
	<p
		class={subtitleVariant === 'aside'
			? 'text-foreground mx-auto mt-6 max-w-2xl font-serif text-base text-pretty italic sm:text-lg'
			: 'text-muted-foreground mx-auto mt-6 max-w-2xl text-lg text-pretty sm:text-xl'}
	>
		{subtitle}
	</p>
{/if}
