<script lang="ts">
	import { beforeNavigate, goto, invalidateAll, onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import { onMount, untrack } from 'svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { getToken } from '$lib/api/session';
	import { theme } from '$lib/stores/theme.svelte';
	import { trial } from '$lib/stores/trial.svelte';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { liveCalls } from '$lib/stores/live-calls.svelte';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { storage } from '$lib/utils/storage';
	import { authRedirect } from '$lib/utils/auth-navigation';
	import { transitionNavigation } from '$lib/utils/view-transition';
	import { cn, isMac, isSidebarShortcut } from '$lib/utils';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Spinner } from '$lib/components/ui/spinner';
	import { LoadError } from '$lib/components/ui/load-error';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Button } from '$lib/components/ui/button';
	import { BottomTabBar } from '$lib/components/ui/bottom-tab-bar';
	import { CircleUser, Search, WifiOff } from '@lucide/svelte';
	import { ThemeIcon, ThemeLabel } from '$lib/components/ui/theme';
	import { Logo } from '$lib/components/ui/logo';
	import { CommandPalette, openCommandPalette } from '$lib/components/ui/command-palette';
	import { NavigationProgress } from '$lib/components/ui/navigation-progress';
	import { TrialBanner } from '$lib/components/ui/trial-banner';
	import { VerifyBanner } from '$lib/components/ui/verify-banner';
	import { ACCOUNT_ENTRY, NAV_ENTRIES, NAV_GROUPS, type NavEntry } from '$lib/data/dashboard-nav';

	let { children } = $props();
	let showUnsavedDialog = $state(false);
	let pendingNavigation: (() => void) | null = null;

	beforeNavigate((navigation) => {
		if (unsavedChanges.hasAny && !showUnsavedDialog && navigation.to?.url) {
			navigation.cancel();
			const url = navigation.to.url;
			pendingNavigation = () => goto(url.pathname + url.search);
			showUnsavedDialog = true;
		}
	});

	onNavigate(transitionNavigation);

	$effect(() => {
		if (!unsavedChanges.hasAny) return;
		const handler = (e: BeforeUnloadEvent) => e.preventDefault();
		window.addEventListener('beforeunload', handler);
		return () => window.removeEventListener('beforeunload', handler);
	});

	function discardAndContinue() {
		unsavedChanges.clearAll();
		showUnsavedDialog = false;
		pendingNavigation?.();
		pendingNavigation = null;
	}

	function cancelUnsavedNavigation() {
		showUnsavedDialog = false;
		pendingNavigation = null;
	}

	let isSidebarCollapsed = $state(storage.get('sidebar-collapsed') === 'true');
	const modifierKey = $derived(isMac() ? '⌘' : 'Ctrl');
	const sidebarShortcutAria = $derived(isMac() ? 'Meta+B' : 'Control+B');
	type NavItem = NavEntry;

	const navGroups = NAV_GROUPS;
	const navItems = NAV_ENTRIES;
	const accountItem = ACCOUNT_ENTRY;

	const bottomTabItems = $derived([
		...navItems,
		{
			key: 'search',
			label: () => m.nav_search(),
			icon: Search,
			action: openCommandPalette
		},
		{
			key: 'theme',
			label: () => (theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()),
			labelComponent: ThemeLabel,
			icon: ThemeIcon,
			action: () => toggleTheme()
		},
		{
			key: 'account',
			label: () => m.nav_account(),
			icon: CircleUser,
			href: accountItem.href
		}
	]);

	function toggleSidebar() {
		isSidebarCollapsed = !isSidebarCollapsed;
		storage.set('sidebar-collapsed', isSidebarCollapsed);
	}

	function handleWindowKeydown(event: KeyboardEvent) {
		if (!isSidebarShortcut(event)) return;
		event.preventDefault();
		toggleSidebar();
	}

	$effect(() => {
		const target = authRedirect(auth.state.status, page.url);
		if (target) void goto(target, { replaceState: true });
	});

	async function reconnect() {
		await auth.retryInit();
		if (auth.state.hasWorkspace) await invalidateAll();
	}

	function toggleTheme() {
		theme.toggle();
	}

	function activeIndexIn(items: NavItem[]): number {
		return items.findIndex(
			(item) =>
				page.url.pathname === item.href || (item.href !== '/dashboard' && page.url.pathname.startsWith(item.href))
		);
	}

	const activeGroupIndexes = $derived(navGroups.map(activeIndexIn));

	$effect(() => {
		if (!auth.state.hasWorkspace) return;
		untrack(() => {
			liveWebSocket.connect();
			liveCalls.start();
		});
	});

	$effect(() => {
		if (getToken() && (auth.state.isLoading || auth.state.hasWorkspace)) {
			trial.start();
		}
	});

	$effect(() => {
		if (!auth.state.hasWorkspace) return;
		return () => trial.stop();
	});

	const bootstrapping = $derived(auth.state.isLoading || (auth.state.hasWorkspace && !trial.state.hasSettled));

	$effect(() => {
		if (!auth.state.hasWorkspace) return;
		const saved = sessionStorage.getItem('__locale_scroll');
		if (!saved) return;
		sessionStorage.removeItem('__locale_scroll');
		requestAnimationFrame(() => {
			requestAnimationFrame(() => window.scrollTo(0, Number(saved)));
		});
	});

	$effect(() => {
		document.documentElement.classList.add('dashboard');
		return () => document.documentElement.classList.remove('dashboard');
	});

	let navEl = $state<HTMLElement | null>(null);
	let navScrolls = $state(false);

	onMount(() => {
		const measure = () => {
			navScrolls = !!navEl && navEl.scrollHeight > navEl.clientHeight;
		};
		const ro = new ResizeObserver(measure);
		if (navEl) ro.observe(navEl);
		measure();

		return () => {
			ro.disconnect();
			liveCalls.stop();
			liveWebSocket.disconnect();
		};
	});
