<script lang="ts">
	import * as m from '#lib/i18n/messages-dashboard.js';

	let { hasHumanTurns }: { hasHumanTurns: boolean } = $props();
</script>

<div class="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
	<span class="inline-flex items-center gap-1.5">
		<span class="bg-primary size-3 rounded-full"></span>{m.calls_details_customer()}
	</span>
	<span class="inline-flex items-center gap-1.5">
		<span class="bg-muted border-border size-3 rounded-full border"></span>{m.calls_details_aiassistant()}
	</span>
	{#if hasHumanTurns}
		<span class="inline-flex items-center gap-1.5">
			<span class="bg-accent ring-border/60 size-3 rounded-full ring-1"></span>{m.calls_speaker_operator()}
		</span>
	{/if}
</div>
