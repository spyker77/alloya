<script lang="ts">
	import { cn } from '#lib/utils/index.js';
	import { inputVariants } from '#lib/components/ui/control-variants.js';
	import type { HTMLTextareaAttributes } from 'svelte/elements';

	type Props = Omit<HTMLTextareaAttributes, 'value'> & {
		class?: string;
		value?: string;
		invalid?: boolean;
		autoResize?: boolean;
	};

	let { class: className, value = $bindable(''), invalid = false, autoResize = false, ...restProps }: Props = $props();

	let el = $state<HTMLTextAreaElement | null>(null);

	function fit(node: HTMLTextAreaElement) {
		if (!node.clientWidth) return;
		node.style.height = 'auto';
		node.style.height = node.scrollHeight + 'px';
	}

	$effect(() => {
		void value;
		if (autoResize && el) fit(el);
	});

	$effect(() => {
		if (!autoResize || !el) return;
		const node = el;
		let width = node.clientWidth;
		let frame: number;
		const observer = new ResizeObserver(() => {
			if (node.clientWidth === width) return;
			width = node.clientWidth;
			cancelAnimationFrame(frame);
			if (width) frame = requestAnimationFrame(() => fit(node));
		});
		observer.observe(node);
		return () => {
			observer.disconnect();
			cancelAnimationFrame(frame);
		};
	});
</script>

<textarea
	bind:this={el}
	bind:value
	aria-invalid={invalid || undefined}
	class={cn(
		inputVariants({ size: 'textarea', shape: 'rect', invalid }),
		autoResize && 'max-h-[50vh] overflow-y-auto',
		className
	)}
	{...restProps}></textarea>
