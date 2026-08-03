<script lang="ts">
	import { beforeNavigate, goto, invalidateAll, onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import { onMount } from 'svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { trial } from '$lib/stores/trial.svelte';
	import { liveWebSocket } from '$lib/stores/websocket.svelte';
	import { unsavedChanges } from '$lib/stores/unsaved-changes.svelte';
	import { storage } from '$lib/utils/storage';
	import { cn, isMac } from '$lib/utils';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Spinner } from '$lib/components/ui/spinner';
	import { LoadError } from '$lib/components/ui/load-error';
	import { Dialog } from '$lib/components/ui/dialog';
	import { Button } from '$lib/components/ui/button';
	import { BottomTabBar } from '$lib/components/ui/bottom-tab-bar';
	import {
		House,
		BookOpen,
		Megaphone,
		Users,
		Network,
		Phone,
		Activity,
		Settings,
		Search,
		LogOut,
		Plug,
		WifiOff
	} from 'lucide-svelte';
	import { ThemeIcon, ThemeLabel } from '$lib/components/ui/theme';
	import { Logo } from '$lib/components/ui/logo';
	import { CommandPalette } from '$lib/components/ui/command-palette';
	import { NavigationProgress } from '$lib/components/ui/navigation-progress';
	import { TrialBanner } from '$lib/components/ui/trial-banner';
	import type { IconComponent } from '$lib/types';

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

	onNavigate((navigation) => {
		if (!document.startViewTransition) return;
		return new Promise((resolve) => {
			document.startViewTransition(async () => {
				resolve();
				await navigation.complete;
			});
		});
	});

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

	// Use storage abstraction for sidebar state (SSR-safe)
	let isSidebarCollapsed = $state(storage.get('sidebar-collapsed') === 'true');
	const modifierKey = $derived(isMac() ? '⌘' : 'Ctrl');
	const navItems: { href: string; label: () => string; icon: IconComponent }[] = [
		{ href: '/dashboard', label: () => m.nav_dashboard(), icon: House },
		{ href: '/dashboard/assistants', label: () => m.nav_assistants(), icon: Users },
		{ href: '/dashboard/calls', label: () => m.nav_calls(), icon: Phone },
		{ href: '/dashboard/campaigns', label: () => m.nav_campaigns(), icon: Megaphone },
		{ href: '/dashboard/teams', label: () => m.nav_teams(), icon: Network },
		{ href: '/dashboard/live', label: () => m.nav_live(), icon: Activity },
		{ href: '/dashboard/knowledge', label: () => m.nav_knowledge(), icon: BookOpen },
		{ href: '/dashboard/integrations', label: () => m.nav_integrations(), icon: Plug },
		{ href: '/dashboard/settings', label: () => m.nav_settings(), icon: Settings }
	];

	// Scrollable bottom tab bar: all 7 nav items + utility action tabs
	const bottomTabItems = $derived([
		...navItems,
		{
			key: 'search',
			label: () => m.nav_search(),
			icon: Search,
			action: () => {
				document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true, bubbles: true }));
			}
		},
		{
			key: 'theme',
			// Plain `label()` powers `aria-label`; the visible label uses
			// `labelComponent` for an SSR-safe CSS swap via `ThemeLabel`.
			label: () => (theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()),
			labelComponent: ThemeLabel,
			icon: ThemeIcon,
			action: () => toggleTheme()
		},
		{
			key: 'logout',
			label: () => m.nav_logout(),
			icon: LogOut,
			action: () => handleLogout()
		}
	]);

	// Persist sidebar state (desktop only)
	function toggleSidebar() {
		isSidebarCollapsed = !isSidebarCollapsed;
		storage.set('sidebar-collapsed', isSidebarCollapsed);
	}

	$effect(() => {
		if (auth.state.status === 'expired') goto('/login?expired=1');
		else if (auth.state.status === 'anonymous') goto('/login');
	});

	async function reconnect() {
		await auth.retryInit();
		if (auth.state.isAuthenticated) await invalidateAll();
	}

	function toggleTheme() {
		theme.toggle();
	}

	async function handleLogout() {
		await auth.logout();
	}

	// Active nav index for the sliding indicator (CSS-only, no DOM measurement).
	const activeNavIndex = $derived(
		navItems.findIndex(
			(item) =>
				page.url.pathname === item.href || (item.href !== '/dashboard' && page.url.pathname.startsWith(item.href))
		)
	);

	// WebSocket lifecycle: single connection for the entire authenticated session.
	$effect(() => {
		if (auth.state.isAuthenticated) {
			liveWebSocket.connect();
		}
	});

	$effect(() => {
		if (auth.state.isAuthenticated) {
			trial.start();
			return () => trial.stop();
		}
	});

	// Restore scroll position after locale switch (full-page reload).
	$effect(() => {
		if (!auth.state.isAuthenticated) return;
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

	onMount(() => {
		return () => {
			liveWebSocket.disconnect();
		};
	});
</script>

<!-- Fallback for pages without DashboardPageMeta. -->
<svelte:head>
	<title>{m.dashboard_basetitle()} · {m.meta_titlesuffix()}</title>
</svelte:head>

{#if auth.state.isLoading}
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh items-center justify-center">
		<Spinner size="lg" class="text-primary" />
	</div>
{:else if auth.state.isUnreachable}
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh items-center justify-center">
		<LoadError icon={WifiOff} message={m.errors_serviceunavailable()} onRetry={reconnect} />
	</div>
{:else if auth.state.isAuthenticated}
	<NavigationProgress />
	<CommandPalette />
	<div class="bg-background lg:bg-dashboard-bg flex min-h-dvh">
		<!-- Bottom Tab Bar — scrollable mobile navigation (all nav items + utilities) -->
		<BottomTabBar items={bottomTabItems} />

		<!-- Desktop Sidebar -->
		<aside
			class={cn(
				'bg-sidebar shadow-soft fixed top-(--spacing-sidebar-inset) bottom-(--spacing-sidebar-inset) left-(--spacing-sidebar-inset) z-40 hidden rounded-2xl transition-all duration-300 lg:block',
				isSidebarCollapsed ? 'w-(--spacing-sidebar-collapsed)' : 'w-(--spacing-sidebar-expanded)'
			)}
		>
			<div class="flex h-full flex-col">
				<!-- Logo -->
				<div class="flex h-16 items-center justify-between px-4">
					{#if !isSidebarCollapsed}
						<Logo href="/dashboard" />
					{/if}
					<button
						onclick={toggleSidebar}
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground cursor-pointer rounded-md p-1.5 transition-colors"
						title={isSidebarCollapsed ? m.nav_expandsidebar() : m.nav_collapsesidebar()}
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

				<!-- Navigation -->
				<nav class="flex-1 space-y-1 p-2" aria-label={m.nav_sidebar()}>
					<!-- Search shortcut -->
					<button
						onclick={() => {
							const event = new KeyboardEvent('keydown', {
								key: 'k',
								metaKey: true,
								bubbles: true
							});
							document.dispatchEvent(event);
						}}
						class={cn(
							'text-sidebar-foreground/40 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground flex w-full cursor-pointer items-center rounded-lg px-3 py-2.5 text-sm transition-colors',
							!isSidebarCollapsed && 'ring-sidebar-border ring-1'
						)}
						title={m.commandpalette_hint()}
					>
						<Search class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'ml-3 flex-1 overflow-hidden text-left whitespace-nowrap transition-all duration-300',
								isSidebarCollapsed ? 'w-0 opacity-0' : 'w-auto opacity-100'
							)}
						>
							{m.commandpalette_hint()}
						</span>
						<span
							class={cn(
								'flex shrink-0 items-center gap-0.5 transition-all duration-300',
								isSidebarCollapsed ? 'w-0 overflow-hidden opacity-0' : 'ml-auto opacity-100'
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

					<div class="relative grid gap-1" style:grid-template-rows="repeat({navItems.length}, 1fr)">
						<!-- CSS-only sliding indicator -->
						{#if activeNavIndex >= 0}
							<div
								class="bg-sidebar-accent pointer-events-none absolute inset-x-0 rounded-lg transition-all duration-200 [transition-timing-function:var(--ease-spring)]"
								style:height="calc((100% - {(navItems.length - 1) * 4}px) / {navItems.length})"
								style:top="calc({activeNavIndex} * ((100% - {(navItems.length - 1) * 4}px) / {navItems.length} + 4px))"
							></div>
						{/if}

						{#each navItems as item (item.href)}
							{@const isActive =
								page.url.pathname === item.href ||
								(item.href !== '/dashboard' && page.url.pathname.startsWith(item.href))}
							<a
								href={item.href}
								data-pressable
								class={cn(
									'relative flex touch-manipulation items-center rounded-lg px-3 py-2.5 text-sm font-medium transition-colors',
									isActive
										? 'text-sidebar-accent-foreground'
										: 'text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent'
								)}
							>
								<item.icon class="h-5 w-5 shrink-0" />
								<span
									class={cn(
										'ml-3 overflow-hidden whitespace-nowrap transition-all duration-300',
										isSidebarCollapsed ? 'w-0 opacity-0' : 'w-auto opacity-100'
									)}
								>
									{item.label()}
								</span>
							</a>
						{/each}
					</div>
				</nav>

				<!-- User section -->
				<div class="space-y-1 p-2">
					<!-- Theme toggle -->
					<button
						onclick={toggleTheme}
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent flex w-full cursor-pointer touch-manipulation items-center rounded-lg px-3 py-2.5 text-sm font-medium transition-colors"
						data-pressable
						title={theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()}
					>
						<ThemeIcon class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'ml-3 overflow-hidden whitespace-nowrap transition-all duration-300',
								isSidebarCollapsed ? 'w-0 opacity-0' : 'w-auto opacity-100'
							)}
						>
							<ThemeLabel />
						</span>
					</button>

					<!-- Logout -->
					<button
						onclick={handleLogout}
						class="text-sidebar-foreground/60 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground active:bg-sidebar-accent flex w-full cursor-pointer touch-manipulation items-center rounded-lg px-3 py-2.5 text-sm font-medium transition-colors"
						data-pressable
						title={m.nav_logout()}
					>
						<LogOut class="h-5 w-5 shrink-0" />
						<span
							class={cn(
								'ml-3 overflow-hidden whitespace-nowrap transition-all duration-300',
								isSidebarCollapsed ? 'w-0 opacity-0' : 'w-auto opacity-100'
							)}
						>
							{m.nav_logout()}
						</span>
					</button>
				</div>
			</div>
		</aside>

		<!-- Main content -->
		<main
			id="main-content"
			class={cn(
				'flex min-w-0 flex-1 flex-col overflow-x-clip pb-[calc(4.5rem+env(safe-area-inset-bottom))] transition-all duration-300 lg:pb-0',
				isSidebarCollapsed
					? 'lg:ml-[calc(var(--spacing-sidebar-collapsed)+var(--spacing-sidebar-inset)*2)]'
					: 'lg:ml-[calc(var(--spacing-sidebar-expanded)+var(--spacing-sidebar-inset)*2)]'
			)}
		>
			<div class="@container min-w-0 flex-1 p-4 sm:p-6 lg:px-8 lg:pt-8 lg:pb-(--spacing-sidebar-inset)">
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
