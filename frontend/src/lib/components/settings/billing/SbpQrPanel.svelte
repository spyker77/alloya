<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Button } from '$lib/components/ui/button';
	import { Smartphone } from 'lucide-svelte';
	import { formatCostMajor, minorToMajor } from '$lib/utils';
	import { CopyButton } from '$lib/components/ui/copy-button';
	import { REGION } from '$lib/region';

	interface Props {
		amount: number;
		qrId: string;
		deeplink: string;
		qrDataUrl: string;
		instructions: string;
		onClose: () => void;
	}

	let { amount, qrId, deeplink, qrDataUrl, instructions, onClose }: Props = $props();
</script>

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
				{formatCostMajor(minorToMajor(amount), REGION.DEFAULT_CURRENCY, 0)}
			</div>
			<div class="text-muted-foreground text-xs tabular-nums">
				{m.settings_sbp_qr_id_label()}: {qrId.slice(0, 13)}…
			</div>
		</div>
	</div>

	<div class="bg-muted/30 space-y-2 rounded-lg p-3 text-sm">
		<div class="flex items-start gap-2">
			<Smartphone class="text-primary mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
			<div class="text-foreground">{instructions}</div>
		</div>
	</div>

	<div class="flex flex-wrap items-center justify-between gap-2">
		<CopyButton text={deeplink} label={m.settings_sbp_copy_link()} />
		<Button onclick={onClose}>{m.common_close()}</Button>
	</div>
</div>
