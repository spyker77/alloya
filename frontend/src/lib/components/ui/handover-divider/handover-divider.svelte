<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import type { HandoverVariant } from '$lib/utils/conversation';
	import { PhoneForwarded, PhoneMissed, Users } from '@lucide/svelte';

	let {
		variant,
		target,
		note,
		onseek
	}: {
		variant: HandoverVariant;
		target: string;
		note?: string;
		onseek?: () => void;
	} = $props();

	const Icon = $derived(variant === 'failed' ? PhoneMissed : variant === 'teammate' ? Users : PhoneForwarded);
	const label = $derived(
		variant === 'failed'
			? m.calls_handover_failed_label()
			: variant === 'teammate'
				? m.calls_handover_teammate_label()
				: m.calls_handover_label()
	);
	const caption = $derived(variant === 'failed' ? m.calls_handover_failed_reason() : target);
	const tone = $derived(
		variant === 'failed'
			? 'border-warning/40 bg-warning-muted text-warning-700'
			: 'border-primary/30 bg-primary-50 text-primary-700'
	);
</script>

<div class="flex flex-col items-center gap-1 py-3">
	<div class="flex w-full items-center gap-3">
		<span class="bg-border h-px flex-1"></span>
		{#if onseek}
			<button
				type="button"
				class="focus-visible:ring-ring flex max-w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors hover:brightness-95 focus-visible:ring-2 focus-visible:outline-none {tone}"
				aria-label={m.calls_handover_seek()}
				title={caption}
				onclick={onseek}
			>
				<Icon class="size-3.5 shrink-0" aria-hidden="true" />
				<span class="tracking-wide uppercase">{label}</span>
				<span aria-hidden="true">·</span>
				<span class="truncate tabular-nums">{caption}</span>
			</button>
		{:else}
			<span
				class="flex max-w-full min-w-0 items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium {tone}"
				title={caption}
			>
				<Icon class="size-3.5 shrink-0" aria-hidden="true" />
				<span class="tracking-wide uppercase">{label}</span>
				<span aria-hidden="true">·</span>
				<span class="truncate tabular-nums">{caption}</span>
			</span>
		{/if}
		<span class="bg-border h-px flex-1"></span>
	</div>
	{#if note}
		<span class="text-muted-foreground text-center text-xs">{note}</span>
	{/if}
</div>
