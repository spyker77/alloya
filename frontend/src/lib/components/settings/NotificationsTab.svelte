<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { translateKey } from '$lib/i18n/lookups-dashboard';
	import { disableChannel, listChannelCatalog, listMyBindings, startEnrollment } from '$lib/api/generated';
	import type {
		NotificationBindingResponse as NotificationBinding,
		NotificationChannelCatalogEntry,
		NotificationChannelKindEnum as NotificationChannelKind,
		NotificationChannelStatusEnum as NotificationChannelStatus,
		EnrollmentStartResponse as NotificationEnrollmentStartResponse
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { LoadError } from '$lib/components/ui/load-error';
	import { isChannelComingSoon } from '$lib/data/notification-channel-status';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Badge, type BadgeVariant } from '$lib/components/ui/badge';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Mail, Send, MessageCircle, ExternalLink } from 'lucide-svelte';

	const initialLoad = createResource(
		async () => {
			const [catalogRes, bindingsRes] = await Promise.all([
				listChannelCatalog({ throwOnError: true }),
				listMyBindings({ throwOnError: true })
			]);
			catalog = catalogRes.items;
			bindings = bindingsRes.items;
		},
		{ immediate: true, onError: () => m.settings_notifications_load_failed() }
	);

	$effect(() => {
		if (initialLoad.error) toast.error(initialLoad.error);
	});

	let catalog = $state<NotificationChannelCatalogEntry[]>([]);
	let bindings = $state<NotificationBinding[]>([]);
	let busyKind = $state<NotificationChannelKind | null>(null);
	let enrollments = $state<Record<string, NotificationEnrollmentStartResponse>>({});

	const KIND_DISPLAY: Record<NotificationChannelKind, string> = {
		email: 'Email',
		telegram: 'Telegram',
		max: 'MAX'
	};

	const refreshLoad = createResource(async () => {
		const res = await listMyBindings({ throwOnError: true });
		bindings = res.items;
		for (const b of res.items) {
			if (b.status === 'active' && enrollments[b.kind]) {
				delete enrollments[b.kind];
				enrollments = { ...enrollments };
			}
		}
	});

	// Silent poll while any binding is pending — { silent: true } skips the
	// isLoading toggle so the UI stays stable.
	$effect(() => {
		const hasPending = bindings.some((b) => b.status === 'pending');
		if (!hasPending) return;
		const id = setInterval(() => {
			void refreshLoad.run({ silent: true });
		}, 5000);
		return () => clearInterval(id);
	});

	function bindingFor(kind: NotificationChannelKind): NotificationBinding | undefined {
		return bindings.find((b) => b.kind === kind);
	}

	function effectiveStatus(kind: NotificationChannelKind): NotificationChannelStatus {
		const binding = bindingFor(kind);
		if (binding) return binding.status;
		// Email is auto-provisioned to the account email — treat as active even
		// without an explicit binding row (matches destinationFor's fallback).
		if (kind === 'email') return 'active';
		return 'disabled';
	}

	function statusVariant(status: NotificationChannelStatus): BadgeVariant {
		switch (status) {
			case 'active':
				return 'success';
			case 'pending':
				return 'warning';
			case 'error':
				return 'destructive';
			default:
				return 'secondary';
		}
	}

	function statusLabel(status: NotificationChannelStatus): string {
		switch (status) {
			case 'active':
				return m.settings_notifications_status_active();
			case 'pending':
				return m.settings_notifications_status_pending();
			case 'error':
				return m.settings_notifications_status_error();
			default:
				return m.settings_notifications_status_disabled();
		}
	}

	function iconFor(kind: NotificationChannelKind) {
		switch (kind) {
			case 'telegram':
				return Send;
			case 'max':
				return MessageCircle;
			default:
				return Mail;
		}
	}

	function destinationFor(entry: NotificationChannelCatalogEntry): string | null {
		const b = bindingFor(entry.kind);
		if (b?.destination) return b.destination;
		if (entry.kind === 'email') {
			return auth.state.user?.email ?? null;
		}
		return null;
	}

	async function handleEnroll(kind: NotificationChannelKind) {
		busyKind = kind;
		try {
			const result = await startEnrollment({ path: { kind }, throwOnError: true });
			enrollments = { ...enrollments, [kind]: result };
			await refreshLoad.run({ silent: true });
		} catch (err) {
			console.error('Failed to start enrollment:', err);
			toast.error(m.settings_notifications_enroll_failed());
		} finally {
			busyKind = null;
		}
	}

	async function handleDisable(kind: NotificationChannelKind) {
		busyKind = kind;
		try {
			await disableChannel({ path: { kind }, throwOnError: true });
			delete enrollments[kind];
			enrollments = { ...enrollments };
			await refreshLoad.run({ silent: true });
			toast.success(m.settings_notifications_disabled_toast());
		} catch (err) {
			console.error('Failed to disable channel:', err);
			toast.error(m.settings_notifications_disable_failed());
		} finally {
			busyKind = null;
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
			<div class="flex items-center justify-center py-8">
				<Spinner size="md" />
			</div>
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
					<div
						class={comingSoon
							? 'flex flex-col gap-3 p-4 opacity-60 sm:flex-row sm:items-start sm:justify-between'
							: 'flex flex-col gap-3 p-4 sm:flex-row sm:items-start sm:justify-between'}
						aria-disabled={comingSoon || undefined}
					>
						<div class="flex min-w-0 items-start gap-3">
							<div
								class={comingSoon
									? 'bg-muted text-muted-foreground flex h-9 w-9 shrink-0 items-center justify-center rounded-lg grayscale'
									: 'bg-muted text-muted-foreground flex h-9 w-9 shrink-0 items-center justify-center rounded-lg'}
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
								{#if !comingSoon && status === 'pending' && enrollment}
									<div class="bg-muted/50 mt-2 space-y-2 rounded-xl p-3">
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
						</div>

						<div class="flex shrink-0 items-center gap-2 sm:self-center">
							{#if comingSoon || entry.kind === 'email'}
								<!-- Coming-soon channels: badge alone is the signal, no action.
								     Email: auto-provisioned, no enroll/disable affordance. -->
							{:else if status === 'active'}
								<Button variant="outline" size="sm" onclick={() => handleDisable(entry.kind)} disabled={isBusy}>
									{#if isBusy}
										<Spinner size="sm" class="mr-2" />
									{/if}
									{m.settings_notifications_disable()}
								</Button>
							{:else if status === 'pending'}
								<Button variant="outline" size="sm" onclick={() => handleDisable(entry.kind)} disabled={isBusy}>
									{m.common_cancel()}
								</Button>
							{:else}
								<Button size="sm" onclick={() => handleEnroll(entry.kind)} disabled={isBusy}>
									{#if isBusy}
										<Spinner size="sm" class="mr-2" />
									{/if}
									{m.settings_notifications_enroll()}
								</Button>
							{/if}
						</div>
					</div>
				{/each}
			</div>
		{/if}
	</CardContent>
</Card>