</script>

<svelte:window onkeydown={handleWindowKeydown} />

{#snippet navGroup(items: NavItem[], activeIndex: number)}
	<div class="relative grid gap-1" style:grid-template-rows="repeat({items.length}, 1fr)">
		{#if activeIndex >= 0}
			<div
				class="bg-sidebar-accent ease-spring duration-fast pointer-events-none absolute inset-x-0 rounded-full transition-[top]"
				style:height="calc((100% - {(items.length - 1) * 4}px) / {items.length})"
				style:top="calc({activeIndex} * ((100% - {(items.length - 1) * 4}px) / {items.length} + 4px))"
			></div>
		{/if}

		{#each items as item (item.href)}
			{@const isActive =
				page.url.pathname === item.href || (item.href !== '/dashboard' && page.url.pathname.startsWith(item.href))}
			<a
				href={item.href}
				aria-current={isActive ? 'page' : undefined}
				data-pressable
				class={cn(
					'relative flex touch-manipulation items-center rounded-full px-4 py-2.5 text-sm font-medium transition-colors',
					isActive
						? 'text-sidebar-accent-foreground'
						: 'text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent'
				)}
			>
				<item.icon class="h-5 w-5 shrink-0" />
				<span
					class={cn(
						'duration-slow ml-3 overflow-hidden whitespace-nowrap transition-[max-width,opacity]',
						isSidebarCollapsed ? 'max-w-0 opacity-0' : 'max-w-40 opacity-100'
					)}
				>
					{item.label()}
				</span>
			</a>
		{/each}
	</div>
{/snippet}

<svelte:head>
	<title>{m.dashboard_basetitle()} · {m.meta_titlesuffix()}</title>
</svelte:head>

{#if bootstrapping}
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh items-center justify-center">
		<Spinner size="lg" class="text-primary" />
	</div>
{:else if auth.state.isUnreachable}
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh items-center justify-center">
		<LoadError icon={WifiOff} message={m.errors_serviceunavailable()} onRetry={reconnect} />
	</div>
{:else if auth.state.hasWorkspace}
	<NavigationProgress />
	<CommandPalette />
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh">
		<BottomTabBar items={bottomTabItems} />

		<aside
			class={cn(
				'bg-sidebar border-surface-border shadow-soft duration-slow fixed top-[max(var(--spacing-sidebar-inset),env(safe-area-inset-top))] bottom-[max(var(--spacing-sidebar-inset),env(safe-area-inset-bottom))] left-[max(var(--spacing-sidebar-inset),env(safe-area-inset-left))] z-40 hidden rounded-2xl border transition-[width] lg:block',
				isSidebarCollapsed ? 'w-(--spacing-sidebar-collapsed)' : 'w-(--spacing-sidebar-expanded)'
			)}
		>
			<div class="flex h-full flex-col">
				<div class="flex h-16 shrink-0 items-center justify-between px-4">
					{#if !isSidebarCollapsed}
						<Logo href="/dashboard" current={page.url.pathname === '/dashboard'} />
					{/if}
					<button
						type="button"
						onclick={toggleSidebar}
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-full transition-colors pointer-coarse:h-11 pointer-coarse:w-11"
						aria-label={isSidebarCollapsed ? m.nav_expandsidebar() : m.nav_collapsesidebar()}
						aria-keyshortcuts={sidebarShortcutAria}
						title={`${isSidebarCollapsed ? m.nav_expandsidebar() : m.nav_collapsesidebar()} · ${modifierKey}B`}
					>
						{#if isSidebarCollapsed}
							<svg
								xmlns="http://www.w3.org/2000/svg"
								class="h-5 w-5"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<rect x="3" y="3" width="18" height="18" rx="2" />
								<rect x="3" y="3" width="6" height="18" rx="2" fill="currentColor" />
							</svg>
						{:else}
							<svg
								xmlns="http://www.w3.org/2000/svg"
								class="h-5 w-5"
								viewBox="0 0 24 24"
								fill="none"
								stroke="currentColor"
								stroke-width="2"
								stroke-linecap="round"
								stroke-linejoin="round"
							>
								<rect x="3" y="3" width="18" height="18" rx="2" />
								<line x1="9" y1="3" x2="9" y2="21" />
							</svg>
						{/if}
					</button>
				</div>

				<nav
					bind:this={navEl}
					class="min-h-0 flex-1 scrollbar-thin space-y-1 overflow-y-auto p-2"
					class:scroll-fade-y={navScrolls}
					aria-label={m.nav_sidebar()}
				>
					<button
						type="button"
						onclick={openCommandPalette}
						class={cn(
							'text-sidebar-foreground/40 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground flex w-full cursor-pointer items-center rounded-full px-4 py-2.5 text-sm transition-colors',
							!isSidebarCollapsed && 'ring-sidebar-border ring-1'
						)}
						title={m.commandpalette_hint()}
					>
						<Search class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'duration-slow ml-3 flex-1 overflow-hidden text-left whitespace-nowrap transition-[max-width,opacity]',
								isSidebarCollapsed ? 'max-w-0 opacity-0' : 'max-w-40 opacity-100'
							)}
						>
							{m.commandpalette_hint()}
						</span>
						<span
							class={cn(
								'duration-slow flex shrink-0 items-center gap-0.5 overflow-hidden transition-[max-width,opacity]',
								isSidebarCollapsed ? 'max-w-0 opacity-0' : 'ml-auto max-w-40 opacity-100'
							)}
						>
							<kbd
								class="bg-sidebar-accent text-sidebar-foreground/50 rounded-sm border px-1.5 py-0.5 font-mono text-[10px]"
							>
								{modifierKey}
							</kbd>
							<kbd
								class="bg-sidebar-accent text-sidebar-foreground/50 rounded-sm border px-1.5 py-0.5 font-mono text-[10px]"
							>
								K
							</kbd>
						</span>
					</button>

					{#each navGroups as group, groupIndex (groupIndex)}
						{#if groupIndex > 0}
							<div class="bg-sidebar-border/60 mx-3 my-2 h-px" aria-hidden="true"></div>
						{/if}
						{@render navGroup(group, activeGroupIndexes[groupIndex])}
					{/each}
				</nav>

				<div class="shrink-0 space-y-1 p-2">
					<button
						type="button"
						onclick={toggleTheme}
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent flex w-full cursor-pointer touch-manipulation items-center rounded-full px-4 py-2.5 text-sm font-medium transition-colors"
						data-pressable
						title={theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()}
					>
						<ThemeIcon class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'duration-slow ml-3 overflow-hidden whitespace-nowrap transition-[max-width,opacity]',
								isSidebarCollapsed ? 'max-w-0 opacity-0' : 'max-w-40 opacity-100'
							)}
						>
							<ThemeLabel />
						</span>
					</button>

					<a
						href={accountItem.href}
						aria-current={page.url.pathname.startsWith(accountItem.href) ? 'page' : undefined}
						data-sveltekit-preload-data="hover"
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent flex w-full cursor-pointer touch-manipulation items-center rounded-full px-4 py-2.5 text-sm font-medium transition-colors"
						data-pressable
						title={m.nav_account()}
					>
						<CircleUser class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'duration-slow ml-3 overflow-hidden whitespace-nowrap transition-[max-width,opacity]',
								isSidebarCollapsed ? 'max-w-0 opacity-0' : 'max-w-40 opacity-100'
							)}
						>
							{m.nav_account()}
						</span>
					</a>
				</div>
			</div>
		</aside>

		<main
			id="main-content"
			class={cn(
				'duration-slow flex min-w-0 flex-1 flex-col overflow-x-clip pt-[env(safe-area-inset-top)] pr-[env(safe-area-inset-right)] pb-[calc(4.5rem+env(safe-area-inset-bottom))] pl-[env(safe-area-inset-left)] transition-[margin,padding] lg:pb-[env(safe-area-inset-bottom)] lg:pl-0',
				isSidebarCollapsed
					? 'lg:ml-[calc(var(--spacing-sidebar-collapsed)+var(--spacing-sidebar-inset)+max(var(--spacing-sidebar-inset),env(safe-area-inset-left)))]'
					: 'lg:ml-[calc(var(--spacing-sidebar-expanded)+var(--spacing-sidebar-inset)+max(var(--spacing-sidebar-inset),env(safe-area-inset-left)))]'
			)}
		>
			<div class="@container min-w-0 flex-1 p-4 sm:p-6 lg:px-8 lg:pt-8 lg:pb-(--spacing-sidebar-inset)">
				<VerifyBanner />
				<TrialBanner />
				{@render children()}
			</div>
		</main>
	</div>

	<Dialog
		open={showUnsavedDialog}
		title={m.common_unsavedchanges_title()}
		onOpenChange={(open) => {
			if (!open) cancelUnsavedNavigation();
		}}
	>
		<p class="text-muted-foreground mb-6">{m.common_unsavedchanges_description()}</p>
		<div class="flex justify-end gap-2">
			<Button variant="outline" onclick={cancelUnsavedNavigation}>
				{m.common_unsavedchanges_keep()}
			</Button>
			<Button variant="destructive" onclick={discardAndContinue}>
				{m.common_unsavedchanges_discard()}
			</Button>
		</div>
	</Dialog>
{/if}
