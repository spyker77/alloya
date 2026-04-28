<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { topupBalance } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { formatCostMinor, getErrorMessage } from '$lib/utils';

	interface Props {
		open: boolean;
		onReload: () => Promise<void> | void;
	}

	let { open = $bindable(), onReload }: Props = $props();

	// Presets mirror tariff monthly prices so each tier's user has an obvious
	// top-off amount: 3k = overage buffer, 10k ≈ Росток/mo, 30k ≈ Дерево/mo,
	// 100k ≈ Оазис/mo. Custom input covers anything in between.
	const TOPUP_PRESETS_KOPECKS = [300_000, 1_000_000, 3_000_000, 10_000_000] as const;
	let topupAmountKopecks = $state<number>(TOPUP_PRESETS_KOPECKS[1]);
	let topupSubmitting = $state(false);

	async function submitTopup() {
		if (!topupAmountKopecks || topupAmountKopecks < 10_000) {
			toast.error(m.billing_topup_min_amount());
			return;
		}
		topupSubmitting = true;
		try {
			const origin = window.location.origin;
			const resp = await topupBalance({
				body: {
					amount: topupAmountKopecks,
					payment_provider: 'cloudpayments',
					success_url: `${origin}/dashboard/settings?tab=billing&topup=success`,
					fail_url: `${origin}/dashboard/settings?tab=billing&topup=fail`
				},
				throwOnError: true
			});
			if (resp.redirect_url) {
				window.location.href = resp.redirect_url;
				return;
			}
			open = false;
			await onReload();
		} catch (err) {
			toast.error(getErrorMessage(err, m.common_saved()));
		} finally {
			topupSubmitting = false;
		}
	}
</script>

<Dialog bind:open title={m.billing_topup_title()}>
	<div class="space-y-4">
		<p class="text-muted-foreground text-sm">{m.billing_topup_description()}</p>

		<div class="grid grid-cols-2 gap-2">
			{#each TOPUP_PRESETS_KOPECKS as preset (preset)}
				<Button
					variant={topupAmountKopecks === preset ? 'default' : 'outline'}
					onclick={() => (topupAmountKopecks = preset)}
				>
					{formatCostMinor(preset, 'RUB', 0)}
				</Button>
			{/each}
		</div>

		<div>
			<Label for="topup-custom">{m.billing_topup_custom()} (₽)</Label>
			<Input
				id="topup-custom"
				type="number"
				min="100"
				value={Math.floor(topupAmountKopecks / 100)}
				oninput={(e) => {
					const v = parseInt((e.target as HTMLInputElement).value || '0', 10);
					topupAmountKopecks = v > 0 ? v * 100 : 0;
				}}
			/>
		</div>

		<p class="text-muted-foreground text-xs">{m.billing_topup_save_card_hint()}</p>

		<div class="flex justify-end gap-2">
			<Button variant="outline" onclick={() => (open = false)}>
				{m.billing_topup_cancel()}
			</Button>
			<Button disabled={topupSubmitting} onclick={submitTopup} data-testid="billing-topup-submit">
				{m.billing_topup_submit()}
			</Button>
		</div>
	</div>
</Dialog>
