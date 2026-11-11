<script lang="ts">
	import { onDestroy } from 'svelte';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import { NotificationChannelKind, NotificationChannelStatus, NotificationEnrollment } from '#lib/constants.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { translateKey } from '#lib/i18n/lookups-dashboard.js';
	import { formatDateShort } from '#lib/utils/index.js';
	import { disableChannel, listChannelCatalog, listMyBindings, startEnrollment } from '#lib/api/generated/index.js';
	import type {
		NotificationBindingResponse as NotificationBinding,
		NotificationChannelCatalogEntry,
		EnrollmentStartResponse as NotificationEnrollmentStartResponse
	} from '#lib/api/generated/index.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { isChannelComingSoon } from '#lib/data/notification-channel-status.js';
	import { toast } from 'svelte-sonner';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { DisclosureButton } from '#lib/components/ui/disclosure-button/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { SkeletonRows } from '#lib/components/ui/skeleton/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Badge, type BadgeVariant } from '#lib/components/ui/badge/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import { Mail, Send, MessageCircle, ExternalLink, BellRing } from '@lucide/svelte';
	import { push } from '#lib/stores/push.svelte.js';
	import { deviceParts } from '#lib/push/platform.js';

	const initialLoad = createResource(
		async (signal) => {
			void push.loadForSettings();
			const [catalogRes, bindingsRes] = await Promise.all([
				listChannelCatalog({ throwOnError: true, signal }),
				listMyBindings({ throwOnError: true, signal })
			]);
			if (signal.aborted) return;
			catalog = catalogRes.items;
			bindings = bindingsRes.items;
		},
		{ immediate: true, onError: () => m.settings_notifications_load_failed(), toast: true }
	);

	let catalog = $state<NotificationChannelCatalogEntry[]>([]);
	let bindings = $state<NotificationBinding[]>([]);
	let busyKind = $state<NotificationChannelKind | null>(null);
	let enrollments = $state<Record<string, NotificationEnrollmentStartResponse>>({});
	let disposed = false;
	let showDevices = $state(false);
	const otherDevices = $derived(push.state.devices.filter((device) => device.endpoint !== push.state.endpoint));

	const pushHint = $derived(
		push.current === 'unsupported'
			? m.settings_push_unsupported()
			: push.current === 'blocked'
				? m.settings_push_blocked()
				: push.current === 'ios-install'
					? m.settings_push_ios_title()
					: ''
	);

	const KIND_DISPLAY: Record<NotificationChannelKind, string> = {
		email: 'Email',
		telegram: 'Telegram',
		max: 'MAX',
		push: m.notifications_channel_push_name()
	};

	const refreshLoad = createResource(
		async (signal) => {
			const res = await listMyBindings({ throwOnError: true, signal });
			if (signal.aborted) return;
			bindings = res.items;
			for (const b of res.items) {
				if (b.status !== NotificationChannelStatus.PENDING && enrollments[b.kind]) {
					delete enrollments[b.kind];
					enrollments = { ...enrollments };
				}
			}
		},
		{ onError: () => m.settings_notifications_check_failed() }
	);

	async function refreshBindings(): Promise<void> {
		if (disposed || busyKind !== null || refreshLoad.isLoading) return;
		await refreshLoad.run();
	}

	async function refreshAfterPush(): Promise<void> {
		if (!disposed) await refreshLoad.run();
	}

	onDestroy(() => {
		disposed = true;
		initialLoad.reset();
		refreshLoad.reset();
	});

	$effect(() => {
		const hasPending = catalog.some((entry) => effectiveStatus(entry.kind) === NotificationChannelStatus.PENDING);
		if (!hasPending) return;
		const refreshVisible = () => {
			if (document.visibilityState !== 'hidden') void refreshBindings();
		};
		const id = setInterval(refreshVisible, 5000);
		window.addEventListener('focus', refreshVisible);
		window.addEventListener('online', refreshVisible);
		document.addEventListener('visibilitychange', refreshVisible);
		return () => {
			clearInterval(id);
			window.removeEventListener('focus', refreshVisible);
			window.removeEventListener('online', refreshVisible);
			document.removeEventListener('visibilitychange', refreshVisible);
		};
	});

	function bindingFor(kind: NotificationChannelKind): NotificationBinding | undefined {
		return bindings.find((b) => b.kind === kind);
	}

	function effectiveStatus(kind: NotificationChannelKind): NotificationChannelStatus {
		if (enrollments[kind]) return NotificationChannelStatus.PENDING;
		const binding = bindingFor(kind);
		if (binding) return binding.status;
		if (kind === NotificationChannelKind.EMAIL) return 'active';
		return 'disabled';
	}

	function statusVariant(status: NotificationChannelStatus): BadgeVariant {
		switch (status) {
			case NotificationChannelStatus.ACTIVE:
				return 'success';
			case NotificationChannelStatus.PENDING:
				return 'warning';
			case NotificationChannelStatus.EXPIRED:
				return 'secondary';
			case NotificationChannelStatus.ERROR:
				return 'destructive';
			default:
				return 'secondary';
		}
	}

	function statusLabel(status: NotificationChannelStatus): string {
		switch (status) {
			case NotificationChannelStatus.ACTIVE:
				return m.settings_notifications_status_active();
			case NotificationChannelStatus.PENDING:
				return m.settings_notifications_status_pending();
			case NotificationChannelStatus.EXPIRED:
				return m.settings_notifications_status_expired();
			case NotificationChannelStatus.ERROR:
				return m.settings_notifications_status_error();
			default:
				return m.settings_notifications_status_disabled();
		}
	}

	function iconFor(kind: NotificationChannelKind) {
		if (kind === NotificationChannelKind.PUSH) return BellRing;
		switch (kind) {
			case NotificationChannelKind.TELEGRAM:
				return Send;
			case NotificationChannelKind.MAX:
				return MessageCircle;
			default:
				return Mail;
		}
	}

	function destinationFor(entry: NotificationChannelCatalogEntry): string | null {
		if (entry.enrollment === NotificationEnrollment.BROWSER) return null;
		const b = bindingFor(entry.kind);
		if (b?.destination) return b.destination;
		if (entry.kind === NotificationChannelKind.EMAIL) {
			return auth.state.user?.email ?? null;
		}
		return null;
	}

	async function togglePush(enabled: boolean) {
		try {
			if (enabled) await push.enable();
			else if (push.state.endpoint) await push.removeDevice(push.state.endpoint);
			await refreshAfterPush();
		} catch {
			toast.error(enabled ? m.settings_notifications_enroll_failed() : m.settings_notifications_disable_failed());
		}
	}

	async function handleEnroll(kind: NotificationChannelKind) {
		if (disposed || busyKind !== null) return;
		busyKind = kind;
		refreshLoad.reset();
		try {
			const result = await startEnrollment({ path: { kind }, throwOnError: true });
			enrollments = { ...enrollments, [kind]: result };
		} catch (err) {
			console.error('Failed to start enrollment:', err);
			toast.error(m.settings_notifications_enroll_failed());
		} finally {
			busyKind = null;
			await refreshBindings();
		}
	}

	async function handleDisable(kind: NotificationChannelKind) {
		if (disposed || busyKind !== null) return;
		busyKind = kind;
		refreshLoad.reset();
		try {
			await disableChannel({ path: { kind }, throwOnError: true });
			delete enrollments[kind];
			enrollments = { ...enrollments };
			toast.success(m.settings_notifications_disabled_toast());
		} catch (err) {
			console.error('Failed to disable channel:', err);
			toast.error(m.settings_notifications_disable_failed());
		} finally {
			busyKind = null;
			await refreshBindings();
		}
	}
