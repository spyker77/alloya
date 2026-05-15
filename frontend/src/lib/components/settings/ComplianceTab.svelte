<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { eraseDataByPhone, exportDataByPhone } from '$lib/api/generated';
	import type {
		ExportResponse as ComplianceExportResponse,
		ErasureResponse as ComplianceErasureResponse
	} from '$lib/api/generated';
	import { cn, downloadBlob, formatDateISO, getErrorMessage, isValidE164 } from '$lib/utils';
	import { createResource } from '$lib/utils/resource.svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { PhoneInput } from '$lib/components/ui/phone-input';
	import { Label } from '$lib/components/ui/label';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Alert } from '$lib/components/ui/alert';
	import { Download, Trash2 } from 'lucide-svelte';

	let phoneNumber = $state('');
	let phoneError = $state('');
	let exportResult = $state<ComplianceExportResponse | null>(null);
	let erasureResult = $state<ComplianceErasureResponse | null>(null);
	let showEraseDialog = $state(false);
	let eraseConfirmPhone = $state('');

	function validatePhone(): boolean {
		phoneError = '';
		if (!phoneNumber.trim()) return false;
		if (!isValidE164(phoneNumber.trim())) {
			phoneError = m.calls_form_phonenumberinvalid();
			return false;
		}
		return true;
	}

	const exportAction = createResource(
		async () => {
			const result = await exportDataByPhone({ query: { phone_number: phoneNumber.trim() }, throwOnError: true });
			exportResult = result;
			if (result.total_calls === 0) {
				toast.info(m.settings_compliance_nodatafound());
			} else {
				const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json' });
				downloadBlob(blob, `data-export-${phoneNumber.trim().replace(/\+/g, '')}-${formatDateISO(new Date())}.json`);
				toast.success(m.settings_compliance_exportcomplete({ count: result.total_calls }));
			}
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_exporterror()) }
	);

	const searchAction = createResource(
		async () => {
			exportResult = null;
			erasureResult = null;
			const result = await exportDataByPhone({ query: { phone_number: phoneNumber.trim() }, throwOnError: true });
			exportResult = result;
			if (result.total_calls === 0) {
				toast.info(m.settings_compliance_nodatafound());
			}
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_searcherror()) }
	);

	const eraseAction = createResource(
		async () => {
			const result = await eraseDataByPhone({ body: { phone_number: phoneNumber.trim() }, throwOnError: true });
			erasureResult = result;
			showEraseDialog = false;
			toast.success(m.settings_compliance_erasecomplete({ count: result.calls_deleted }));
		},
		{ onError: (err) => getErrorMessage(err, m.settings_compliance_eraseerror()) }
	);

	const surfaceErr = (msg: string) => {
		if (msg) toast.error(msg);
	};
	$effect(() => surfaceErr(exportAction.error));
	$effect(() => surfaceErr(searchAction.error));
	$effect(() => surfaceErr(eraseAction.error));

	async function handleExport() {
		if (!validatePhone()) return;
		exportResult = null;
		await exportAction.run();
	}

	function handleEraseRequest() {
		if (!validatePhone()) return;
		eraseConfirmPhone = '';
		showEraseDialog = true;
	}

	async function confirmErase() {
		if (eraseConfirmPhone !== phoneNumber.trim()) return;
		erasureResult = null;
		await eraseAction.run();
	}

	async function handleSearch() {
		if (!validatePhone()) return;
		await searchAction.run();
	}
</script>

