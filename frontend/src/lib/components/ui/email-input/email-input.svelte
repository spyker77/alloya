<script lang="ts">
	import { Input } from '#lib/components/ui/input/index.js';
	import type { FocusEventHandler, HTMLInputAttributes } from 'svelte/elements';

	type Props = Omit<
		HTMLInputAttributes,
		'value' | 'type' | 'inputmode' | 'autocapitalize' | 'autocorrect' | 'spellcheck'
	> & {
		class?: string;
		value?: string | null;
	};

	let { value = $bindable(''), onblur, ...restProps }: Props = $props();

	const handleBlur: FocusEventHandler<HTMLInputElement> = (e) => {
		if (typeof value === 'string') value = value.trim();
		onblur?.(e);
	};
</script>

<Input
	type="email"
	inputmode="email"
	autocapitalize="off"
	autocorrect="off"
	spellcheck={false}
	bind:value
	onblur={handleBlur}
	{...restProps}
/>
