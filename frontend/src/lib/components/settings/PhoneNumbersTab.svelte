<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import {
		deletePhoneNumber,
		getPhoneNumber,
		listAssistants,
		listPhoneNumbers,
		retryByocSip,
		rotateSipPassword,
		testPhoneNumber,
		updatePhoneNumber
	} from '$lib/api/generated';
	import type {
		PhoneNumberResponse as PhoneNumber,
		PhoneNumberUpdate,
		AssistantResponse as Assistant
	} from '$lib/api/generated';
	import { collectPaged } from '$lib/utils/paginate';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { onMount } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '$lib/components/ui/table';
	import { Switch } from '$lib/components/ui/switch';
	import { Dialog } from '$lib/components/ui/dialog';
	import {
		AlertTriangle,
		ArrowRight,
		Cable,
		KeyRound,
		Phone,
		PhoneForwarded,
		Plus,
		Radio,
		RefreshCw,
		RotateCcw
	} from 'lucide-svelte';
	import { formatDate, getErrorMessage } from '$lib/utils';
	import ByocSipDialog from './phone-numbers/ByocSipDialog.svelte';
	import ByocForwardingDialog from './phone-numbers/ByocForwardingDialog.svelte';
	import ForwardingInstructionsDialog from './phone-numbers/ForwardingInstructionsDialog.svelte';
	import PhoneStatusBadge from './phone-numbers/PhoneStatusBadge.svelte';
	import RentalDialog from './phone-numbers/RentalDialog.svelte';
	import { canRetest, diagnosticReason, isTransitioning, sourceLabel } from './phone-numbers/helpers';

	let phoneNumbers = $state<PhoneNumber[]>([]);
	let assistants = $state<Assistant[]>([]);
	let isLoadingPhoneNumbers = $state(false);
	let hasLoadedPhoneNumbers = $state(false);

	// Three add flows now. ``showAddChooser`` is the top-of-funnel dialog
	// that picks the source. Each branch opens its own componentized dialog.
	// ``forwardingInstructionsFor`` chains after a successful BYOC FWD attach
	// so the customer immediately sees the carrier dial code they need.
	let showAddChooser = $state(false);
	let showByocDialog = $state(false);
	let showByocFwdDialog = $state(false);
	let showRentalDialog = $state(false);
	let forwardingInstructionsFor = $state<PhoneNumber | null>(null);

	// Edit + delete state, unchanged shape from the prior implementation.
	let showEditPhoneNumber = $state(false);
	let editingPhoneNumber = $state<PhoneNumber | null>(null);
	let newPhoneFriendlyName = $state('');
	let newPhoneAssistantId = $state<string>('');
	let newPhoneVoiceEnabled = $state(true);
	let newPhoneSmsEnabled = $state(false);
	let isUpdatingPhoneNumber = $state(false);
	let isDeletingPhoneNumber = $state<string | null>(null);
	let showDeletePhoneConfirm = $state<string | null>(null);

	// Per-row "checking SIP" spinner. Keyed by phone id so multiple rows
	// can be tested in parallel without blocking each other in the UI.
	let testingPhoneIds = $state<Set<string>>(new Set());
	let retryingPhoneIds = $state<Set<string>>(new Set());

	// SIP password rotation dialog state.
	let showRotatePasswordFor = $state<PhoneNumber | null>(null);
	let rotatePasswordValue = $state('');
	let isRotatingPassword = $state(false);

	$effect(() => {
		if (!hasLoadedPhoneNumbers && !isLoadingPhoneNumbers) {
			loadPhoneNumbers();
		}
	});

	// Listen for live phone-status pushes — auto-revive on top-up flips
	// SUSPENDED → ACTIVE server-side, and the daily renewal cron flips
	// ACTIVE → SUSPENDED. Both push events so an open Settings tab stays
	// in sync without a manual refresh.
	onMount(() => {
		const off = liveWebSocket.on('phone_status_changed', (event) => {
			phoneNumbers = phoneNumbers.map((p) =>
				p.id === event.phone_id ? { ...p, status: event.status as PhoneNumber['status'] } : p
			);
		});
		return off;
	});

	async function loadPhoneNumbers() {
		if (isLoadingPhoneNumbers) return;
		isLoadingPhoneNumbers = true;
		try {
			const [phoneResponse, assistantsData] = await Promise.all([
				listPhoneNumbers({ throwOnError: true }),
				collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
			]);
			phoneNumbers = phoneResponse.items;
			assistants = assistantsData;
		} catch (err) {
			console.error('Failed to load phone numbers:', err);
			toast.error(m.errors_loadingdata());
		} finally {
			isLoadingPhoneNumbers = false;
			hasLoadedPhoneNumbers = true;
		}
	}

	function resetPhoneNumberForm() {
		newPhoneFriendlyName = '';
		newPhoneAssistantId = '';
		newPhoneVoiceEnabled = true;
		newPhoneSmsEnabled = false;
	}

	function handleRentalAttached(phone: PhoneNumber) {
		phoneNumbers = [phone, ...phoneNumbers];
		toast.success(m.toasts_phonenumberrented());
	}

	function handleForwardingAttached(phone: PhoneNumber) {
		phoneNumbers = [phone, ...phoneNumbers];
		// Chain straight into the carrier-dial-code instructions so the
		// customer's next step is obvious — number won't actually receive
		// calls until they configure forwarding on their carrier side.
		forwardingInstructionsFor = phone;
	}

	function handleByocAttached(phone: PhoneNumber) {
		// The backend always returns a row — its ``status`` tells us whether
		// the trunk registration succeeded. Surface the right toast based on
		// the resolved state so the customer doesn't get a misleading
		// "success" when the provider rejected the credentials.
		phoneNumbers = [phone, ...phoneNumbers];
		if (phone.status === 'active') {
			toast.success(m.toasts_sipattached());
		} else if (phone.status === 'failed') {
			toast.error(diagnosticReason(phone) ?? m.toasts_sipattachfailed_title());
		} else {
			toast.info(m.toasts_sipattached_pending());
		}
	}

	function openEditPhoneNumber(phone: PhoneNumber) {
		editingPhoneNumber = phone;
		newPhoneFriendlyName = phone.friendly_name || '';
		newPhoneAssistantId = phone.assistant_id || '';
		newPhoneVoiceEnabled = phone.capabilities?.voice ?? true;
		newPhoneSmsEnabled = phone.capabilities?.sms ?? true;
		showEditPhoneNumber = true;
	}

	async function handleUpdatePhoneNumber(e: Event) {
		e.preventDefault();
		if (!editingPhoneNumber || isUpdatingPhoneNumber) return;

		isUpdatingPhoneNumber = true;
		try {
			const data: PhoneNumberUpdate = {
				friendly_name: newPhoneFriendlyName || undefined,
				assistant_id: newPhoneAssistantId || null,
				capabilities: { voice: newPhoneVoiceEnabled, sms: newPhoneSmsEnabled }
			};
			const updated = await updatePhoneNumber({
				path: { phone_number_id: editingPhoneNumber.id },
				body: data,
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === updated.id ? updated : p));
			showEditPhoneNumber = false;
			editingPhoneNumber = null;
			resetPhoneNumberForm();
			toast.success(m.toasts_phonenumberupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdatephonenumber()));
		} finally {
			isUpdatingPhoneNumber = false;
		}
	}

	async function handleDeletePhoneNumber(phoneId: string) {
		isDeletingPhoneNumber = phoneId;
		try {
			await deletePhoneNumber({ path: { phone_number_id: phoneId }, throwOnError: true });
			phoneNumbers = phoneNumbers.filter((p) => p.id !== phoneId);
			showDeletePhoneConfirm = null;
			toast.success(m.toasts_phonenumberdeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtodeletephonenumber()));
		} finally {
			isDeletingPhoneNumber = null;
		}
	}

	async function handleTest(phone: PhoneNumber) {
		// Prevent double-click while a test is in flight for this row.
		if (testingPhoneIds.has(phone.id)) return;
		testingPhoneIds = new Set([...testingPhoneIds, phone.id]);
		try {
			const result = await testPhoneNumber({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			// Re-fetch the canonical row from the server rather than patching
			// locally. The backend persists ``last_test_at`` (server-side
			// timestamp) and the structured result; trusting that vs. our
			// optimistic copy keeps the UI honest if the backend timestamps
			// or fields drift in shape.
			const fresh = await getPhoneNumber({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? fresh : p));

			if (result.succeeded) {
				toast.success(m.settings_phonebyoc_testsucceeded());
			} else {
				toast.error(m.settings_phonebyoc_testfailed({ reason: result.reason ?? '—' }));
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			const next = new Set(testingPhoneIds);
			next.delete(phone.id);
			testingPhoneIds = next;
		}
	}

	async function handleRetry(phone: PhoneNumber) {
		if (retryingPhoneIds.has(phone.id)) return;
		retryingPhoneIds = new Set([...retryingPhoneIds, phone.id]);
		try {
			const refreshed = await retryByocSip({
				path: { phone_number_id: phone.id },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? refreshed : p));
			if (refreshed.status === 'active') {
				toast.success(m.toasts_sipretried_active());
			} else if (refreshed.status === 'failed') {
				toast.error(diagnosticReason(refreshed) ?? m.toasts_sipretried_failed());
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoattachsip()));
		} finally {
			const next = new Set(retryingPhoneIds);
			next.delete(phone.id);
			retryingPhoneIds = next;
		}
	}

	function openRotatePassword(phone: PhoneNumber) {
		showRotatePasswordFor = phone;
		rotatePasswordValue = '';
	}

	async function handleRotatePassword(e: Event) {
		e.preventDefault();
		const phone = showRotatePasswordFor;
		if (!phone || isRotatingPassword) return;

		isRotatingPassword = true;
		try {
			const refreshed = await rotateSipPassword({
				path: { phone_number_id: phone.id },
				body: { sip_password: rotatePasswordValue },
				throwOnError: true
			});
			phoneNumbers = phoneNumbers.map((p) => (p.id === phone.id ? refreshed : p));

			if (refreshed.status === 'active') {
				toast.success(m.toasts_sippasswordrotated());
				showRotatePasswordFor = null;
				rotatePasswordValue = '';
			} else if (refreshed.status === 'failed') {
				// Stay on the dialog so the customer sees the diagnostic and
				// can correct the password without re-opening.
				toast.error(diagnosticReason(refreshed) ?? m.toasts_sipattachfailed_title());
			}
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtoupdate()));
		} finally {
			isRotatingPassword = false;
		}
	}

	function getAssistantName(assistantId: string | null): string {
		if (!assistantId) return m.settings_notconfigured();
		const assistant = assistants.find((a) => a.id === assistantId);
		return assistant?.name || m.settings_unknownassistant();
	}

	function lastTestedLabel(phone: PhoneNumber): string {
		if (!phone.last_test_at) return m.settings_phonebyoc_neverTested();
		return m.settings_phonebyoc_lasttested({
			value: formatDate(phone.last_test_at, 'short')
		});
	}
