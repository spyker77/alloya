<script lang="ts">
	import * as m from '#lib/i18n/messages-website.js';
	import { cn } from '#lib/utils/index.js';
	import type { SourceLink } from '#lib/data/industry-verticals.js';

	interface StatItem {
		value: string;
		label: string;
	}

	interface Props {
		stats: StatItem[];
		source?: string;
		sourceLinks?: SourceLink[];
		class?: string;
	}

	let { stats, source, sourceLinks, class: className }: Props = $props();

	const WIDE_VALUE_CHARS = 10;
</script>

<div class={cn('w-full', className)}>
	<div class="surface-frosted border-surface-border shadow-soft rounded-2xl border p-6 sm:p-8">
		<div class="grid grid-cols-1 gap-6 md:grid-cols-3 md:gap-8">
			{#each stats as stat, i (i)}
				<div class="text-center">
					<div
						class={cn(
							'text-primary font-extrabold tracking-tight whitespace-nowrap',
							stat.value.length >= WIDE_VALUE_CHARS ? 'text-2xl sm:text-3xl' : 'text-3xl sm:text-4xl'
						)}
					>
						{stat.value}
					</div>
					<p class="text-muted-foreground mt-1.5 text-sm leading-snug text-balance">{stat.label}</p>
				</div>
			{/each}
		</div>
		{#if (sourceLinks && sourceLinks.length > 0) || source}
			<div class="text-muted-foreground mt-6 space-y-1 text-center text-xs">
				{#if sourceLinks && sourceLinks.length > 0}
					<p>
						{m.website_verticals_sources_label()}
						{#each sourceLinks as link, i (link.url)}
							<a
								href={link.url}
								target="_blank"
								rel="noopener noreferrer"
								class="focus-visible:ring-ring inline-flex items-center rounded-sm underline decoration-dotted underline-offset-2 focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
							>
								{link.name}
							</a>{#if i < sourceLinks.length - 1},&nbsp;{/if}
						{/each}
					</p>
				{/if}
				{#if source}
					<p>{source}</p>
				{/if}
			</div>
		{/if}
	</div>
</div>
