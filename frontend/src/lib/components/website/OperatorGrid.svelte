<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { Ellipsis } from 'lucide-svelte';
	import TileCard from './TileCard.svelte';
	import type { ForwardingOperator } from '$lib/data/forwarding-operators';

	interface Props {
		operators: ForwardingOperator[];
		showFallback?: boolean;
	}

	let { operators, showFallback = false }: Props = $props();
</script>

<div class="mx-auto grid max-w-4xl grid-cols-2 gap-6 sm:grid-cols-3">
	{#each operators as operator (operator.slug)}
		<TileCard href={localizeHref(`/solutions/call-forwarding/${operator.slug}`)} label={operator.name}>
			{#snippet tile()}
				<img
					src="/images/operators/{operator.slug}.webp"
					alt=""
					loading="lazy"
					width="48"
					height="48"
					class="ring-border/60 shadow-soft h-12 w-12 shrink-0 rounded-xl object-contain ring-1"
				/>
			{/snippet}
		</TileCard>
	{/each}

	{#if showFallback}
		<TileCard href={localizeHref('/solutions/call-forwarding#codes')} label={m.website_forwarding_ops_any()}>
			{#snippet tile()}
				<div class="bg-muted flex h-12 w-12 items-center justify-center rounded-xl">
					<Ellipsis class="text-muted-foreground h-6 w-6" aria-hidden="true" />
				</div>
			{/snippet}
		</TileCard>
	{/if}
</div>