</script>

<Card>
	<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
		<div class="space-y-1.5">
			<CardTitle>{m.settings_phonenumberstitle()}</CardTitle>
			<CardDescription>{m.settings_phonenumbersdesc()}</CardDescription>
		</div>
		<Button onclick={() => (showAddChooser = true)}>
			<Plus class="mr-2 h-4 w-4" />
			{m.settings_addphonenumber()}
		</Button>
	</CardHeader>
	<CardContent>
		{#if isLoadingPhoneNumbers}
			<div class="flex items-center justify-center py-12">
				<Spinner size="lg" />
			</div>
		{:else if phoneNumbers.length === 0}
			<div class="text-muted-foreground py-12 text-center">
				<Phone class="mx-auto mb-4 h-12 w-12 opacity-50" strokeWidth={1.5} />
				<p>{m.settings_nophonenumbers()}</p>
				<p class="mt-1 text-sm">{m.settings_nophonenumbersdescempty()}</p>
			</div>
		{:else}
			<!-- Card view (mobile + standard-density desktop). The table view
				 only kicks in at ``2xl`` because at narrower widths the 5
				 action buttons per SIP row plus the 256px sidebar force
				 horizontal scroll inside the content area, which reads worse
				 than the stacked card. -->
			<div class="grid gap-3 2xl:hidden">
				{#each phoneNumbers as phone (phone.id)}
					{@const reason = diagnosticReason(phone)}
					<Card>
						<CardContent class="p-4">
							<div class="flex items-start justify-between gap-3">
								<div class="min-w-0 flex-1">
									{#if phone.source === 'byoc_forwarding' && phone.marketed_number}
										<p class="truncate font-mono font-medium">{phone.marketed_number}</p>
										<p class="text-muted-foreground mt-0.5 truncate font-mono text-xs">
											{m.settings_phonefwd_via({ receiver: phone.phone_number })}
										</p>
									{:else}
										<p class="truncate font-mono font-medium">{phone.phone_number}</p>
									{/if}
									{#if phone.friendly_name}
										<p class="text-muted-foreground mt-0.5 text-sm">{phone.friendly_name}</p>
									{/if}
									<div class="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
										<span class="text-muted-foreground inline-flex items-center gap-1">
											{#if phone.source === 'byoc_sip'}
												<Cable class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
											{:else if phone.source === 'byoc_forwarding'}
												<PhoneForwarded class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
											{:else}
												<Radio class="h-3 w-3" strokeWidth={2} aria-hidden="true" />
											{/if}
											{sourceLabel(phone.source).full}
										</span>
									</div>
									{#if phone.assistant_id}
										<div class="text-muted-foreground mt-1 text-xs">
											{getAssistantName(phone.assistant_id)}
										</div>
									{/if}
								</div>
								<PhoneStatusBadge status={phone.status} />
							</div>

							{#if phone.status === 'failed' && reason}
								<div
									class="border-error/30 bg-error/5 mt-3 flex items-start gap-2 rounded-md border p-3 text-xs"
									role="alert"
								>
									<AlertTriangle class="text-error mt-0.5 h-4 w-4 shrink-0" strokeWidth={2} />
									<div class="text-foreground/80 break-words">{reason}</div>
								</div>
							{/if}

							{#if phone.source === 'byoc_sip'}
								<p class="text-muted-foreground mt-3 text-xs">{lastTestedLabel(phone)}</p>
							{/if}

							<div class="mt-3 grid grid-cols-2 gap-2 border-t pt-3">
								{#if canRetest(phone)}
									<Button
										variant="outline"
										size="sm"
										onclick={() => handleTest(phone)}
										disabled={testingPhoneIds.has(phone.id) ||
											retryingPhoneIds.has(phone.id) ||
											isTransitioning(phone.status)}
									>
										{#if testingPhoneIds.has(phone.id)}
											<Spinner size="sm" class="mr-1.5" />
											{m.settings_phonebyoc_retesting()}
										{:else}
											<RefreshCw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
											{m.settings_phonebyoc_retest()}
										{/if}
									</Button>
								{/if}
								{#if phone.source === 'byoc_sip' && phone.status === 'failed'}
									<Button
										variant="default"
										size="sm"
										onclick={() => handleRetry(phone)}
										disabled={retryingPhoneIds.has(phone.id) ||
											testingPhoneIds.has(phone.id) ||
											isTransitioning(phone.status)}
									>
										{#if retryingPhoneIds.has(phone.id)}
											<Spinner size="sm" class="mr-1.5" />
											{m.settings_phonebyoc_retrying()}
										{:else}
											<RotateCcw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
											{m.settings_phonebyoc_retry()}
										{/if}
									</Button>
								{/if}
								{#if phone.source === 'byoc_sip'}
									<Button
										variant="outline"
										size="sm"
										onclick={() => openRotatePassword(phone)}
										disabled={isTransitioning(phone.status)}
										title={m.settings_phonebyoc_rotate_password()}
										aria-label={m.settings_phonebyoc_rotate_password()}
									>
										<KeyRound class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
										{m.settings_phonebyoc_rotate_password_short()}
									</Button>
								{/if}
								<Button variant="outline" size="sm" onclick={() => openEditPhoneNumber(phone)}>
									{m.common_edit()}
								</Button>
								<Button
									variant="destructive"
									size="sm"
									onclick={() => (showDeletePhoneConfirm = phone.id)}
									disabled={isDeletingPhoneNumber === phone.id || isTransitioning(phone.status)}
								>
									{#if isDeletingPhoneNumber === phone.id}
										<Spinner size="sm" />
									{:else}
										{m.common_delete()}
									{/if}
								</Button>
							</div>
						</CardContent>
					</Card>
				{/each}
			</div>

			<!-- Wide-desktop table view -->
			<div class="hidden overflow-x-auto 2xl:block">
				<Table>
					<TableHeader>
						<TableRow>
							<TableHead>{m.settings_phonenumber()}</TableHead>
							<TableHead>{m.settings_phonenumber_source()}</TableHead>
							<TableHead>{m.settings_inboundassistant()}</TableHead>
							<TableHead>{m.common_status()}</TableHead>
							<TableHead class="text-right">{m.common_actions()}</TableHead>
						</TableRow>
					</TableHeader>
					<TableBody>
						{#each phoneNumbers as phone (phone.id)}
							{@const reason = diagnosticReason(phone)}
							<TableRow>
								<TableCell class="font-mono">
									{#if phone.source === 'byoc_forwarding' && phone.marketed_number}
										<div>{phone.marketed_number}</div>
										<div class="text-muted-foreground mt-0.5 font-mono text-xs">
											{m.settings_phonefwd_via({ receiver: phone.phone_number })}
										</div>
									{:else}
										<div>{phone.phone_number}</div>
									{/if}
									{#if phone.friendly_name}
										<div class="text-muted-foreground mt-0.5 font-sans text-xs">{phone.friendly_name}</div>
									{/if}
								</TableCell>
								<TableCell>
									<span
										class="text-muted-foreground inline-flex items-center gap-1.5 text-xs"
										title={phone.source === 'byoc_sip' ? lastTestedLabel(phone) : undefined}
									>
										{#if phone.source === 'byoc_sip'}
											<Cable class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
										{:else if phone.source === 'byoc_forwarding'}
											<PhoneForwarded class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
										{:else}
											<Radio class="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
										{/if}
										{sourceLabel(phone.source).full}
									</span>
								</TableCell>
								<TableCell>{getAssistantName(phone.assistant_id)}</TableCell>
								<TableCell>
									<div class="space-y-1.5">
										<PhoneStatusBadge status={phone.status} />
										{#if phone.status === 'failed' && reason}
											<div
												class="border-error/30 bg-error/5 flex max-w-xs items-start gap-1.5 rounded-md border p-2 text-xs"
												role="alert"
											>
												<AlertTriangle class="text-error mt-0.5 h-3.5 w-3.5 shrink-0" strokeWidth={2} />
												<span class="text-foreground/80 break-words">{reason}</span>
											</div>
										{/if}
									</div>
								</TableCell>
								<TableCell class="text-right">
									<div class="flex justify-end gap-2">
										{#if canRetest(phone)}
											<Button
												variant="outline"
												size="sm"
												onclick={() => handleTest(phone)}
												disabled={testingPhoneIds.has(phone.id) ||
													retryingPhoneIds.has(phone.id) ||
													isTransitioning(phone.status)}
											>
												{#if testingPhoneIds.has(phone.id)}
													<Spinner size="sm" class="mr-1.5" />
													{m.settings_phonebyoc_retesting()}
												{:else}
													<RefreshCw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
													{m.settings_phonebyoc_retest()}
												{/if}
											</Button>
										{/if}
										{#if phone.source === 'byoc_sip' && phone.status === 'failed'}
											<Button
												variant="default"
												size="sm"
												onclick={() => handleRetry(phone)}
												disabled={retryingPhoneIds.has(phone.id) ||
													testingPhoneIds.has(phone.id) ||
													isTransitioning(phone.status)}
											>
												{#if retryingPhoneIds.has(phone.id)}
													<Spinner size="sm" class="mr-1.5" />
													{m.settings_phonebyoc_retrying()}
												{:else}
													<RotateCcw class="mr-1.5 h-3.5 w-3.5" strokeWidth={2} />
													{m.settings_phonebyoc_retry()}
												{/if}
											</Button>
										{/if}
										{#if phone.source === 'byoc_sip'}
											<Button
												variant="outline"
												size="sm"
												onclick={() => openRotatePassword(phone)}
												disabled={isTransitioning(phone.status)}
												title={m.settings_phonebyoc_rotate_password()}
												aria-label={m.settings_phonebyoc_rotate_password()}
											>
												<KeyRound class="h-3.5 w-3.5" strokeWidth={2} />
											</Button>
										{/if}
										<Button variant="outline" size="sm" onclick={() => openEditPhoneNumber(phone)}>
											{m.common_edit()}
										</Button>
										<Button
											variant="destructive"
											size="sm"
											onclick={() => (showDeletePhoneConfirm = phone.id)}
											disabled={isDeletingPhoneNumber === phone.id || isTransitioning(phone.status)}
										>
											{#if isDeletingPhoneNumber === phone.id}
												<Spinner size="sm" />
											{:else}
												{m.common_delete()}
											{/if}
										</Button>
									</div>
								</TableCell>
							</TableRow>
						{/each}
					</TableBody>
				</Table>
			</div>
		{/if}
	</CardContent>
</Card>

<!-- Top-of-funnel chooser: 3 tiles by source. BYOC FWD is featured first
	 because it's the easiest path for the largest SMB segment (existing
	 carrier number, no PBX). BYOC SIP is for technical customers with their
	 own trunk. Rental is for customers with no telephony at all. -->
<Dialog
	open={showAddChooser}
	title={m.settings_phonenumber_chooseflow_title()}
	class="max-w-2xl"
	onOpenChange={(open) => {
		if (!open) showAddChooser = false;
	}}
>
	<!-- Order reflects realistic SMB adoption: Rental is the easy path for the
		 largest segment (no PBX, no carrier dial codes), so it leads. BYOC FWD
		 next for customers who specifically want to keep their marketed number.
		 BYOC SIP last — technical path for customers with PBX/SIP infra. -->
	<div class="grid gap-3 sm:grid-cols-3">
		<button
			type="button"
			class="border-primary/40 hover:border-primary hover:bg-primary/5 group flex flex-col items-start gap-3 rounded-lg border-2 p-4 text-left transition-all"
			onclick={() => {
				showAddChooser = false;
				showRentalDialog = true;
			}}
		>
			<div class="bg-primary/10 text-primary rounded-full p-2">
				<Radio class="h-5 w-5" strokeWidth={2} />
			</div>
			<div class="flex-1">
				<div class="flex items-center gap-1.5 font-semibold">
					{m.settings_phonenumber_addrented()}
					<ArrowRight class="h-4 w-4 transition-transform group-hover:translate-x-0.5" strokeWidth={2} />
				</div>
				<p class="text-muted-foreground mt-1 text-sm">{m.settings_phonerental_descshort()}</p>
			</div>
		</button>

		<button
			type="button"
			class="border-border hover:border-foreground/30 hover:bg-muted/30 group flex flex-col items-start gap-3 rounded-lg border-2 p-4 text-left transition-all"
			onclick={() => {
				showAddChooser = false;
				showByocFwdDialog = true;
			}}
		>
			<div class="bg-muted text-muted-foreground rounded-full p-2">
				<PhoneForwarded class="h-5 w-5" strokeWidth={2} />
			</div>
			<div class="flex-1">
				<div class="flex items-center gap-1.5 font-semibold">
					{m.settings_phonenumber_addforwarding()}
					<ArrowRight class="h-4 w-4 transition-transform group-hover:translate-x-0.5" strokeWidth={2} />
				</div>
				<p class="text-muted-foreground mt-1 text-sm">{m.settings_phonefwd_descshort()}</p>
			</div>
		</button>

		<button
			type="button"
			class="border-border hover:border-foreground/30 hover:bg-muted/30 group flex flex-col items-start gap-3 rounded-lg border-2 p-4 text-left transition-all"
			onclick={() => {
				showAddChooser = false;
				showByocDialog = true;
			}}
		>
			<div class="bg-muted text-muted-foreground rounded-full p-2">
				<Cable class="h-5 w-5" strokeWidth={2} />
			</div>
			<div class="flex-1">
				<div class="flex items-center gap-1.5 font-semibold">
					{m.settings_phonenumber_addbyoc()}
					<ArrowRight class="h-4 w-4 transition-transform group-hover:translate-x-0.5" strokeWidth={2} />
				</div>
				<p class="text-muted-foreground mt-1 text-sm">{m.settings_phonebyoc_descshort()}</p>
			</div>
		</button>
	</div>
</Dialog>

<ByocForwardingDialog
	open={showByocFwdDialog}
	{assistants}
	onAttached={handleForwardingAttached}
	onClose={() => (showByocFwdDialog = false)}
/>

<ByocSipDialog
	open={showByocDialog}
	{assistants}
	onAttached={handleByocAttached}
	onClose={() => (showByocDialog = false)}
/>

<RentalDialog
	open={showRentalDialog}
	{assistants}
	onAttached={handleRentalAttached}
	onClose={() => (showRentalDialog = false)}
/>

<ForwardingInstructionsDialog phone={forwardingInstructionsFor} onClose={() => (forwardingInstructionsFor = null)} />

<!-- Edit Phone Number Modal -->
<Dialog
	bind:open={showEditPhoneNumber}
	title={m.settings_editphonenumber()}
	onOpenChange={(open) => {
		if (!open) {
			editingPhoneNumber = null;
			resetPhoneNumberForm();
		}
	}}
>
	{#if editingPhoneNumber}
		<form onsubmit={handleUpdatePhoneNumber} class="space-y-6">
			<div class="space-y-1">
				<Label class="text-muted-foreground text-xs tracking-wide uppercase">{m.settings_phonenumber()}</Label>
				<p class="font-mono text-lg">{editingPhoneNumber.phone_number}</p>
			</div>

			<div class="space-y-4">
				<div class="space-y-2">
					<Label for="editFriendlyName">{m.settings_friendlyname()}</Label>
					<Input
						id="editFriendlyName"
						bind:value={newPhoneFriendlyName}
						placeholder={m.settings_friendlynameplaceholder()}
						disabled={isUpdatingPhoneNumber}
					/>
				</div>
				<div class="space-y-2">
					<Label for="editAssistantId">{m.settings_inboundassistant()}</Label>
					<Select
						id="editAssistantId"
						bind:value={newPhoneAssistantId}
						disabled={isUpdatingPhoneNumber}
						placeholder={m.settings_noassistant()}
						options={[
							{ value: '', label: m.settings_noassistant() },
							...assistants.map((a) => ({ value: a.id, label: a.name }))
						]}
					/>
					<p class="text-muted-foreground text-xs">{m.settings_inboundassistanthint()}</p>
				</div>
			</div>

			<div class="border-t pt-4">
				<Label class="text-muted-foreground mb-3 block text-xs tracking-wide uppercase">
					{m.settings_capabilities()}
				</Label>
				<div class="space-y-3">
					<div class="flex items-center justify-between">
						<div>
							<span class="text-sm font-medium">{m.settings_voicecalls()}</span>
							<p class="text-muted-foreground text-xs">{m.settings_voicecallshint()}</p>
						</div>
						<Switch bind:checked={newPhoneVoiceEnabled} disabled={isUpdatingPhoneNumber} />
					</div>
					<div class="flex items-center justify-between">
						<div>
							<span class="text-sm font-medium">{m.settings_smsmessages()}</span>
							<p class="text-muted-foreground text-xs">{m.settings_smsmessageshint()}</p>
						</div>
						<Switch bind:checked={newPhoneSmsEnabled} disabled={isUpdatingPhoneNumber} />
					</div>
				</div>
			</div>

			<div class="flex justify-end gap-2 border-t pt-4">
				<Button
					variant="outline"
					type="button"
					onclick={() => {
						showEditPhoneNumber = false;
						editingPhoneNumber = null;
						resetPhoneNumberForm();
					}}
					disabled={isUpdatingPhoneNumber}
				>
					{m.common_cancel()}
				</Button>
				<Button type="submit" disabled={isUpdatingPhoneNumber}>
					{#if isUpdatingPhoneNumber}
						<Spinner size="sm" class="mr-2" />
					{/if}
					{m.common_save()}
				</Button>
			</div>
		</form>
	{/if}
</Dialog>

<!-- Rotate SIP Password Modal -->
<Dialog
	open={showRotatePasswordFor !== null}
	title={m.settings_phonebyoc_rotate_password()}
	onOpenChange={(open) => {
		if (!open && !isRotatingPassword) {
			showRotatePasswordFor = null;
			rotatePasswordValue = '';
		}
	}}
>
	{#if showRotatePasswordFor}
		<form onsubmit={handleRotatePassword} class="space-y-4">
			<div class="space-y-1">
				<Label class="text-muted-foreground text-xs tracking-wide uppercase">
					{m.settings_phonenumber()}
				</Label>
				<p class="font-mono text-sm">{showRotatePasswordFor.phone_number}</p>
			</div>

			<div class="space-y-2">
				<Label for="rotateSipPassword">{m.settings_phonebyoc_rotate_password_newvalue()}</Label>
				<Input
					id="rotateSipPassword"
					type="password"
					autocomplete="new-password"
					bind:value={rotatePasswordValue}
					placeholder={m.settings_phonebyoc_passwordplaceholder()}
					disabled={isRotatingPassword}
				/>
				<p class="text-muted-foreground text-xs">{m.settings_phonebyoc_rotate_password_hint()}</p>
			</div>

			<div class="flex justify-end gap-2 border-t pt-4">
				<Button
					variant="outline"
					type="button"
					onclick={() => {
						showRotatePasswordFor = null;
						rotatePasswordValue = '';
					}}
					disabled={isRotatingPassword}
				>
					{m.common_cancel()}
				</Button>
				<Button type="submit" disabled={isRotatingPassword}>
					{#if isRotatingPassword}
						<Spinner size="sm" class="mr-2" />
						{m.settings_phonebyoc_rotating_password()}
					{:else}
						{m.common_save()}
					{/if}
				</Button>
			</div>
		</form>
	{/if}
</Dialog>

<!-- Delete Phone Number Confirmation Modal -->
<Dialog
	open={showDeletePhoneConfirm !== null}
	title={m.settings_deletephonenumber()}
	onOpenChange={(open) => {
		if (!open) showDeletePhoneConfirm = null;
	}}
>
	<p class="text-muted-foreground mb-6">{m.settings_deletephonenumberconfirm()}</p>
	<div class="flex justify-end gap-2">
		<Button variant="outline" onclick={() => (showDeletePhoneConfirm = null)}>
			{m.common_cancel()}
		</Button>
		<Button
			variant="destructive"
			onclick={() => showDeletePhoneConfirm && handleDeletePhoneNumber(showDeletePhoneConfirm)}
			disabled={isDeletingPhoneNumber !== null}
		>
			{#if isDeletingPhoneNumber}
				<Spinner size="sm" class="mr-2" />
			{/if}
			{m.common_confirm()}
		</Button>
	</div>
</Dialog>