<div class="space-y-6">
	<!-- Header Card -->
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_compliance_title()}</CardTitle>
			<CardDescription>{m.settings_compliance_description()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="space-y-4">
				<div class="space-y-2">
					<Label for="compliancePhone">{m.settings_compliance_phonelabel()}</Label>
					<div class="flex gap-2">
						<PhoneInput
							id="compliancePhone"
							placeholder={m.common_phone_placeholder()}
							bind:value={phoneNumber}
							oninput={() => (phoneError = '')}
							wrapperClass="flex-1"
							class={cn(phoneError && 'border-destructive')}
							aria-describedby={phoneError ? 'phone-error' : undefined}
						/>
						<Button variant="outline" onclick={handleSearch} disabled={searchAction.isLoading || !phoneNumber.trim()}>
							{#if searchAction.isLoading}
								<Spinner size="sm" class="mr-2" />
							{/if}
							{m.settings_compliance_search()}
						</Button>
					</div>
					{#if phoneError}
						<p id="phone-error" class="text-destructive text-xs">{phoneError}</p>
					{:else}
						<p class="text-muted-foreground text-xs">{m.settings_compliance_phonehelp()}</p>
					{/if}
				</div>

				{#if exportResult}
					<Alert variant="neutral">
						<div class="text-sm font-medium">
							{m.settings_compliance_searchresult({
								count: exportResult.total_calls,
								phone: exportResult.phone_number
							})}
						</div>
					</Alert>
				{/if}
			</div>
		</CardContent>
	</Card>

	<!-- Actions Card -->
	<Card>
		<CardHeader>
			<CardTitle>{m.settings_compliance_actions()}</CardTitle>
			<CardDescription>{m.settings_compliance_actionsdesc()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 sm:grid-cols-2">
				<!-- Export -->
				<div class="bg-muted/30 space-y-3 rounded-xl p-4">
					<div class="flex items-center gap-2">
						<Download class="text-primary h-5 w-5" />
						<h4 class="font-medium">{m.settings_compliance_exporttitle()}</h4>
					</div>
					<p class="text-muted-foreground text-sm">{m.settings_compliance_exportdesc()}</p>
					<Button
						variant="outline"
						onclick={handleExport}
						disabled={exportAction.isLoading || !phoneNumber.trim()}
						class="w-full"
					>
						{#if exportAction.isLoading}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.settings_compliance_exportbutton()}
					</Button>
				</div>

				<!-- Erase -->
				<div class="bg-error-muted/40 space-y-3 rounded-xl p-4">
					<div class="flex items-center gap-2">
						<Trash2 class="text-error h-5 w-5" />
						<h4 class="font-medium">{m.settings_compliance_erasetitle()}</h4>
					</div>
					<p class="text-muted-foreground text-sm">{m.settings_compliance_erasedesc()}</p>
					<Button
						variant="destructive"
						onclick={handleEraseRequest}
						disabled={eraseAction.isLoading || !phoneNumber.trim()}
						class="w-full"
					>
						{#if eraseAction.isLoading}
							<Spinner size="sm" class="mr-2" />
						{/if}
						{m.settings_compliance_erasebutton()}
					</Button>
				</div>
			</div>

			{#if erasureResult}
				<div class="mt-4">
					<Alert variant="success">
						<div class="text-sm font-medium">{m.settings_compliance_eraseresult()}</div>
						<ul class="text-success-700/80 mt-2 space-y-1 text-sm">
							<li>{m.settings_compliance_callsdeleted({ count: erasureResult.calls_deleted })}</li>
							<li>{m.settings_compliance_recordingsdeleted({ count: erasureResult.recordings_deleted })}</li>
							<li>{m.settings_compliance_campaignsscrubbed({ count: erasureResult.campaigns_scrubbed })}</li>
						</ul>
					</Alert>
				</div>
			{/if}
		</CardContent>
	</Card>
</div>

<!-- Erase Confirmation Dialog -->
<Dialog
	open={showEraseDialog}
	title={m.settings_compliance_eraseconfirmtitle()}
	onOpenChange={(open) => {
		if (!open) showEraseDialog = false;
	}}
>
	<p class="text-muted-foreground text-sm">{m.settings_compliance_eraseconfirmdesc({ phone: phoneNumber })}</p>
	<div class="mt-4 space-y-2">
		<Label for="eraseConfirm">{m.settings_compliance_eraseconfirmlabel({ phone: phoneNumber })}</Label>
		<Input id="eraseConfirm" bind:value={eraseConfirmPhone} placeholder={phoneNumber} />
	</div>
	{#snippet footer()}
		<div class="flex justify-end gap-3">
			<Button variant="outline" onclick={() => (showEraseDialog = false)}>
				{m.common_cancel()}
			</Button>
			<Button
				variant="destructive"
				onclick={confirmErase}
				disabled={eraseConfirmPhone !== phoneNumber.trim() || eraseAction.isLoading}
			>
				{#if eraseAction.isLoading}
					<Spinner size="sm" class="mr-2" />
				{/if}
				{m.settings_compliance_confirmerase()}
			</Button>
		</div>
	{/snippet}
</Dialog>
