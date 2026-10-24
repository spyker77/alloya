<script lang="ts">
	import * as m from '#lib/i18n/messages-shared.js';
	import { cn } from '#lib/utils/index.js';

	interface Props {
		size?: 'sm' | 'md' | 'lg';
		class?: string;
	}

	let { size = 'sm', class: className }: Props = $props();

	const sizeClasses = {
		sm: 'h-4 w-4 border-2',
		md: 'h-6 w-6 border-2',
		lg: 'h-8 w-8 border-4'
	};
</script>

<div
	class={cn('animate-spin rounded-full border-current border-t-transparent', sizeClasses[size], className)}
	role="status"
	aria-label={m.aria_loading()}
></div>
