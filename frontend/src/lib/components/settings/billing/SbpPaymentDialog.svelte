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
	import { Smartphone } from 'lucide-svelte';
	import { formatCostMajor, getErrorMessage, minorToMajor } from '$lib/utils';
	import { REGION } from '$lib/region';
	import PlanPickerList from './PlanPickerList.svelte';
	import QRCode from 'qrcode';

	interface Props {
		open: boolean;
	}

	let { open = $bindable() }: Props = $props();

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

	// onOpenChange only fires for the Dialog's own close paths (X / Esc / overlay),
	// not for programmatic `open = false` — so the cancel/close buttons reset here.
	function close() {
		resetState();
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
			qrPaymentResult = result;
			// Render QR client-side from the deeplink the wire provider returned
			qrDataUrl = await QRCode.toDataURL(result.deeplink, {
				margin: 1,
				width: 320,
				color: { dark: '#000000', light: '#ffffff' }
			});
			dialogState = 'show_qr';
		} catch (err) {
			toast.error(getErrorMessage(err, m.settings_sbp_request_failed()));
		} finally {
			isSubmitting = false;
		}
	}

	async function copyDeeplink() {
		if (!qrPaymentResult) return;
		try {
			await navigator.clipboard.writeText(qrPaymentResult.deeplink);
			toast.success(m.settings_sbp_link_copied());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		}
	}
</script>

<Dialog
	bind:open
	title={m.settings_sbp_dialog_title()}
	onOpenChange={(o) => {
		if (!o) resetState();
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
		<div class="space-y-5">
			<div class="flex flex-col items-center gap-3">
				<img
					src={qrDataUrl}
					alt={m.settings_sbp_qr_alt()}
					class="bg-card rounded-lg border-2 border-white p-2"
					width="320"
					height="320"
				/>
				<div class="text-center">
					<div class="text-foreground text-2xl font-bold">
						{formatCostMajor(minorToMajor(qrPaymentResult.amount), REGION.DEFAULT_CURRENCY, 0)}
					</div>
					<div class="text-muted-foreground text-xs tabular-nums">
						{m.settings_sbp_qr_id_label()}: {qrPaymentResult.qr_id.slice(0, 13)}…
					</div>
				</div>
			</div>

			<div class="bg-muted/30 space-y-2 rounded-lg p-3 text-sm">
				<div class="flex items-start gap-2">
					<Smartphone class="text-primary mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
					<div class="text-foreground">{m.settings_sbp_qr_instructions()}</div>
				</div>
			</div>

			<div class="flex flex-wrap items-center justify-between gap-2">
				<Button variant="outline" size="sm" onclick={copyDeeplink}>
					{m.settings_sbp_copy_link()}
				</Button>
				<Button onclick={close}>{m.common_close()}</Button>
			</div>
		</div>
	{/if}
</Dialog>
