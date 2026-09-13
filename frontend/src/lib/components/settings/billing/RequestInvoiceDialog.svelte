<script lang="ts">
	import { ActionGroup } from '$lib/components/ui/action-group';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { requestInvoice } from '$lib/api/generated';
	import type { LegalEntityProfileResponse } from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Spinner } from '$lib/components/ui/spinner';
	import { getErrorMessage } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import PlanPickerList from './PlanPickerList.svelte';

	interface Props {
		open: boolean;
		onIssued: (profile: LegalEntityProfileResponse) => void;
	}

	let { open = $bindable(), onIssued }: Props = $props();

	let selectedPlanId = $state<string | null>(null);

	function resetState() {
		selectedPlanId = null;
	}

	function close() {
		resetState();
		open = false;
	}

	const invoiceRequest = createResource(
		async () => {
			const profile = await requestInvoice({
				body: { plan_id: selectedPlanId },
				throwOnError: true
			});
			onIssued(profile);
			toast.success(m.settings_legal_invoice_request_success());
			close();
		},
		{
			onError: (err) => {
				const message = getErrorMessage(err, m.settings_legal_invoice_request_failed());
				toast.error(message);
				return message;
			}
		}
	);

	function submit() {
		if (!selectedPlanId) return;
		void invoiceRequest.run();
	}
</script>

<Dialog
	bind:open
	title={m.settings_legal_request_invoice()}
	onOpenChange={(o) => {
		if (!o) resetState();
	}}
>
	<div class="space-y-5">
		<p class="text-muted-foreground text-sm">
			{m.settings_legal_invoice_select_plan_description()}
		</p>

		<PlanPickerList {open} bind:selectedPlanId />

		<ActionGroup layout="stack" class="sm:justify-end">
			<Button onclick={submit} disabled={!selectedPlanId || invoiceRequest.isLoading}>
				{#if invoiceRequest.isLoading}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{m.settings_legal_invoice_request_submit()}
			</Button>
			<Button variant="outline" onclick={close} disabled={invoiceRequest.isLoading}>
				{m.common_cancel()}
			</Button>
		</ActionGroup>
	</div>
</Dialog>
