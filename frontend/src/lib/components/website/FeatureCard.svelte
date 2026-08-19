<script lang="ts">
	import { cn } from '$lib/utils';
	import type { IconComponent } from '$lib/types';

	interface Props {
		icon: IconComponent;
		title: string;
		description: string;
		step?: string;
		stat?: string;
		statLabel?: string;
		class?: string;
	}

	let { icon: Icon, title, description, step, stat, statLabel, class: className }: Props = $props();
</script>

<div class={cn('glass-frosted shadow-soft card-interactive overflow-hidden rounded-2xl p-6 sm:p-8', className)}>
	<div>
		<!-- Icon -->
		<div class="mb-4 flex items-center gap-3">
			<div class="bg-primary/10 inline-flex rounded-xl p-3">
				<Icon class="text-primary h-6 w-6" aria-hidden="true" />
			</div>
			{#if step}
				<span class="text-muted-foreground text-sm font-semibold tracking-wide">{step}</span>
			{/if}
		</div>

		<!-- Stat highlight (optional) -->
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

		<!-- Content -->
		<h3 class="text-foreground mb-2 text-lg font-semibold">{title}</h3>
		<p class="text-muted-foreground text-sm leading-relaxed">{description}</p>
	</div>
</div>
