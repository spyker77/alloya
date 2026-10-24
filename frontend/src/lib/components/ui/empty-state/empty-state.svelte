<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Card, CardContent } from '#lib/components/ui/card/index.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import type { Snippet } from 'svelte';
	import type { IconComponent } from '#lib/types.js';

	interface Props {
		icon: IconComponent;
		title: string;
		description: string;
		class?: string;
		actions?: Snippet;
		children?: Snippet;
	}

	let { icon: Icon, title, description, class: className, actions, children }: Props = $props();
</script>

<Card class={cn('border-dashed', className)}>
	<CardContent class="p-8">
		<div class="mx-auto max-w-lg py-8 text-center">
			<div class="bg-primary/15 mx-auto mb-6 flex h-20 w-20 items-center justify-center rounded-2xl">
				<Icon class="text-primary h-10 w-10" strokeWidth={1.5} />
			</div>
			<h3 class="text-foreground text-xl font-semibold">{title}</h3>
			<p class="text-muted-foreground mt-2">{description}</p>

			{#if children}
				{@render children()}
			{/if}

			{#if actions}
				<ActionGroup layout="stack" class="mt-6 empty:mt-0 sm:justify-center">
					{@render actions()}
				</ActionGroup>
			{/if}
		</div>
	</CardContent>
</Card>
