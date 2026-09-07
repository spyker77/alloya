<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import { BillingInterval } from '$lib/constants';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { listPlans } from '$lib/api/generated';
	import type { BillingIntervalEnum, BillingPlanResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Check } from '@lucide/svelte';
	import { cn, getErrorMessage } from '$lib/utils';
	import { monthlyEquivalentLabel, planPriceLabel } from './helpers';
	import { pricingTierMessages } from '$lib/i18n/lookups-website';
	import type { PricingTierKey } from '$lib/data/pricing';

	interface Props {
		open: boolean;
		billingInterval: BillingIntervalEnum;
		selectedPlanId: string | null;
	}

	let { open, billingInterval = $bindable(), selectedPlanId = $bindable() }: Props = $props();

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
	<SegmentedControl
		value={billingInterval}
		segments={[
			{ id: 'monthly', label: m.website_pricing_toggle_monthly() },
			{ id: 'yearly', label: m.website_pricing_toggle_annual() }
		]}
		onchange={(id) => (billingInterval = id as BillingIntervalEnum)}
	/>

	{#if isLoadingPlans}
		<div class="flex items-center justify-center py-10"><Spinner size="lg" /></div>
	{:else}
		<div class="space-y-2" role="radiogroup" aria-label={m.settings_select_plan_title()}>
			{#each paidPlans as plan (plan.id)}
				{@const selected = plan.id === selectedPlanId}
				<button
					type="button"
					role="radio"
					aria-checked={selected}
					class={cn(
						'border-border flex w-full items-center justify-between rounded-lg border p-4 text-left transition-colors',
						selected ? 'border-primary bg-primary/5' : 'hover:bg-muted/50'
					)}
					onclick={() => (selectedPlanId = plan.id)}
				>
					<div>
						<div class="text-foreground font-semibold">{tierDisplayName(plan)}</div>
						<div class="text-muted-foreground text-xs">{planPriceLabel(plan, billingInterval)}</div>
						{#if billingInterval === BillingInterval.YEARLY}
							<div class="text-muted-foreground mt-1 text-xs">
								{monthlyEquivalentLabel(plan)}
							</div>
						{/if}
					</div>
					{#if selected}
						<Check class="text-primary h-4 w-4" aria-hidden="true" />
					{/if}
				</button>
			{/each}
		</div>
	{/if}
</div>
