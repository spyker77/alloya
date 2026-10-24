<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { Sparkles } from '@lucide/svelte';

	interface Props {
		summary: string;
		class?: string;
	}

	let { summary, class: className }: Props = $props();
</script>

<div class={className}>
	<div class="mb-3 flex items-center gap-2">
		<Sparkles class="text-muted-foreground h-4 w-4" aria-hidden="true" />
		<span class="text-muted-foreground text-sm font-medium">{m.calls_details_summary()}</span>
	</div>
	<p class="text-muted-foreground text-sm leading-relaxed">{summary}</p>
</div>
