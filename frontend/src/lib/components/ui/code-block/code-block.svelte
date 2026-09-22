<script lang="ts" module>
	import { refractor } from 'refractor/core';
	import bash from 'refractor/bash';
	import json5 from 'refractor/json5';
	import yaml from 'refractor/yaml';

	export type CodeLanguage = 'json' | 'json5' | 'yaml' | 'bash';
	type HighlightNode = ReturnType<typeof refractor.highlight>['children'][number];
	const MAX_HIGHLIGHT_LENGTH = 32_768;

	refractor.register(bash);
	refractor.languages.insertBefore('bash', 'function', {
		command: { pattern: /(^[\t ]*)[\w./-]+(?=[\t ]|$)/m, lookbehind: true, alias: 'function' }
	});
	refractor.register(json5);
	refractor.register(yaml);
</script>

<script lang="ts">
	import { CopyButton } from '$lib/components/ui/copy-button';
	import { cn } from '$lib/utils';

	interface Props {
		code: string;
		language: CodeLanguage;
		label: string;
		variant: 'block' | 'inline';
		class?: string;
	}

	let { code, language, label, variant, class: className }: Props = $props();
	const nodes = $derived(
		code.length <= MAX_HIGHLIGHT_LENGTH
			? refractor.highlight(code, language).children
			: [{ type: 'text' as const, value: code }]
	);
</script>

{#snippet tokens(children: HighlightNode[])}
	{#each children as node, index (index)}
		{#if node.type === 'text'}{node.value}{:else if node.type === 'element'}<span class={node.properties.className}
				>{@render tokens(node.children)}</span
			>{/if}
	{/each}
{/snippet}

{#snippet source()}
	<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
	<pre
		role="region"
		aria-label={label}
		tabindex="0"
		class="text-foreground focus-visible:ring-ring min-w-0 flex-1 overflow-x-auto rounded-md font-mono text-sm leading-relaxed focus-visible:ring-2 focus-visible:outline-none"><code
			class="language-{language}">{@render tokens(nodes)}</code
		></pre>
{/snippet}

{#snippet copy()}
	<CopyButton text={code} variant="ghost" size="icon" class="text-muted-foreground shrink-0" />
{/snippet}

<div
	class={cn(
		'code-block min-w-0',
		variant === 'block'
			? 'surface border-surface-border shadow-soft-lg rounded-3xl border p-6 sm:p-8'
			: 'flex items-center gap-2 rounded-lg py-1 pr-1 pl-3',
		className
	)}
>
	{#if variant === 'block'}
		<div class="mb-3 flex items-center justify-between gap-3">
			<span class="text-muted-foreground min-w-0 font-mono text-xs wrap-anywhere">{label}</span>
			{@render copy()}
		</div>
		{@render source()}
	{:else}
		{@render source()}
		{@render copy()}
	{/if}
</div>

<style>
	.code-block :global(.token.property),
	.code-block :global(.token.key),
	.code-block :global(.token.function),
	.code-block :global(.token.builtin) {
		color: var(--color-primary-700);
	}

	.code-block :global(.token.string) {
		color: var(--color-info-700);
	}

	.code-block :global(.token.comment) {
		color: var(--color-muted-foreground);
	}

	@media (hover: hover) and (pointer: fine) {
		@media not (any-pointer: coarse) {
			.code-block:not(:hover):not(:focus-within) :global([data-copied='false']) {
				opacity: 0;
				pointer-events: none;
			}
		}
	}
</style>
