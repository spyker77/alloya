<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { Button, type ButtonVariant } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Dialog } from '$lib/components/ui/dialog';

	/** "Are you sure?" dialog with a description + cancel/confirm footer. */
	interface Props {
		open: boolean;
		title: string;
		/** Optional body paragraph rendered between the title and the footer. */
		description?: string;
		/** Confirm button label. Defaults to `common_confirm`. */
		confirmLabel?: string;
		/** Cancel button label. Defaults to `common_cancel`. */
		cancelLabel?: string;
		/** Confirm button variant. Defaults to `destructive` — the common case. */
		confirmVariant?: ButtonVariant;
		/** When true, disables both buttons and renders a spinner in the confirm. */
		loading?: boolean;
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
		onConfirm
	}: Props = $props();
</script>

<Dialog bind:open {title}>
	{#if description}
		<p class="text-muted-foreground text-sm">{description}</p>
	{/if}
	{#snippet footer()}
		<div class="flex justify-end gap-3">
			<Button variant="outline" onclick={() => (open = false)} disabled={loading}>
				{cancelLabel ?? m.common_cancel()}
			</Button>
			<Button variant={confirmVariant} onclick={onConfirm} disabled={loading}>
				{#if loading}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{confirmLabel ?? m.common_confirm()}
			</Button>
		</div>
	{/snippet}
</Dialog>
