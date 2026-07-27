<script lang="ts">
	import { Copy, Check } from 'lucide-svelte';
	import * as m from '$lib/i18n/messages-shared';
	import { copyText } from '$lib/utils';
	import { COPY_FEEDBACK_DURATION_MS } from '$lib/constants';

	let { text, class: className = '' }: { text: string; class?: string } = $props();

	let copied = $state(false);
	let timer: ReturnType<typeof setTimeout>;

	async function copy() {
		if (!(await copyText(text))) return; // no clipboard access — don't show false success
		copied = true;
		clearTimeout(timer);
		timer = setTimeout(() => (copied = false), COPY_FEEDBACK_DURATION_MS);
	}

	$effect(() => () => clearTimeout(timer));
</script>

<button
	type="button"
	onclick={copy}
	class={`border-border text-muted-foreground hover:text-foreground inline-flex shrink-0 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${className}`}
	aria-label={copied ? m.common_copied() : m.common_copy()}
>
	{#if copied}
		<Check class="h-3.5 w-3.5" aria-hidden="true" />
		{m.common_copied()}
	{:else}
		<Copy class="h-3.5 w-3.5" aria-hidden="true" />
		{m.common_copy()}
	{/if}
</button>
