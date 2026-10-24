<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import type { IconComponent } from '#lib/types.js';

	interface Props {
		icon: IconComponent;
		title: string;
		description: string;
		stat?: string;
		statLabel?: string;
		class?: string;
	}

	let { icon: Icon, title, description, stat, statLabel, class: className }: Props = $props();
</script>

<div
	class={cn(
		'surface-frosted border-surface-border shadow-soft card-interactive overflow-hidden rounded-2xl border p-6 sm:p-8',
		className
	)}
>
	<div class="bg-primary/10 mb-4 flex w-fit rounded-xl p-3">
		<Icon class="text-primary h-6 w-6" aria-hidden="true" />
	</div>

	{#if stat}
		<div class="mb-3 flex items-baseline gap-2">
			<span class="text-primary text-2xl font-extrabold tracking-tight sm:text-3xl">
				{stat}
			</span>
			{#if statLabel}
				<span class="text-muted-foreground text-sm font-medium">{statLabel}</span>
			{/if}
		</div>
	{/if}

	<h3 class="text-foreground mb-2 text-lg font-semibold">{title}</h3>
	<p class="text-muted-foreground text-sm leading-relaxed">{description}</p>
</div>
