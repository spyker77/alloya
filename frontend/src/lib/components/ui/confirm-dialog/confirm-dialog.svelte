<script lang="ts">
	import type { Snippet } from 'svelte';
	import * as m from '#lib/i18n/messages-shared.js';
	import { Button, type ButtonVariant } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';

	interface Props {
		open: boolean;
		title: string;
		description?: string;
		confirmLabel?: string;
		cancelLabel?: string;
		confirmVariant?: ButtonVariant;
		loading?: boolean;
		confirmDisabled?: boolean;
		children?: Snippet;
		onConfirm: () => void;
	}

	let {
		open = $bindable(false),
		title,
		description,
		confirmLabel,
		cancelLabel,
		confirmVariant = 'destructive',
		loading = false,
		confirmDisabled = false,
		children,
		onConfirm
	}: Props = $props();
</script>

<Dialog bind:open {title}>
	{#if description}
		<p class="text-muted-foreground text-sm">{description}</p>
	{/if}
	{#if children}
		<div class="mt-4">{@render children()}</div>
	{/if}
	{#snippet footer()}
		<Button variant={confirmVariant} onclick={onConfirm} disabled={loading || confirmDisabled}>
			{#if loading}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{confirmLabel ?? m.common_confirm()}
		</Button>
		<Button variant="outline" onclick={() => (open = false)} disabled={loading}>
			{cancelLabel ?? m.common_cancel()}
		</Button>
	{/snippet}
</Dialog>
