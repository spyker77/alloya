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

	const pushHint = $derived(
		!push.state.configured
			? m.settings_push_notconfigured()
			: push.current === 'unsupported'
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
			<div class="bg-muted/20 divide-y rounded-xl">
				{#each catalog as entry (entry.kind)}
					{@const comingSoon = isChannelComingSoon(entry.kind)}
					{@const status = effectiveStatus(entry.kind)}
					{@const Icon = iconFor(entry.kind)}
					{@const destination = destinationFor(entry)}
					{@const enrollment = enrollments[entry.kind]}
					{@const isBusy = busyKind === entry.kind}
					<div class={comingSoon ? 'p-4 opacity-60' : 'p-4'} aria-disabled={comingSoon || undefined}>
						<div class="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
							<div class="flex min-w-0 items-start gap-3">
								<div
									class={comingSoon
										? 'bg-muted text-muted-foreground flex h-9 w-9 shrink-0 items-center justify-center rounded-full grayscale'
										: 'bg-muted text-muted-foreground flex h-9 w-9 shrink-0 items-center justify-center rounded-full'}
								>
									<Icon class="h-4 w-4" />
								</div>
								<div class="min-w-0 space-y-1">
									<div class="flex flex-wrap items-center gap-2">
										<span class="text-sm font-medium">{translateKey(entry.name_i18n_key)}</span>
										{#if comingSoon}
											<Badge variant="secondary">{m.integrations_comingsoon()}</Badge>
										{:else}
											<Badge variant={statusVariant(status)}>{statusLabel(status)}</Badge>
										{/if}
									</div>
									<p class="text-muted-foreground text-xs">{translateKey(entry.description_i18n_key)}</p>
									{#if destination && !comingSoon}
										<p class="text-muted-foreground truncate font-mono text-xs">{destination}</p>
									{/if}
								</div>
							</div>

							<div class="flex shrink-0 items-center gap-2">
								{#if !comingSoon && entry.enrollment !== NotificationEnrollment.NONE}
									{#if entry.enrollment === NotificationEnrollment.BROWSER}
										{#if push.current === 'on'}
											<Button variant="outline" size="sm" onclick={() => push.disableHere()} disabled={push.state.busy}>
												{#if push.state.busy}<Spinner size="sm" class="mr-2" />{/if}
												{m.settings_push_disable_here()}
											</Button>
										{:else if push.current === 'off'}
											<Button size="sm" onclick={() => push.enable()} disabled={push.state.busy}>
												{#if push.state.busy}<Spinner size="sm" class="mr-2" />{/if}
												{m.settings_push_enable()}
											</Button>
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
											<Button size="sm" onclick={() => handleEnroll(entry.kind)} disabled={busyKind !== null}>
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
										<Button size="sm" onclick={() => handleEnroll(entry.kind)} disabled={busyKind !== null}>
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
						{#if (entry.enrollment === NotificationEnrollment.BROWSER && (pushHint || push.state.devices.length > 0)) || (!comingSoon && status === NotificationChannelStatus.PENDING && enrollment)}
							<div class="mt-3 space-y-3 sm:pl-12">
								{#if entry.enrollment === NotificationEnrollment.BROWSER && pushHint}
									<div class="bg-muted/50 space-y-3 rounded-xl p-3">
										{#if push.current === 'ios-install'}
											<p class="text-xs font-medium">{m.settings_push_ios_title()}</p>
											<ol class="text-muted-foreground list-decimal space-y-1.5 pl-4 text-xs">
												<li>{m.settings_push_ios_step1()}</li>
												<li>{m.settings_push_ios_step2()}</li>
											</ol>
										{:else}
											<p class="text-muted-foreground text-xs">{pushHint}</p>
										{/if}
									</div>
								{/if}
								{#if entry.enrollment === NotificationEnrollment.BROWSER && push.state.devices.length > 0}
									<ul class="space-y-1.5">
										{#each push.state.devices as device (device.id)}
											{@const parts = deviceParts(device.user_agent)}
											<li class="flex items-center justify-between gap-2 text-xs">
												<span class="min-w-0">
													<span class="block truncate">
														{parts.browser && parts.platform
															? m.settings_push_device_on({ browser: parts.browser, platform: parts.platform })
															: (parts.browser ?? parts.platform ?? m.settings_push_device_unknown())}
													</span>
													<span class="text-muted-foreground block">
														{#if device.endpoint === push.state.endpoint}
															{m.settings_push_this_device()}
														{:else if device.last_used_at}
															{m.settings_push_device_lastused({ date: formatDateShort(device.last_used_at, true) })}
														{:else}
															{m.settings_push_device_added({ date: formatDateShort(device.created_at, true) })}
														{/if}
													</span>
												</span>
												{#if device.endpoint !== push.state.endpoint}
													<Button
														variant="ghost"
														size="sm"
														onclick={() => push.removeDevice(device.endpoint)}
														disabled={push.state.busy}
													>
														{m.settings_push_remove_device()}
													</Button>
												{/if}
											</li>
										{/each}
									</ul>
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
