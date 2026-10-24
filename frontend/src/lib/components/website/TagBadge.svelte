<script lang="ts">
	import type { IconComponent } from '#lib/types.js';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		icon?: IconComponent;
		label: string;
		/** `md` = hero eyebrow (~text-sm), `sm` = section label (~text-xs) */
		size?: 'md' | 'sm';
		class?: string;
	}

	let { icon: Icon, label, size = 'md', class: className }: Props = $props();
</script>

<span
	class={cn(
		'text-primary border-primary/20 bg-primary/5 inline-flex items-center gap-2 rounded-full border font-medium',
		size === 'md' ? 'px-4 py-1.5 text-sm' : 'px-3 py-1 text-xs',
		className
	)}
>
	{#if Icon}
		<Icon class={size === 'md' ? 'h-4 w-4' : 'h-3.5 w-3.5'} aria-hidden="true" />
	{/if}
	{label}
</span>
