<script lang="ts">
	import { Marked } from 'marked';
	import DOMPurify from 'isomorphic-dompurify';
	import { cn } from '$lib/utils';
	import { Textarea } from '$lib/components/ui/textarea';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Pencil, Eye } from 'lucide-svelte';
	import * as m from '$lib/i18n/messages-shared';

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

	// Hide the sticky toggle before it escapes the parent card boundary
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

	// Instance-scoped marked — no global mutation
	const markedInstance = new Marked({ breaks: true, gfm: true });

	const renderedMarkdown = $derived.by(() => {
		if (!value) return '';
		const raw = markedInstance.parse(value) as string;
		return DOMPurify.sanitize(raw);
	});
</script>

<div class={cn('relative', className)}>
	<!-- Sticky toggle — floats in place during page scroll -->
	<div
		class="pointer-events-none sticky top-4 z-10 -mb-12 flex justify-end transition-opacity duration-150"
		class:opacity-0={!showToggle}
	>
		<div class:pointer-events-auto={showToggle}>
			<div class="glass shadow-soft border-border rounded-lg border">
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
		<div class="markdown-preview min-h-[150px]">
			{#if value}
				<!-- eslint-disable-next-line svelte/no-at-html-tags -->
				{@html renderedMarkdown}
			{:else}
				<p class="text-muted-foreground italic">
					{placeholder || m.markdown_nothingtopreview()}
				</p>
			{/if}
		</div>
	{:else}
		<Textarea
			autoResize
			bind:value
			{placeholder}
			{disabled}
			class="min-h-[150px] resize-none border-0 shadow-none focus-visible:ring-0 focus-visible:ring-offset-0"
		/>
	{/if}

	<!-- Sentinel for IntersectionObserver — hides toggle before it escapes the card -->
	<div bind:this={sentinelEl} class="pointer-events-none -mt-px h-px" aria-hidden="true"></div>
</div>

<style>
	/* Markdown preview typography styles */
	.markdown-preview {
		font-size: 0.875rem;
		line-height: 1.625;
	}

	.markdown-preview :global(h1),
	.markdown-preview :global(h2),
	.markdown-preview :global(h3),
	.markdown-preview :global(h4),
	.markdown-preview :global(h5),
	.markdown-preview :global(h6) {
		font-weight: 600;
		margin-top: 1.5em;
		margin-bottom: 0.5em;
		line-height: 1.3;
	}

	.markdown-preview :global(h1:first-child),
	.markdown-preview :global(h2:first-child),
	.markdown-preview :global(h3:first-child) {
		margin-top: 0;
	}

	.markdown-preview :global(h1) {
		font-size: 1.5rem;
	}

	.markdown-preview :global(h2) {
		font-size: 1.25rem;
	}

	.markdown-preview :global(h3) {
		font-size: 1.125rem;
	}

	.markdown-preview :global(h4) {
		font-size: 1rem;
	}

	.markdown-preview :global(p) {
		margin-bottom: 1em;
	}

	.markdown-preview :global(p:last-child) {
		margin-bottom: 0;
	}

	.markdown-preview :global(ul),
	.markdown-preview :global(ol) {
		margin-left: 1.5em;
		margin-bottom: 1em;
	}

	.markdown-preview :global(ul) {
		list-style-type: disc;
	}

	.markdown-preview :global(ol) {
		list-style-type: decimal;
	}

	.markdown-preview :global(li) {
		margin-bottom: 0.25em;
	}

	.markdown-preview :global(li > ul),
	.markdown-preview :global(li > ol) {
		margin-top: 0.25em;
		margin-bottom: 0;
	}

	.markdown-preview :global(strong) {
		font-weight: 600;
	}

	.markdown-preview :global(em) {
		font-style: italic;
	}

	.markdown-preview :global(code) {
		background-color: var(--color-muted);
		padding: 0.2em 0.4em;
		border-radius: 0.25rem;
		font-size: 0.875em;
		font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	}

	.markdown-preview :global(pre) {
		background-color: var(--color-muted);
		padding: 1em;
		border-radius: 0.5rem;
		overflow-x: auto;
		margin-bottom: 1em;
	}

	.markdown-preview :global(pre code) {
		background: none;
		padding: 0;
	}

	.markdown-preview :global(blockquote) {
		border-left: 3px solid var(--color-primary);
		padding-left: 1em;
		margin-left: 0;
		margin-bottom: 1em;
		color: var(--color-muted-foreground);
		font-style: italic;
	}

	.markdown-preview :global(hr) {
		border: none;
		border-top: 1px solid var(--color-border);
		margin: 1.5em 0;
	}

	.markdown-preview :global(a) {
		color: var(--color-primary);
		text-decoration: underline;
	}

	.markdown-preview :global(a:hover) {
		opacity: 0.8;
	}

	.markdown-preview :global(table) {
		width: 100%;
		border-collapse: collapse;
		margin-bottom: 1em;
	}

	.markdown-preview :global(th),
	.markdown-preview :global(td) {
		border: 1px solid var(--color-border);
		padding: 0.5em 0.75em;
		text-align: left;
	}

	.markdown-preview :global(th) {
		background-color: var(--color-muted);
		font-weight: 600;
	}
</style>
