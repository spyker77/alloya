<script lang="ts">
	import { Check, Copy } from '@lucide/svelte';
	import { Button, type ButtonSize, type ButtonVariant } from '#lib/components/ui/button/index.js';
	import * as m from '#lib/i18n/messages-shared.js';
	import { createCopyFeedback } from '#lib/utils/copy-feedback.svelte.js';

	interface Props {
		text: string;
		showLabel?: boolean;
		label?: string;
		copiedLabel?: string;
		title?: string;
		variant?: ButtonVariant;
		size?: ButtonSize;
		class?: string;
	}

	let {
		text,
		showLabel = false,
		label,
		copiedLabel,
		title,
		variant = 'outline',
		size = 'sm',
		class: className = ''
	}: Props = $props();

	const feedback = createCopyFeedback();
	const copied = $derived(feedback.isCopied(text));
	const idleLabel = $derived(label ?? (showLabel ? m.common_copy() : null));
	const doneLabel = $derived(copiedLabel ?? (idleLabel ? m.common_copied() : null));
</script>

<Button
	{variant}
	{size}
	type="button"
	data-copied={copied}
	class={className}
	onclick={() => feedback.copy(text)}
	title={title ?? idleLabel ?? m.common_copy()}
	aria-label={copied ? (copiedLabel ?? m.common_copied()) : (title ?? idleLabel ?? m.common_copy())}
>
	{#if copied}
		<Check strokeWidth={2} aria-hidden="true" />
	{:else}
		<Copy strokeWidth={2} aria-hidden="true" />
	{/if}
	{#if idleLabel || doneLabel}
		<span class="grid" aria-hidden="true">
			<span class="col-start-1 row-start-1" class:invisible={copied}>{idleLabel ?? ''}</span>
			<span class="col-start-1 row-start-1" class:invisible={!copied}>{doneLabel ?? ''}</span>
		</span>
	{/if}
</Button>
