<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import type { Snippet } from 'svelte';

	type ControlProps = {
		id: string;
		'aria-describedby': string | undefined;
		invalid: boolean;
		required: boolean;
	};

	interface Props {
		label?: string;
		required?: boolean;
		error?: string;
		hint?: string;
		class?: string;
		control: Snippet<[ControlProps]>;
	}

	let { label, required = false, error, hint, class: className, control }: Props = $props();

	const uid = $props.id();
	const errorId = `${uid}-error`;
	const hintId = `${uid}-hint`;
	const describedBy = $derived(
		[error ? errorId : null, hint && !error ? hintId : null].filter(Boolean).join(' ') || undefined
	);
	const controlProps: ControlProps = $derived({
		id: uid,
		'aria-describedby': describedBy,
		invalid: !!error,
		required
	});
</script>

<div class={cn('space-y-2', className)}>
	{#if label}
		<Label for={uid}>
			{label}{#if required}<span class="text-error-700" aria-hidden="true"> *</span>{/if}
		</Label>
	{/if}
	{@render control(controlProps)}
	{#if error}
		<p id={errorId} role="alert" class="text-error-700 text-xs">{error}</p>
	{:else if hint}
		<p id={hintId} class="text-muted-foreground text-xs">{hint}</p>
	{/if}
</div>
