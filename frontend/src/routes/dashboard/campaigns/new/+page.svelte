<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { goto } from '$app/navigation';
	import { createCampaign } from '$lib/api/generated';

	import { toast } from 'svelte-sonner';
	import { ChevronLeft } from 'lucide-svelte';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardHeader } from '$lib/components/ui/card';
	import { CampaignForm } from '$lib/components/campaign-form';
	import { ScheduleType, type ScheduleTypeType } from '$lib/constants';
	import { getErrorMessage } from '$lib/utils';

	let { data } = $props();

	let assistants = $derived(data.assistants);
	let isLoading = $state(false);
	let isCreating = $state(false);

	let formRef = $state<CampaignForm>();

	// Form state
	let name = $state('');
	let description = $state('');
	let assistantId = $state('');
	let scheduleType = $state<ScheduleTypeType>(ScheduleType.IMMEDIATE);
	let scheduledAt = $state('');
	let cronExpression = $state('');
	let callList = $state<Array<{ phone: string; name?: string | null }>>([]);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();

		const isValid = await formRef?.validate();
		if (!isValid) return;

		isCreating = true;
		try {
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
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocreate()));
		} finally {
			isCreating = false;
		}
	}
</script>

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

	{#if isLoading}
		<div class="space-y-6">
			{#each Array(3) as _, i (i)}
				<Card>
					<CardHeader>
						<div class="skeleton-shimmer h-6 w-32 rounded"></div>
						<div class="skeleton-shimmer mt-1 h-4 w-48 rounded"></div>
					</CardHeader>
					<CardContent class="space-y-4">
						<div class="grid gap-4 md:grid-cols-2">
							<div class="space-y-2">
								<div class="skeleton-shimmer h-4 w-16 rounded"></div>
								<div class="skeleton-shimmer h-10 w-full rounded"></div>
							</div>
							<div class="space-y-2">
								<div class="skeleton-shimmer h-4 w-20 rounded"></div>
								<div class="skeleton-shimmer h-10 w-full rounded"></div>
							</div>
						</div>
					</CardContent>
				</Card>
			{/each}
		</div>
	{:else}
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
				disabled={isCreating}
			/>

			<!-- Actions -->
			<div class="flex gap-4">
				<Button type="submit" disabled={isCreating}>
					{#if isCreating}
						<Spinner />
					{/if}
					{m.campaigns_createcampaign()}
				</Button>
				<Button variant="outline" href="/dashboard/campaigns" disabled={isCreating}>{m.common_cancel()}</Button>
			</div>
		</form>
	{/if}
</div>
