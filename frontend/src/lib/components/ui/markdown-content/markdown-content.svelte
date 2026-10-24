<script lang="ts">
	import { Marked } from 'marked';
	import DOMPurify from 'isomorphic-dompurify';
	import { cn } from '#lib/utils/index.js';

	let { value, class: className }: { value: string; class?: string } = $props();
	const marked = new Marked({ breaks: true, gfm: true });
	const rendered = $derived(
		DOMPurify.sanitize(marked.parse(value) as string, {
			ALLOWED_TAGS: [
				'h1',
				'h2',
				'h3',
				'h4',
				'h5',
				'h6',
				'p',
				'br',
				'ul',
				'ol',
				'li',
				'strong',
				'em',
				'del',
				'code',
				'pre',
				'blockquote',
				'hr',
				'a',
				'table',
				'thead',
				'tbody',
				'tr',
				'th',
				'td'
			],
			ALLOWED_ATTR: ['href', 'title', 'start', 'align']
		})
	);
</script>

<div class={cn('markdown-preview min-w-0 overflow-x-auto', className)}>
	<!-- eslint-disable-next-line svelte/no-at-html-tags -->
	{@html rendered}
</div>

<style>
	.markdown-preview {
		font-size: 0.875rem;
		line-height: 1.625;
		overflow-wrap: anywhere;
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
