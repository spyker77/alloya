<script lang="ts">
	import type { ActionOutcome, IntegrationOutcomeStatusEnum } from '#lib/api/generated/index.js';
	import * as m from '#lib/i18n/messages-dashboard.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import type { BadgeVariant } from '#lib/components/ui/badge/badge.svelte';
	let { outcome }: { outcome: ActionOutcome | null } = $props();
	const TONES = {
		read: 'success',
		confirmed: 'success',
		accepted: 'secondary',
		declined: 'error',
		unknown: 'warning',
		blocked: 'outline',
		readback_required: 'warning'
	} satisfies Record<IntegrationOutcomeStatusEnum, BadgeVariant>;
</script>

<div class="border-border bg-muted/30 space-y-1 rounded-lg border p-3 text-xs wrap-anywhere">
	{#if outcome}
		<div class="font-medium">{outcome.assistant_name}</div>
		<Badge variant={TONES[outcome.outcome]}>{outcome.summary}</Badge>
		<div class="text-muted-foreground">{outcome.tool_name}</div>
	{:else}
		<div class="text-muted-foreground">{m.calls_action_result_unavailable()}</div>
	{/if}
</div>
