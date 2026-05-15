<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import DashboardPageMeta from '$lib/components/DashboardPageMeta.svelte';
	import { goto } from '$app/navigation';
	import { createCampaign } from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import { ChevronLeft } from 'lucide-svelte';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { CampaignForm } from '$lib/components/campaign-form';
	import { ScheduleType, type ScheduleTypeType } from '$lib/constants';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';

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

<div class="space-y-8">
	<div class="flex items-center gap-4">
		<Button variant="ghost" size="icon" href="/dashboard/campaigns" aria-label={m.common_goback()}>
			<ChevronLeft class="h-5 w-5" />
		</Button>
		<div>
			<h1 class="text-3xl font-bold tracking-tight text-balance">{m.campaigns_newcampaign()}</h1>
			<p class="text-muted-foreground text-pretty">{m.campaigns_form_subtitle()}</p>
		</div>
	</div>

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
				{m.campaigns_createcampaign()}
			</Button>
			<Button variant="outline" href="/dashboard/campaigns" disabled={createAction.isLoading}>
				{m.common_cancel()}
			</Button>
		</div>
	</form>
</div>
