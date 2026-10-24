<script lang="ts">
	import { MarkdownContent } from '#lib/components/ui/markdown-content/index.js';
	import { cn } from '#lib/utils/index.js';
	import { Textarea } from '#lib/components/ui/textarea/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { Pencil, Eye } from '@lucide/svelte';
	import * as m from '#lib/i18n/messages-shared.js';

	let {
		value = $bindable(''),
		placeholder = '',
		disabled = false,
		class: className = ''
	}: {
		value?: string;
		placeholder?: string;
		disabled?: boolean;
		class?: string;
	} = $props();

	let mode = $state<'edit' | 'preview'>('preview');
	let sentinelEl = $state<HTMLDivElement>();
	let showToggle = $state(true);

	$effect(() => {
		const el = sentinelEl;
		if (!el) return;

		const observer = new IntersectionObserver(
			([entry]) => {
				showToggle = entry.isIntersecting || entry.boundingClientRect.bottom > window.innerHeight;
			},
			{ rootMargin: '-60px 0px 0px 0px' }
		);

		observer.observe(el);
		return () => observer.disconnect();
	});
</script>

<div class={cn('relative', className)}>
	<div
		class="duration-fast pointer-events-none sticky top-4 z-10 mb-4 flex justify-end transition-opacity"
		class:opacity-0={!showToggle}
	>
		<div class:pointer-events-auto={showToggle}>
			<div class="glass shadow-soft border-border rounded-full border">
				<SegmentedControl
					segments={[
						{ id: 'edit', label: m.common_edit(), icon: Pencil },
						{ id: 'preview', label: m.common_preview(), icon: Eye }
					]}
					value={mode}
					onchange={(id) => (mode = id as 'edit' | 'preview')}
					{disabled}
					class="border-0 bg-transparent [&_button>span]:hidden sm:[&_button>span]:inline"
				/>
			</div>
		</div>
	</div>

	{#if mode === 'preview'}
		{#if value}
			<MarkdownContent {value} class="min-h-[150px]" />
		{:else}
			<p class="text-muted-foreground min-h-[150px] text-sm italic">
				{placeholder || m.markdown_nothingtopreview()}
			</p>
		{/if}
	{:else}
		<Textarea
			autoResize
			bind:value
			{placeholder}
			{disabled}
			class="min-h-[150px] resize-none border-0 shadow-none focus-visible:ring-0 focus-visible:ring-offset-0"
		/>
	{/if}

	<div bind:this={sentinelEl} class="pointer-events-none -mt-px h-px" aria-hidden="true"></div>
</div>
