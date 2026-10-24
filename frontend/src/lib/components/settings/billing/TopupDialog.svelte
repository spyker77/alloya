<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { topupBalance, topupByInvoice, topupBySbp } from '#lib/api/generated/index.js';
	import type { PaymentProviderEnum, SbpPaymentResponse, TopupInvoiceResponse } from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { FileText } from '@lucide/svelte';
	import { currencySymbol, formatCostMinor, formatPriceMinor, getErrorMessage } from '#lib/utils/index.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import SbpQrPanel from './SbpQrPanel.svelte';
	import QRCode from 'qrcode';
	import { REGION } from '#lib/region.js';
	import { moneyInputMinor } from './helpers';

	interface Props {
		open: boolean;
		cardProvider: PaymentProviderEnum;
		currency: string;
		onReload: () => Promise<void> | void;
	}

	let { open = $bindable(), cardProvider, currency, onReload }: Props = $props();

	const TOPUP_PRESETS_MINOR = [300_000, 1_000_000, 3_000_000, 10_000_000] as const;
	type TopupMethod = 'card' | 'sbp' | 'invoice';

	let topupDraft = $state<string | number>(TOPUP_PRESETS_MINOR[1] / 100);
	let topupAmountMinor = $derived(moneyInputMinor(topupDraft));
	let method = $state<TopupMethod>('card');
	let sbpResult = $state<SbpPaymentResponse | null>(null);
	let sbpQrDataUrl = $state<string | null>(null);
	let invoiceResult = $state<TopupInvoiceResponse | null>(null);

	const METHOD_LABELS: Record<TopupMethod, () => string> = {
		card: m.billing_topup_method_card,
		sbp: m.billing_topup_method_sbp,
		invoice: m.billing_topup_method_invoice
	};

	const METHOD_DESCRIPTIONS: Record<TopupMethod, () => string> = {
		card: m.billing_topup_description,
		sbp: m.billing_topup_sbp_description,
		invoice: m.billing_topup_invoice_description
	};
	const methods = $derived(
		Object.entries(METHOD_LABELS).filter(([id]) => REGION.COUNTRY_CODE === 'RU' || id === 'card')
	);

	function resetResults() {
		sbpResult = null;
		sbpQrDataUrl = null;
		invoiceResult = null;
	}

	function closeAfterPayment() {
		resetResults();
		open = false;
		void onReload();
	}

	const topup = createResource(
		async () => {
			if (topupAmountMinor === null) return;
			if (method === 'card') {
				const origin = window.location.origin;
				const resp = await topupBalance({
					body: {
						amount: topupAmountMinor,
						payment_provider: cardProvider,
						success_url: `${origin}/dashboard/settings?tab=billing&topup=success`,
						fail_url: `${origin}/dashboard/settings?tab=billing&topup=fail`
					},
					throwOnError: true
				});
				if (resp.redirect_url) {
					window.location.href = resp.redirect_url;
					return;
				}
				toast.error(m.billing_topup_no_redirect());
				await onReload();
				return;
			}
			if (method === 'sbp') {
				const result = await topupBySbp({ body: { amount: topupAmountMinor }, throwOnError: true });
				const qrDataUrl = await QRCode.toDataURL(result.deeplink, {
					margin: 1,
					width: 320,
					color: { dark: '#000000', light: '#ffffff' }
				});
				if (!open) return;
				sbpQrDataUrl = qrDataUrl;
				sbpResult = result;
				return;
			}
			const invoice = await topupByInvoice({ body: { amount: topupAmountMinor }, throwOnError: true });
			if (!open) return;
			invoiceResult = invoice;
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.errors_generic());
				toast.error(message);
				return message;
			}
		}
	);

	function submitTopup() {
		if (topupAmountMinor === null || topupAmountMinor < 10_000) {
			toast.error(m.billing_topup_min_amount({ amount: formatPriceMinor(10_000, currency) }));
			return;
		}
		void topup.run();
	}
</script>

<Dialog
	bind:open
	title={m.billing_topup_title()}
	onOpenChange={(o) => {
		if (o) {
			resetResults();
			return;
		}
		const settled = sbpResult !== null || invoiceResult !== null;
		resetResults();
		if (settled) void onReload();
	}}
>
	{#if sbpResult && sbpQrDataUrl}
		<SbpQrPanel
			amount={sbpResult.amount}
			{currency}
			qrId={sbpResult.qr_id}
			deeplink={sbpResult.deeplink}
			qrDataUrl={sbpQrDataUrl}
			instructions={m.billing_topup_sbp_qr_instructions()}
			onClose={closeAfterPayment}
		/>
	{:else if invoiceResult}
		<div class="space-y-5">
			<div class="flex flex-col items-center gap-3 text-center">
				<FileText class="text-primary h-10 w-10" aria-hidden="true" />
				<div>
					<div class="text-foreground font-semibold">
						{m.billing_topup_invoice_issued({ number: invoiceResult.invoice_number ?? '—' })}
					</div>
					<div class="text-foreground mt-1 text-2xl font-bold">
						{formatCostMinor(invoiceResult.amount, currency, 2)}
					</div>
				</div>
			</div>

			<p class="text-muted-foreground text-sm">{m.billing_topup_invoice_hint()}</p>

			<div class="flex flex-wrap items-center justify-between gap-2">
				{#if invoiceResult.pdf_url}
					<Button variant="outline" href={invoiceResult.pdf_url} target="_blank" rel="noopener">
						{m.billing_topup_invoice_pdf()}
					</Button>
				{:else}
					<span></span>
				{/if}
				<Button onclick={closeAfterPayment}>{m.common_close()}</Button>
			</div>
		</div>
	{:else}
		<div class="space-y-4">
			{#if methods.length > 1}
				<SegmentedControl
					segments={methods.map(([id, label]) => ({ id, label: label() }))}
					value={method}
					onchange={(id) => (method = id as TopupMethod)}
				/>
			{/if}

			<p class="text-muted-foreground min-h-10 text-sm">{METHOD_DESCRIPTIONS[method]()}</p>

			<div class="grid grid-cols-2 gap-2">
				{#each TOPUP_PRESETS_MINOR as preset (preset)}
					<Button
						variant={topupAmountMinor === preset ? 'default' : 'outline'}
						onclick={() => (topupDraft = preset / 100)}
					>
						{formatPriceMinor(preset, currency)}
					</Button>
				{/each}
			</div>

			<div>
				<Label for="topup-custom">{m.billing_topup_custom()} ({currencySymbol(currency)})</Label>
				<Input id="topup-custom" type="number" min="100" step="0.01" bind:value={topupDraft} />
			</div>

			<ActionGroup layout="stack" class="sm:justify-end">
				<Button disabled={topup.isLoading} onclick={submitTopup} data-testid="billing-topup-submit">
					{method === 'invoice'
						? m.billing_topup_get_invoice()
						: method === 'sbp'
							? m.settings_sbp_get_qr()
							: m.billing_topup_submit()}
				</Button>
				<Button variant="outline" disabled={topup.isLoading} onclick={() => (open = false)}>
					{m.billing_topup_cancel()}
				</Button>
			</ActionGroup>
		</div>
	{/if}
</Dialog>
