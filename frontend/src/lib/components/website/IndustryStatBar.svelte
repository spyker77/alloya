<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { cn } from '$lib/utils';
	import type { SourceLink } from '$lib/data/industry-verticals';

	interface StatItem {
		value: string;
		label: string;
	}

	interface Props {
		stats: StatItem[];
		/** @deprecated Use sourceLinks instead. Plain-text fallback. */
		source?: string;
		/** Verifiable source links that open in new tabs. */
		sourceLinks?: SourceLink[];
		class?: string;
	}

	let { stats, source, sourceLinks, class: className }: Props = $props();
</script>

<div class={cn('w-full', className)}>
	<div class="glass-subtle rounded-2xl p-6 sm:p-8">
		<div class="grid grid-cols-1 gap-6 sm:grid-cols-3 sm:gap-8">
			{#each stats as stat, i (i)}
				<div class="text-center">
					<div class="text-primary text-3xl font-extrabold tracking-tight sm:text-4xl">
						{stat.value}
					</div>
					<p class="text-muted-foreground mt-1.5 text-sm leading-snug">{stat.label}</p>
				</div>
			{/each}
		</div>
		{#if sourceLinks && sourceLinks.length > 0}
			<p class="text-muted-foreground/60 mt-6 text-center text-xs">
				{m.website_verticals_sources_label()}
				{#each sourceLinks as link, i (link.url)}
					<a
						href={link.url}
						target="_blank"
						rel="noopener noreferrer"
						class="hover:text-muted-foreground underline decoration-dotted underline-offset-2 transition-colors"
					>
						{link.name}
					</a>{#if i < sourceLinks.length - 1},&nbsp;{/if}
				{/each}
			</p>
		{:else if source}
			<p class="text-muted-foreground/60 mt-6 text-center text-xs">{source}</p>
		{/if}
	</div>
</div>
