<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { listPlans } from '#lib/api/generated/index.js';
	import type { BillingPlanResponse } from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Check } from '@lucide/svelte';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { planPriceLabel } from './helpers';
	import { pricingTierMessages } from '#lib/i18n/lookups-website.js';
	import type { PricingTierKey } from '#lib/data/pricing.js';

	interface Props {
		open: boolean;
		selectedPlanId: string | null;
	}

	let { open, selectedPlanId = $bindable() }: Props = $props();
	const groupName = $props.id();

	let plans = $state<BillingPlanResponse[]>([]);
	let isLoadingPlans = $state(false);

	let plansAttempted = $state(false);

	$effect(() => {
		if (!open) {
			plansAttempted = false;
			return;
		}
		if (plans.length === 0 && !isLoadingPlans && !plansAttempted) void load();
	});

	async function load() {
		plansAttempted = true;
		isLoadingPlans = true;
		try {
			plans = await listPlans({ throwOnError: true });
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			isLoadingPlans = false;
		}
	}

	const paidPlans = $derived(plans.filter((p) => p.monthly_price > 0));

	function tierDisplayName(plan: BillingPlanResponse): string {
		return pricingTierMessages(plan.tier as PricingTierKey)?.name() ?? plan.name;
	}
</script>

<div class="space-y-5">
	{#if isLoadingPlans}
		<div class="flex items-center justify-center py-10"><Spinner size="lg" /></div>
	{:else}
		<div class="space-y-2" role="radiogroup" aria-label={m.settings_select_plan_title()}>
			{#each paidPlans as plan (plan.id)}
				{@const selected = plan.id === selectedPlanId}
				<label
					class="selection-surface flex w-full cursor-pointer items-center justify-between gap-3 rounded-lg p-4 text-left"
				>
					<input class="sr-only" type="radio" name={groupName} value={plan.id} bind:group={selectedPlanId} />
					<span class="min-w-0">
						<span class="text-foreground block font-semibold">{tierDisplayName(plan)}</span>
						<span class="text-muted-foreground block text-xs">{planPriceLabel(plan)}</span>
					</span>
					{#if selected}
						<Check class="text-primary h-4 w-4 shrink-0" aria-hidden="true" />
					{/if}
				</label>
			{/each}
		</div>
	{/if}
</div>
