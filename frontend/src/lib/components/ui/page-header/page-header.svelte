<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ActionGroup, type ActionLayout } from '#lib/components/ui/action-group/index.js';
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
		actionLayout?: ActionLayout;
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
		actions,
		actionLayout = 'adaptive'
	}: Props = $props();
</script>

<div data-page-header class={cn('mb-8 flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between', className)}>
	<div class="flex min-h-11 min-w-0 items-center gap-4">
		{#if backHref}
			<Button
				variant="ghost"
				size="icon"
				class="shrink-0"
				href={backHref}
				onclick={onBackClick}
				aria-label={m.common_goback()}
			>
				<ChevronLeft class="h-5 w-5" />
			</Button>
		{/if}
		{#if leading}
			{@render leading()}
		{/if}
		<div class="min-w-0">
			<div class="flex items-center gap-3">
				<h1
					class="text-3xl font-bold tracking-tight text-balance wrap-anywhere"
					aria-label={titleContent ? title : undefined}
				>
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
		<ActionGroup layout={actionLayout} class="sm:shrink-0">
			{@render actions()}
		</ActionGroup>
	{/if}
</div>
