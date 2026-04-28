<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { translateKey } from '$lib/i18n/lookups.js';
	import { disableChannel, listChannelCatalog, listMyBindings, startEnrollment } from '$lib/api/generated';
	import type {
		NotificationBindingResponse as NotificationBinding,
		NotificationChannelCatalogEntry,
		NotificationChannelKindEnum as NotificationChannelKind,
		NotificationChannelStatusEnum as NotificationChannelStatus,
		EnrollmentStartResponse as NotificationEnrollmentStartResponse
	} from '$lib/api/generated';
	import { auth } from '$lib/stores/auth.svelte';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Badge, type BadgeVariant } from '$lib/components/ui/badge';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Mail, Send, MessageCircle, ExternalLink } from 'lucide-svelte';

	let catalog = $state<NotificationChannelCatalogEntry[]>([]);
	let bindings = $state<NotificationBinding[]>([]);
	let isLoading = $state(true);
	let busyKind = $state<NotificationChannelKind | null>(null);
	// Per-kind enrollment payload returned by the backend. Holds the bot
	// deep link until the user finishes the handshake (binding flips to
	// ACTIVE) or the row is reset.
	let enrollments = $state<Record<string, NotificationEnrollmentStartResponse>>({});

	const KIND_DISPLAY: Record<NotificationChannelKind, string> = {
		email: 'Email',
		telegram: 'Telegram',
		max: 'MAX'
	};

	$effect(() => {
		void loadAll();
	});

	// Lightweight polling while any binding is in PENDING. The bot
	// handshake happens out of band, so we re-fetch every 5s until
	// nothing is pending. Cleared on unmount or once everything settles.
	$effect(() => {
		const hasPending = bindings.some((b) => b.status === 'pending');
		if (!hasPending) return;
		const id = setInterval(() => {
			void refreshBindings();
		}, 5000);
		return () => clearInterval(id);
	});

	async function loadAll() {
		isLoading = true;
		try {
			const [catalogRes, bindingsRes] = await Promise.all([
				listChannelCatalog({ throwOnError: true }),
				listMyBindings({ throwOnError: true })
			]);
			catalog = catalogRes.items;
			bindings = bindingsRes.items;
		} catch (err) {
			console.error('Failed to load notification channels:', err);
			toast.error(m.settings_notifications_load_failed());
		} finally {
			isLoading = false;
		}
	}

	async function refreshBindings() {
		try {
			const res = await listMyBindings({ throwOnError: true });
			bindings = res.items;
			// If a kind we were enrolling has flipped to ACTIVE, clear
			// the deep link so we re-render as a connected row.
			for (const b of res.items) {
				if (b.status === 'active' && enrollments[b.kind]) {
					delete enrollments[b.kind];
					enrollments = { ...enrollments };
				}
			}
		} catch (err) {
			console.error('Failed to refresh notification bindings:', err);
		}
	}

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
		// EMAIL is auto-provisioned to the account email even when no
		// binding row exists — fall back to the auth store so the user
		// always sees where messages are going.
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
			await refreshBindings();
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
			await refreshBindings();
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
		{#if isLoading}
			<div class="flex items-center justify-center py-8">
				<Spinner size="md" />
			</div>
		{:else if catalog.length === 0}
			<div class="text-muted-foreground bg-muted/30 rounded-xl p-6 text-center text-sm">
				{m.settings_notifications_load_failed()}
			</div>
		{:else}
			<div class="bg-muted/20 divide-y rounded-xl">
				{#each catalog as entry (entry.kind)}
					{@const status = effectiveStatus(entry.kind)}
					{@const Icon = iconFor(entry.kind)}
					{@const destination = destinationFor(entry)}
					{@const enrollment = enrollments[entry.kind]}
					{@const isBusy = busyKind === entry.kind}
					<div class="flex flex-col gap-3 p-4 sm:flex-row sm:items-start sm:justify-between">
						<div class="flex min-w-0 items-start gap-3">
							<div class="bg-muted text-muted-foreground flex h-9 w-9 shrink-0 items-center justify-center rounded-lg">
								<Icon class="h-4 w-4" />
							</div>
							<div class="min-w-0 space-y-1">
								<div class="flex flex-wrap items-center gap-2">
									<span class="text-sm font-medium">{translateKey(entry.name_i18n_key)}</span>
									<Badge variant={statusVariant(status)}>{statusLabel(status)}</Badge>
								</div>
								<p class="text-muted-foreground text-xs">{translateKey(entry.description_i18n_key)}</p>
								{#if destination}
									<p class="text-muted-foreground truncate font-mono text-xs">{destination}</p>
								{/if}
								{#if status === 'pending' && enrollment}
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
							{#if entry.kind === 'email'}
								<!-- Email is auto-provisioned; no enroll/disable affordance. -->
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
