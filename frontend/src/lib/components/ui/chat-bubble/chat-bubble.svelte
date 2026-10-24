<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { Equalizer } from '#lib/components/ui/equalizer/index.js';
	import { Tooltip } from '#lib/components/ui/tooltip/index.js';
	import * as m from '#lib/i18n/messages-shared.js';

	type MessageRole = 'user' | 'assistant' | 'system' | 'caller' | 'tool_call' | 'operator';

	let {
		content,
		interrupted = false,
		role,
		isFirstInGroup = true,
		isLastInGroup = true,
		timestamp,
		active = false,
		onclick,
		class: className
	}: {
		content: string;
		interrupted?: boolean;
		role: MessageRole;
		isFirstInGroup?: boolean;
		isLastInGroup?: boolean;
		timestamp?: string;
		active?: boolean;
		onclick?: () => void;
		class?: string;
	} = $props();

	const isUser = $derived(role === 'user' || role === 'caller');
	const isOperator = $derived(role === 'operator');
	let timestampOpen = $state(false);

	const hasTail = $derived(isLastInGroup);

	const borderRadiusClass = $derived.by(() => {
		const tailCorner = isUser ? 'rounded-br-none' : 'rounded-bl-none';
		if (isFirstInGroup && isLastInGroup) return `rounded-2xl ${tailCorner}`;
		if (isFirstInGroup) {
			return isUser ? 'rounded-2xl rounded-br-md' : 'rounded-2xl rounded-bl-md';
		}
		if (isLastInGroup) {
			return isUser ? `rounded-2xl rounded-tr-md ${tailCorner}` : `rounded-2xl rounded-tl-md ${tailCorner}`;
		}
		return isUser ? 'rounded-l-2xl rounded-r-md' : 'rounded-l-md rounded-r-2xl';
	});

	const tailClass = $derived.by(() => {
		if (!hasTail) return '';
		const shared = "after:absolute after:bottom-0 after:h-2 after:w-2 after:bg-inherit after:content-['']";
		return isUser
			? `${shared} after:-right-2 after:[mask-image:radial-gradient(circle_at_100%_0,transparent_8px,#000_8px)]`
			: `${shared} after:-left-2 after:[mask-image:radial-gradient(circle_at_0_0,transparent_8px,#000_8px)]`;
	});
</script>

<div class={cn('flex', isUser ? 'justify-end pr-2' : 'justify-start pl-2', className)}>
	<Tooltip
		content={timestamp ?? ''}
		bind:open={timestampOpen}
		disableCloseOnTriggerClick={!!timestamp}
		ignoreNonKeyboardFocus
	>
		{#snippet trigger({ props })}
			<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
			<div
				{...props}
				data-active-message={active || undefined}
				class={cn(
					'group/msg duration-fast relative max-w-[75%] px-3.5 py-2 text-sm leading-relaxed wrap-anywhere transition-transform',
					isUser
						? 'bg-primary text-primary-foreground'
						: isOperator
							? 'bg-accent text-accent-foreground ring-border/60 ring-1'
							: 'bg-muted text-foreground',
					borderRadiusClass,
					tailClass,
					active && ['scale-[1.03]', isUser ? 'origin-bottom-right' : 'origin-bottom-left'],
					(onclick || timestamp) &&
						'focus-visible:ring-ring focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11',
					onclick && 'cursor-pointer'
				)}
				role={onclick ? 'button' : undefined}
				tabindex={onclick || timestamp ? 0 : undefined}
				onclick={(event) => {
					timestampOpen = !!timestamp && 'pointerType' in event && event.pointerType === 'touch' && !timestampOpen;
					onclick?.();
				}}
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
				{#if interrupted}
					<span class={cn('text-muted-foreground block text-xs', content && 'mt-1')}>{m.chatbubble_interrupted()}</span>
				{:else if !content}
					<span class="inline-flex" role="status" aria-label={m.chatbubble_speaking()}><Equalizer /></span>
				{/if}
				{#if active}
					<Equalizer class={cn('absolute top-1/2 -translate-y-1/2', isUser ? '-left-6' : '-right-6')} />
				{/if}
			</div>
		{/snippet}
	</Tooltip>
</div>
