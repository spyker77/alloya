<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { cloneTeam, deleteTeam, updateTeam } from '$lib/api/generated';
	import type { TeamUpdate } from '$lib/api/generated';
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import PageHeader from '$lib/components/ui/page-header/page-header.svelte';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Avatar } from '$lib/components/ui/avatar';
	import { Alert } from '$lib/components/ui/alert';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { TeamForm } from '$lib/components/team-form';
	import { AssistantTestCard } from '$lib/components/assistant-test-card';
	import { ArrowRight, Copy, FlaskConical } from '@lucide/svelte';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { trackUnsaved } from '$lib/stores/unsaved-changes.svelte';

	let { data } = $props();
	// svelte-ignore state_referenced_locally
	let name = $state(data.team.name);
	// svelte-ignore state_referenced_locally
	let description = $state(data.team.description ?? '');
	// svelte-ignore state_referenced_locally
	let memberIds = $state<string[]>(data.team.members.map((member) => member.id));
	// svelte-ignore state_referenced_locally
	let entryAssistantId = $state<string | null>(data.team.entry_assistant_id ?? null);
	let confirmDeleteOpen = $state(false);
	let showTestPanel = $state(false);

	const unsavedTracker = trackUnsaved('team', () => ({ name, description, memberIds, entryAssistantId }));

	const testAssistantId = $derived(data.team.entry_assistant_id ?? data.team.members[0]?.id ?? null);
	const testAssistant = $derived(data.team.members.find((member) => member.id === testAssistantId));
	const hasDraftSetupChanges = $derived(
		entryAssistantId !== testAssistantId ||
			memberIds.length !== data.team.members.length ||
			data.team.members.some((member) => !memberIds.includes(member.id))
	);
	const testAssistantHasConnections = $derived.by(() => {
		const a = data.assistants.find((item) => item.id === testAssistantId);
		return (a?.enabled_integration_connection_ids?.length ?? 0) > 0 || (a?.enabled_mcp_connection_ids?.length ?? 0) > 0;
	});

	const saveAction = createResource(
		async () => {
			const payload: TeamUpdate = {
				name,
				description: description || null,
				member_ids: memberIds,
				entry_assistant_id: entryAssistantId
			};
			await updateTeam({ path: { team_id: data.team.id }, body: payload, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_teamupdated());
			goto('/dashboard/teams');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtoupdate()), toast: true }
	);

	const deleteAction = createResource(
		async () => {
			await deleteTeam({ path: { team_id: data.team.id }, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_teamdeleted());
			goto('/dashboard/teams');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtodelete()) }
	);

	const cloneAction = createResource(
		async () => {
			const cloned = await cloneTeam({ path: { team_id: data.team.id }, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_teamcloned());
			goto(`/dashboard/teams/${cloned.id}`);
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocloneteam()), toast: true }
	);

	$effect(() => {
		if (deleteAction.error) toast.error(deleteAction.error);
	});

	let loadedTeamId: string | undefined;
	$effect(() => {
		if (data.team.id === loadedTeamId) return;
		loadedTeamId = data.team.id;
		showTestPanel = false;
		name = data.team.name;
		description = data.team.description ?? '';
		memberIds = data.team.members.map((member) => member.id);
		entryAssistantId = data.team.entry_assistant_id ?? null;
		queueMicrotask(() => unsavedTracker.capture());
	});

	const busy = $derived(saveAction.isLoading || deleteAction.isLoading || cloneAction.isLoading);
	const testUnavailable = $derived(busy || hasDraftSetupChanges || !testAssistantId);

	$effect(() => {
		if (testUnavailable) showTestPanel = false;
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!name.trim()) {
			toast.error(m.errors_validationerror());
			return;
		}
		await saveAction.run();
	}
</script>

<DashboardPageMeta title={data.team.name} />

<div class="space-y-6">
	<PageHeader
		backHref="/dashboard/teams"
		title={data.team.name}
		description={m.teams_editsubtitle()}
		class="wrap-anywhere"
	>
		{#snippet actions()}
			<Button variant="outline" onclick={() => cloneAction.run()} disabled={busy}>
				{#if cloneAction.isLoading}
					<Spinner class="mr-2" />
				{:else}
					<Copy class="mr-2 h-4 w-4" />
				{/if}
				{m.teams_clone()}
			</Button>
			{#if testAssistantId || memberIds.length > 0}
				<Button
					onclick={() => (showTestPanel = !showTestPanel)}
					disabled={testUnavailable}
					aria-describedby={hasDraftSetupChanges ? 'team-test-draft' : 'team-test-config'}
				>
					{#if showTestPanel}
						{m.common_cancel()}
					{:else}
						<FlaskConical class="mr-2 h-4 w-4" />
						{m.teams_test()}
					{/if}
				</Button>
			{/if}
		{/snippet}
	</PageHeader>

	{#if testAssistant || hasDraftSetupChanges}
		<div class="space-y-2">
			{#if testAssistant}
				<p id="team-test-config" class="text-muted-foreground text-sm wrap-anywhere">
					{m.teams_testsavedentry({ name: testAssistant.name })}
				</p>
			{/if}
			{#if hasDraftSetupChanges}
				<Alert id="team-test-draft" variant="info">{m.teams_testsavefirst()}</Alert>
			{/if}
		</div>
	{/if}

	{#if showTestPanel && testAssistantId && !testUnavailable}
		<AssistantTestCard
			assistantId={testAssistantId}
			subject="team"
			hasConnectedSystems={testAssistantHasConnections}
			onclose={() => (showTestPanel = false)}
		/>
	{/if}

	<form onsubmit={handleSubmit} novalidate class="space-y-6">
		<TeamForm
			bind:name
			bind:description
			bind:memberIds
			bind:entryAssistantId
			assistants={data.assistants}
			currentTeamId={data.team.id}
			disabled={busy}
		/>

		{#if data.team.members.length > 0}
			<Card>
				<CardHeader>
					<CardTitle>{m.teams_profiles_title()}</CardTitle>
					<CardDescription>{m.teams_profiles_description()}</CardDescription>
				</CardHeader>
				<CardContent class="grid gap-2 @xl:grid-cols-2">
					{#each data.team.members as member (member.id)}
						<a
							href="/dashboard/assistants/{member.id}"
							class="hover:bg-muted/50 flex min-w-0 items-center gap-3 rounded-lg border p-3 transition-colors"
						>
							<Avatar name={member.name} seed={member.id} size="sm" />
							<span class="min-w-0 flex-1 truncate text-sm font-medium">{member.name}</span>
							<ArrowRight class="text-muted-foreground h-4 w-4 shrink-0" />
						</a>
					{/each}
				</CardContent>
			</Card>
		{/if}

		<div class="flex flex-wrap items-center justify-between gap-3">
			<div class="flex gap-4">
				<Button type="submit" disabled={busy}>
					{#if saveAction.isLoading}
						<Spinner />
					{/if}
					{m.common_save()}
				</Button>
				<Button variant="outline" href="/dashboard/teams" disabled={busy}>{m.common_cancel()}</Button>
			</div>
			<Button variant="destructive" onclick={() => (confirmDeleteOpen = true)} disabled={busy}>
				{#if deleteAction.isLoading}
					<Spinner class="mr-2" />
				{/if}
				{m.teams_delete()}
			</Button>
		</div>
	</form>
</div>

<ConfirmDialog
	bind:open={confirmDeleteOpen}
	title={m.teams_deleteconfirm_title()}
	description={m.teams_deleteconfirm_description()}
	confirmLabel={m.teams_delete()}
	loading={deleteAction.isLoading}
	onConfirm={() => deleteAction.run()}
/>
