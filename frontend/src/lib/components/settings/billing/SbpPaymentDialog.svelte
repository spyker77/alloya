<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { requestSbpPayment } from '$lib/api/generated';
	import type { BillingIntervalEnum, SbpPaymentResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { getErrorMessage } from '$lib/utils';
	import PlanPickerList from './PlanPickerList.svelte';
	import SbpQrPanel from './SbpQrPanel.svelte';
	import QRCode from 'qrcode';
	import { REGION } from '$lib/region';

	interface Props {
		open: boolean;
		onClosed?: () => Promise<void> | void;
	}

	let { open = $bindable(), onClosed }: Props = $props();

	type DialogState = 'select_plan' | 'show_qr';

	let dialogState = $state<DialogState>('select_plan');
	let billingInterval = $state<BillingIntervalEnum>('monthly');
	let selectedPlanId = $state<string | null>(null);
	let isSubmitting = $state(false);
	let qrPaymentResult = $state<SbpPaymentResponse | null>(null);
	let qrDataUrl = $state<string | null>(null);

	function resetState() {
		dialogState = 'select_plan';
		billingInterval = 'monthly';
		selectedPlanId = null;
		qrPaymentResult = null;
		qrDataUrl = null;
	}

	function dismiss() {
		const wasShowingQr = dialogState === 'show_qr';
		resetState();
		if (wasShowingQr) void onClosed?.();
	}

	function close() {
		dismiss();
		open = false;
	}

	async function submitPlan() {
		if (!selectedPlanId) return;
		isSubmitting = true;
		try {
			const result = await requestSbpPayment({
				body: { plan_id: selectedPlanId, billing_interval: billingInterval },
				throwOnError: true
			});
			const dataUrl = await QRCode.toDataURL(result.deeplink, {
				margin: 1,
				width: 320,
				color: { dark: '#000000', light: '#ffffff' }
			});
			if (!open) return;
			qrPaymentResult = result;
			qrDataUrl = dataUrl;
			dialogState = 'show_qr';
		} catch (err) {
			toast.error(getErrorMessage(err, m.settings_sbp_request_failed()));
		} finally {
			isSubmitting = false;
		}
	}
</script>

<Dialog
	bind:open
	title={m.settings_sbp_dialog_title()}
	onOpenChange={(o) => {
		if (!o) dismiss();
	}}
>
	{#if dialogState === 'select_plan'}
		<div class="space-y-5">
			<p class="text-muted-foreground text-sm">{m.settings_sbp_select_plan_description()}</p>

			<PlanPickerList {open} bind:billingInterval bind:selectedPlanId />

			<div class="flex justify-end gap-2">
				<Button variant="outline" onclick={close} disabled={isSubmitting}>
					{m.common_cancel()}
				</Button>
				<Button onclick={submitPlan} disabled={!selectedPlanId || isSubmitting}>
					{#if isSubmitting}<Spinner size="sm" class="mr-2" />{/if}
					{m.settings_sbp_get_qr()}
				</Button>
			</div>
		</div>
	{:else if dialogState === 'show_qr' && qrDataUrl && qrPaymentResult}
		<SbpQrPanel
			amount={qrPaymentResult.amount}
			currency={REGION.DEFAULT_CURRENCY}
			qrId={qrPaymentResult.qr_id}
			deeplink={qrPaymentResult.deeplink}
			{qrDataUrl}
			instructions={m.settings_sbp_qr_instructions()}
			onClose={close}
		/>
	{/if}
</Dialog>
