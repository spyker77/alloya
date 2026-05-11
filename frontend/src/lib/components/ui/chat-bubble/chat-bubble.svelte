<script lang="ts">
	import { cn } from '$lib/utils';

	type MessageRole = 'user' | 'assistant' | 'system' | 'caller' | 'tool_call';

	let {
		content,
		role,
		isFirstInGroup = true,
		isLastInGroup = true,
		timestamp,
		active = false,
		onclick,
		class: className
	}: {
		content: string;
		role: MessageRole;
		isFirstInGroup?: boolean;
		isLastInGroup?: boolean;
		timestamp?: string;
		active?: boolean;
		onclick?: () => void;
		class?: string;
	} = $props();

	// Normalize role: 'caller' maps to 'user', others map to 'assistant'
	const isUser = $derived(role === 'user' || role === 'caller');

	// Compute border radius based on position in group
	const borderRadiusClass = $derived.by(() => {
		if (isFirstInGroup && isLastInGroup) return 'rounded-2xl';
		if (isFirstInGroup) {
			return isUser ? 'rounded-2xl rounded-br-md' : 'rounded-2xl rounded-bl-md';
		}
		if (isLastInGroup) {
			return isUser ? 'rounded-2xl rounded-tr-md' : 'rounded-2xl rounded-tl-md';
		}
		return isUser ? 'rounded-l-2xl rounded-r-md' : 'rounded-l-md rounded-r-2xl';
	});
</script>

<div class={cn('flex', isUser ? 'justify-end' : 'justify-start', className)}>
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<!-- Message bubble -->
	<div
		class={cn(
			'group/msg relative max-w-[75%] px-3.5 py-2 text-sm leading-relaxed transition-shadow duration-200',
			isUser ? 'bg-primary text-primary-foreground' : 'bg-muted text-foreground',
			borderRadiusClass,
			active && 'ring-ring/40 ring-offset-background ring-2 ring-offset-1',
			onclick && 'cursor-pointer'
		)}
		title={timestamp}
		role={onclick ? 'button' : undefined}
		tabindex={onclick ? 0 : undefined}
		{onclick}
		onkeydown={onclick
			? (e) => {
					if (e.key === 'Enter' || e.key === ' ') {
						e.preventDefault();
						onclick?.();
					}
				}
			: undefined}
	>
		{content}
		{#if timestamp}
			<span
				class="glass text-popover-foreground pointer-events-none absolute -top-6 left-1/2 -translate-x-1/2 rounded-sm px-2 py-1 text-xs whitespace-nowrap opacity-0 shadow-md transition-opacity group-hover/msg:opacity-100"
			>
				{timestamp}
			</span>
		{/if}
	</div>
</div>
