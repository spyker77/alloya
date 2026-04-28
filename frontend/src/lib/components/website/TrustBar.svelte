<script lang="ts">
	import type { IconComponent } from '$lib/types';

	interface TrustItem {
		icon: IconComponent;
		label: string;
		iconClass?: string;
		delay?: string;
	}

	interface Props {
		items: TrustItem[];
		label?: string;
	}

	let { items, label }: Props = $props();
</script>

<section aria-label={label} class="border-border/50 border-y py-6">
	<div class="website-container grid grid-cols-1 gap-y-2 sm:grid-cols-2 sm:gap-y-3 lg:grid-cols-4">
		{#each items as item, i (i)}
			<div class="text-muted-foreground flex items-center justify-center gap-2 text-sm">
				<item.icon
					class="{item.iconClass ??
						'text-primary/70'} h-4 w-4 shrink-0 drop-shadow-[0_0_6px_currentColor] motion-safe:animate-[trust-glow_2s_ease-in-out_{item.delay ??
						'0s'}_infinite]"
					aria-hidden="true"
				/>
				{item.label}
			</div>
		{/each}
	</div>
</section>
