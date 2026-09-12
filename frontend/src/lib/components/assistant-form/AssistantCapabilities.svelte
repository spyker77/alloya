<script lang="ts">
	import { onDestroy } from 'svelte';
	import { getAssistantCapabilities, CapabilityIssueEnum } from '$lib/api/generated';
	import * as m from '$lib/i18n/messages-dashboard';
	import { Button } from '$lib/components/ui/button';
	import { Badge } from '$lib/components/ui/badge';
	import { LoadError } from '$lib/components/ui/load-error';
	import { DisclosureButton } from '$lib/components/ui/disclosure-button';
	import { Spinner } from '$lib/components/ui/spinner';
	import * as mShared from '$lib/i18n/messages-shared';
	import { createResource } from '$lib/utils/resource.svelte';
	let {
		assistantId,
		disabled,
		hasUnsavedChanges
	}: { assistantId: string; disabled: boolean; hasUnsavedChanges: boolean } = $props();
	const id = $props.id();
	let open = $state(false);
	let limitsOpen = $state(false);
	const preview = createResource((signal) =>
		getAssistantCapabilities({ path: { assistant_id: assistantId }, signal, throwOnError: true })
	);
	onDestroy(() => preview.reset());
	function toggle() {
		open = !open;
		if (open && !hasUnsavedChanges && !preview.data && !preview.isLoading) void preview.run();
	}
	const ISSUE_LABELS = {
		[CapabilityIssueEnum.UNAVAILABLE]: m.assistants_capabilities_unavailable,
		[CapabilityIssueEnum.UNSUPPORTED_SCHEMA]: m.assistants_capabilities_unsupported,
		[CapabilityIssueEnum.AMBIGUOUS_NAME]: m.assistants_capabilities_ambiguous,
		[CapabilityIssueEnum.CONNECTION_LIMIT]: m.assistants_capabilities_connection_limit,
		[CapabilityIssueEnum.CATALOG_LIMIT]: m.assistants_capabilities_catalog_limit
	} satisfies Record<CapabilityIssueEnum, () => string>;
</script>

<div class="space-y-3">
	<DisclosureButton
		label={m.assistants_capabilities_inventory()}
		expanded={open}
		controls={id}
		onclick={toggle}
		{disabled}
	/>
	<div {id} hidden={!open} class="space-y-3">
		{#if hasUnsavedChanges}
			<p class="text-muted-foreground text-sm">{m.assistants_capabilities_save_first()}</p>
		{:else if preview.isLoading}
			<div class="text-muted-foreground flex items-center gap-2 text-sm">
				<Spinner size="sm" /><span aria-hidden="true">{mShared.aria_loading()}</span>
			</div>
		{:else if preview.error}
			<LoadError message={preview.error} onRetry={() => void preview.run()} retrying={preview.isLoading || disabled} />
		{:else if preview.data}
			{@const result = preview.data}
			{#if result.issues.length > 0}
				<ul class="space-y-2 text-sm" aria-label={m.assistants_capabilities_issues()}>
					{#each result.issues as issue, index (index)}
						<li class="border-warning/30 bg-warning-muted rounded-lg border p-3 wrap-anywhere">
							{issue.source} · {ISSUE_LABELS[issue.reason]()}
						</li>
					{/each}
				</ul>
			{/if}
			{#if result.tools.length === 0}<p class="text-sm">{m.assistants_capabilities_empty()}</p>{:else}
				<ul class="max-h-96 space-y-2 overflow-y-auto" aria-label={m.assistants_capabilities_inventory()}>
					{#each result.tools as tool (tool.name)}
						<li class="border-border space-y-1 rounded-lg border p-3 text-sm wrap-anywhere">
							<div class="flex flex-wrap items-center justify-between gap-2">
								<span class="font-medium">{tool.name}</span><Badge
									variant={tool.writes_external === false ? 'secondary' : 'warning'}
									>{tool.writes_external === false
										? m.assistants_capabilities_reads()
										: tool.writes_external === true
											? m.assistants_capabilities_writes()
											: m.assistants_capabilities_may_write()}</Badge
								>
							</div>
							<p class="text-muted-foreground whitespace-pre-wrap">{tool.description}</p>
						</li>
					{/each}
				</ul>
			{/if}
			{#if result.tools.length > 0 || result.issues.length > 0}
				<DisclosureButton
					label={m.assistants_capabilities_limits()}
					expanded={limitsOpen}
					controls={`${id}-limits`}
					onclick={() => (limitsOpen = !limitsOpen)}
				/>
				<div id={`${id}-limits`} hidden={!limitsOpen} class="text-muted-foreground text-xs">
					<p>
						{m.assistants_capabilities_resource_limits({
							tools: result.max_tools,
							bytes: result.catalog_bytes,
							maxBytes: result.max_catalog_bytes,
							concurrent: result.max_concurrent_calls,
							attempts: result.max_attempts_per_call
						})}
					</p>
					<p class="mt-2">
						{m.assistants_capabilities_write_limits({
							writes: result.max_writes_per_call,
							unclassified: result.max_unclassified_calls_per_call
						})}
					</p>
				</div>
			{/if}
		{/if}
		{#if !hasUnsavedChanges && !preview.isLoading && !preview.error}
			<Button variant="outline" size="sm" {disabled} onclick={() => void preview.run()}
				>{m.assistants_capabilities_check()}</Button
			>
		{/if}
	</div>
</div>
