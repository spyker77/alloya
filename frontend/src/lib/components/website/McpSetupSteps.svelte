<script lang="ts">
	import { CodeBlock, type CodeLanguage } from '#lib/components/ui/code-block/index.js';
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Download } from '@lucide/svelte';

	export interface McpSetupStep {
		title: string;
		text: string;
		code?: { value: string; language: CodeLanguage; hint: string };
		note?: string;
		download?: { href: string; label: string; filename: string };
	}

	let { steps }: { steps: McpSetupStep[] } = $props();
</script>

<ol class="space-y-10">
	{#each steps as step, i (i)}
		<li class="grid grid-cols-[2rem_minmax(0,1fr)] items-start gap-x-4 gap-y-3">
			<span
				class="bg-primary/10 text-primary flex h-8 w-8 items-center justify-center rounded-full text-sm font-semibold"
				aria-hidden="true">{i + 1}</span
			>
			<h3 class="text-foreground pt-0.5 text-lg font-semibold">{step.title}</h3>
			<div class="col-span-2 min-w-0 space-y-4 sm:col-span-1 sm:col-start-2">
				<p class="text-muted-foreground text-base leading-relaxed wrap-break-word">{step.text}</p>
				{#if step.code}
					<CodeBlock code={step.code.value} language={step.code.language} label={step.code.hint} variant="block" />
				{/if}
				{#if step.download}
					<ActionGroup layout="adaptive">
						<a
							href={step.download.href}
							download={step.download.filename}
							class={buttonVariants({ variant: 'outline' })}
						>
							<Download aria-hidden="true" />
							{step.download.label}
						</a>
					</ActionGroup>
				{/if}
				{#if step.note}
					<p class="text-muted-foreground text-sm leading-relaxed">{step.note}</p>
				{/if}
			</div>
		</li>
	{/each}
</ol>
