<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { createCampaign } from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { CampaignForm } from '$lib/components/campaign-form';
	import PageHeader from '$lib/components/ui/page-header/page-header.svelte';
	import { ScheduleType, type ScheduleTypeType } from '$lib/constants';
	import { getErrorMessage } from '$lib/utils';
	import { onMount } from 'svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { trackUnsaved } from '$lib/stores/unsaved-changes.svelte';

	let { data } = $props();

	let assistants = $derived(data.assistants);

	let formRef = $state<CampaignForm>();

	// Form state
	let name = $state('');
	let description = $state('');
	let assistantId = $state('');
	let scheduleType = $state<ScheduleTypeType>(ScheduleType.IMMEDIATE);
	let scheduledAt = $state('');
	let cronExpression = $state('');
	let callList = $state<Array<{ phone: string; name?: string | null }>>([]);

	const unsavedTracker = trackUnsaved('campaign-new', () => ({
		name,
		description,
		assistantId,
		scheduleType,
		scheduledAt,
		cronExpression,
		callListCount: callList.length
	}));
	onMount(() => unsavedTracker.capture());

	const createAction = createResource(
		async () => {
			await createCampaign({
				body: {
					name,
					description: description || null,
					assistant_id: assistantId,
					schedule_type: scheduleType,
					scheduled_at: scheduleType === ScheduleType.SCHEDULED && scheduledAt ? scheduledAt : null,
					cron_expression: scheduleType === ScheduleType.RECURRING ? cronExpression : null,
					call_list: callList
				},
				throwOnError: true
			});
			unsavedTracker.release();
			toast.success(m.toasts_campaigncreated());
			goto('/dashboard/campaigns');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocreate()) }
	);

	$effect(() => {
		if (createAction.error) toast.error(createAction.error);
	});

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		const isValid = await formRef?.validate();
		if (!isValid) return;
		await createAction.run();
	}
</script>

<DashboardPageMeta title={m.campaigns_new_title()} />

<div class="space-y-6">
	<PageHeader
		backHref="/dashboard/campaigns"
		title={m.campaigns_newcampaign()}
		description={m.campaigns_form_subtitle()}
	/>

	<form onsubmit={handleSubmit} novalidate class="space-y-6">
		<CampaignForm
			bind:this={formRef}
			bind:name
			bind:description
			bind:assistantId
			bind:scheduleType
			bind:scheduledAt
			bind:cronExpression
			bind:callList
			{assistants}
			disabled={createAction.isLoading}
		/>

		<!-- Actions -->
		<div class="flex gap-4">
			<Button type="submit" disabled={createAction.isLoading}>
				{#if createAction.isLoading}
					<Spinner />
				{/if}
				{m.common_create()}
			</Button>
			<Button variant="outline" href="/dashboard/campaigns" disabled={createAction.isLoading}>
				{m.common_cancel()}
			</Button>
		</div>
	</form>
</div>
