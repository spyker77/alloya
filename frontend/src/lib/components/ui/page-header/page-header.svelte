<script lang="ts">
	import * as m from '$lib/i18n/messages-shared';
	import { cn } from '$lib/utils';
	import { Button } from '$lib/components/ui/button';
	import { ChevronLeft } from '@lucide/svelte';
	import type { Snippet } from 'svelte';

	interface Props {
		title: string;
		backHref?: string;
		onBackClick?: (event: MouseEvent) => void;
		description?: string;
		class?: string;
		leading?: Snippet;
		titleContent?: Snippet;
		titleExtra?: Snippet;
		descriptionExtra?: Snippet;
		actions?: Snippet;
	}

	let {
		title,
		backHref,
		onBackClick,
		description,
		class: className,
		leading,
		titleContent,
		titleExtra,
		descriptionExtra,
		actions
	}: Props = $props();
</script>

<div class={cn('mb-8 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between', className)}>
	<div class="flex items-center gap-4">
		{#if backHref}
			<Button variant="ghost" size="icon" href={backHref} onclick={onBackClick} aria-label={m.common_goback()}>
				<ChevronLeft class="h-5 w-5" />
			</Button>
		{/if}
		{#if leading}
			{@render leading()}
		{/if}
		<div>
			<div class="flex items-center gap-3">
				<h1 class="text-3xl font-bold tracking-tight text-balance" aria-label={titleContent ? title : undefined}>
					{#if titleContent}
						<span aria-hidden="true">{@render titleContent()}</span>
					{:else}
						{title}
					{/if}
				</h1>
				{#if titleExtra}
					{@render titleExtra()}
				{/if}
			</div>
			{#if descriptionExtra}
				{@render descriptionExtra()}
			{:else if description}
				<p class="text-muted-foreground text-pretty">{description}</p>
			{/if}
		</div>
	</div>
	{#if actions}
		<div class={cn('flex flex-wrap items-center gap-2', backHref && 'pl-14 sm:pl-0')}>
			{@render actions()}
		</div>
	{/if}
</div>