</script>

<Card>
	<CardHeader>
		<CardTitle>{m.settings_notifications_title()}</CardTitle>
		<CardDescription>{m.settings_notifications_description()}</CardDescription>
	</CardHeader>
	<CardContent>
		{#if initialLoad.isLoading}
			<SkeletonRows flat />
		{:else if initialLoad.error}
			<LoadError onRetry={() => initialLoad.run()} />
		{:else if catalog.length === 0}
			<div class="text-muted-foreground bg-muted/30 rounded-xl p-6 text-center text-sm">
				{m.settings_notifications_load_failed()}
			</div>
		{:else}
			<div class="divide-y">
				{#each catalog as entry (entry.kind)}
					{@const comingSoon = isChannelComingSoon(entry.kind)}
					{@const status = effectiveStatus(entry.kind)}
					{@const Icon = iconFor(entry.kind)}
					{@const destination = destinationFor(entry)}
					{@const enrollment = enrollments[entry.kind]}
					{@const isBusy = busyKind === entry.kind}
					<div class="py-3.5 first:pt-0 last:pb-0">
						<div class="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2">
							<span
								class="bg-muted text-muted-foreground flex size-9 items-center justify-center rounded-full"
								aria-hidden="true"
							>
								<Icon class="size-4" />
							</span>
							<div class="min-w-0 space-y-0.5">
								<p class="text-sm font-medium">{translateKey(entry.name_i18n_key)}</p>
								{#if destination && !comingSoon}
									<p class="text-muted-foreground text-xs break-all">{destination}</p>
								{:else if entry.enrollment === NotificationEnrollment.BROWSER && (push.current === 'on' || push.current === 'off')}
									<p class="text-muted-foreground text-xs">{m.settings_push_device_scope()}</p>
								{/if}
								{#if !comingSoon && status !== NotificationChannelStatus.DISABLED && entry.enrollment !== NotificationEnrollment.NONE}
									{#if entry.enrollment !== NotificationEnrollment.BROWSER || status !== NotificationChannelStatus.ACTIVE}
										<Badge variant={statusVariant(status)}>{statusLabel(status)}</Badge>
									{:else if pushHint && otherDevices.length === 0}
										<p class="text-muted-foreground text-xs">{m.settings_push_other_active()}</p>
									{/if}
								{/if}
							</div>
							<div
								class={status === NotificationChannelStatus.PENDING
									? 'col-span-2 col-start-2 flex flex-wrap items-center gap-2 sm:col-span-1 sm:col-start-3'
									: 'flex items-center justify-end gap-2'}
							>
								{#if comingSoon}
									<Badge variant="secondary">{m.integrations_comingsoon()}</Badge>
								{:else if entry.enrollment !== NotificationEnrollment.NONE}
									{#if entry.enrollment === NotificationEnrollment.BROWSER}
										{#if push.current === 'on' || push.current === 'off'}
											<Switch
												bind:checked={() => push.current === 'on', togglePush}
												aria-label={m.settings_push_switch()}
												disabled={push.state.busy}
											/>
										{:else if push.state.installPrompt}
											<Button variant="outline" size="sm" onclick={() => push.install()}>
												{m.settings_push_install()}
											</Button>
										{/if}
									{:else if status === NotificationChannelStatus.ACTIVE}
										<Button
											variant="outline"
											size="sm"
											onclick={() => handleDisable(entry.kind)}
											disabled={busyKind !== null}
										>
											{#if isBusy}
												<Spinner size="sm" class="mr-2" />
											{/if}
											{m.settings_notifications_disable()}
										</Button>
									{:else if status === NotificationChannelStatus.PENDING}
										{#if !enrollment}
											<Button
												variant="outline"
												size="sm"
												onclick={() => handleEnroll(entry.kind)}
												disabled={busyKind !== null}
											>
												{#if isBusy}<Spinner size="sm" class="mr-2" />{/if}
												{m.settings_notifications_continue()}
											</Button>
										{/if}
										<Button
											variant="outline"
											size="sm"
											onclick={() => handleDisable(entry.kind)}
											disabled={busyKind !== null}
										>
											{m.common_cancel()}
										</Button>
									{:else}
										<Button
											variant="outline"
											size="sm"
											onclick={() => handleEnroll(entry.kind)}
											disabled={busyKind !== null}
										>
											{#if isBusy}
												<Spinner size="sm" class="mr-2" />
											{/if}
											{status === NotificationChannelStatus.EXPIRED
												? m.settings_notifications_reconnect()
												: m.settings_notifications_enroll()}
										</Button>
									{/if}
								{/if}
							</div>
						</div>
						{#if (entry.enrollment === NotificationEnrollment.BROWSER && (pushHint || otherDevices.length > 0)) || (!comingSoon && status === NotificationChannelStatus.PENDING && enrollment)}
							<div class="mt-2 space-y-2 pl-12">
								{#if entry.enrollment === NotificationEnrollment.BROWSER && pushHint}
									<p class="text-muted-foreground text-xs leading-relaxed">{pushHint}</p>
								{/if}
								{#if entry.enrollment === NotificationEnrollment.BROWSER && otherDevices.length > 0}
									<DisclosureButton
										label={m.settings_push_other_devices({ count: otherDevices.length })}
										expanded={showDevices}
										onclick={() => (showDevices = !showDevices)}
										class="tracking-normal normal-case"
									/>
									{#if showDevices}
										<ul class="space-y-1.5">
											{#each otherDevices as device (device.id)}
												{@const parts = deviceParts(device.user_agent)}
												<li class="flex items-center justify-between gap-2 text-xs">
													<span class="min-w-0">
														<span class="block truncate">
															{parts.browser && parts.platform
																? m.settings_push_device_on({ browser: parts.browser, platform: parts.platform })
																: (parts.browser ?? parts.platform ?? m.settings_push_device_unknown())}
														</span>
														<span class="text-muted-foreground block">
															{#if device.last_used_at}
																{m.settings_push_device_lastused({ date: formatDateShort(device.last_used_at, true) })}
															{:else}
																{m.settings_push_device_added({ date: formatDateShort(device.created_at, true) })}
															{/if}
														</span>
													</span>
													<Button
														variant="ghost"
														size="sm"
														onclick={() =>
															push
																.removeDevice(device.endpoint)
																.then(refreshAfterPush)
																.catch(() => toast.error(m.settings_notifications_disable_failed()))}
														disabled={push.state.busy}
													>
														{m.settings_push_remove_device()}
													</Button>
												</li>
											{/each}
										</ul>
									{/if}
								{/if}
								{#if !comingSoon && status === NotificationChannelStatus.PENDING && enrollment}
									<div class="bg-muted/50 space-y-2 rounded-xl p-3">
										<p class="text-xs">
											{m.settings_notifications_pending_instructions({ kind: KIND_DISPLAY[entry.kind] })}
										</p>
										<a
											href={enrollment.deep_link}
											target="_blank"
											rel="noopener noreferrer"
											class="text-primary hover:text-primary/80 inline-flex items-center gap-1.5 text-xs font-medium"
										>
											<ExternalLink class="h-3 w-3" />
											{m.settings_notifications_open_bot()}
										</a>
									</div>
								{/if}
							</div>
						{/if}
					</div>
				{/each}
			</div>
			{#if refreshLoad.error}
				<LoadError message={refreshLoad.error} onRetry={refreshBindings} />
			{/if}
		{/if}
	</CardContent>
</Card>
