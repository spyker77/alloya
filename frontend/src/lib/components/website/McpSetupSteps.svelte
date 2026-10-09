<script lang="ts">
	import { CodeBlock, type CodeLanguage } from '$lib/components/ui/code-block';

	export interface McpSetupStep {
		text: string;
		code?: { value: string; language: CodeLanguage; hint: string };
		note?: string;
	}

	let { steps }: { steps: McpSetupStep[] } = $props();
</script>

<ol class="space-y-8">
	{#each steps as step, i (i)}
		<li class="space-y-4">
			<div class="flex items-start gap-4">
				<span
					class="bg-primary/10 text-primary flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-sm font-semibold"
					aria-hidden="true">{i + 1}</span
				>
				<p class="text-muted-foreground min-w-0 pt-1 text-base leading-relaxed wrap-break-word">{step.text}</p>
			</div>
			{#if step.code}
				<CodeBlock code={step.code.value} language={step.code.language} label={step.code.hint} variant="block" />
			{/if}
			{#if step.note}
				<p class="text-muted-foreground text-sm leading-relaxed">{step.note}</p>
			{/if}
		</li>
	{/each}
</ol>
