<script lang="ts">
	import { cn } from '$lib/utils';
	import { inputVariants } from '$lib/components/ui/control-variants';
	import type { HTMLTextareaAttributes } from 'svelte/elements';

	type Props = Omit<HTMLTextareaAttributes, 'value'> & {
		class?: string;
		value?: string;
		invalid?: boolean;
		autoResize?: boolean;
	};

	let { class: className, value = $bindable(''), invalid = false, autoResize = false, ...restProps }: Props = $props();

	let el = $state<HTMLTextAreaElement | null>(null);

	$effect(() => {
		void value;
		if (autoResize && el) {
			el.style.height = 'auto';
			el.style.height = el.scrollHeight + 'px';
		}
	});
</script>

<textarea
	bind:this={el}
	bind:value
	aria-invalid={invalid || undefined}
	class={cn(inputVariants({ size: 'textarea', invalid }), className)}
	{...restProps}
></textarea>
