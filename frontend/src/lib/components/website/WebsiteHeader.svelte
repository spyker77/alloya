<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mWebsite from '#lib/i18n/messages-website.js';
	const m = { ...mShared, ...mWebsite };
	import { websiteRoleMessages } from '#lib/i18n/lookups-website.js';

	import { page } from '$app/state';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { theme } from '#lib/stores/theme.svelte.js';
	import { cn } from '#lib/utils/index.js';
	import { onMount } from 'svelte';
	import { NavigationMenu } from 'bits-ui';
	import { ChevronDown } from '@lucide/svelte';
	import { ThemeIcon } from '#lib/components/ui/theme/index.js';
	import { Logo } from '#lib/components/ui/logo/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
	import { SOLUTIONS_NAV_GROUPS } from '#lib/data/solutions-nav.js';

	let openMenu = $state('');
	let scrollY = $state(0);

	let navContainerEl = $state<HTMLElement | null>(null);
	let navItemEls = $state<(HTMLElement | null)[]>([null, null, null, null, null]);

	let indicatorLeft = $state(0);
	let indicatorWidth = $state(0);
	let indicatorReady = $state(false);

	function isActive(href: string) {
		const path = page.url.pathname;
		return path === href;
	}

	function isActivePrefix(prefix: string) {
		const path = page.url.pathname;
		return path.startsWith(prefix);
	}

	function dismissOutside(event: PointerEvent) {
		if (!navContainerEl?.contains(event.target as Node)) openMenu = '';
	}

	const activeNavIndex = $derived.by(() => {
		const path = page.url.pathname;
		if (path === '/platform') return 0;
		if (path === '/technology') return 1;
		if (path.startsWith('/solutions')) return 2;
		if (path.startsWith('/assistants')) return 3;
		if (path === '/pricing') return 4;
		return -1;
	});

	function measureIndicator() {
		if (activeNavIndex < 0 || !navContainerEl) {
			indicatorReady = false;
			return;
		}
		const el = navItemEls[activeNavIndex];
		if (!el) {
			indicatorReady = false;
			return;
		}
		const containerRect = navContainerEl.getBoundingClientRect();
		const itemRect = el.getBoundingClientRect();
		indicatorLeft = itemRect.left - containerRect.left;
		indicatorWidth = itemRect.width;
		indicatorReady = true;
	}

	$effect(() => {
		void activeNavIndex;
		requestAnimationFrame(() => measureIndicator());
	});

	onMount(() => {
		const observer = new ResizeObserver(() => {
			if (!navContainerEl?.clientWidth) {
				openMenu = '';
			}
			measureIndicator();
		});
		if (navContainerEl) observer.observe(navContainerEl);
		measureIndicator();
		return () => observer.disconnect();
	});
</script>

<svelte:window bind:scrollY />

<header
	class="absolute inset-x-0 top-0 z-50 pt-[env(safe-area-inset-top)] pr-[env(safe-area-inset-right)] pl-[env(safe-area-inset-left)] lg:fixed lg:top-[max(0.75rem,env(safe-area-inset-top))] lg:right-[max(0.75rem,env(safe-area-inset-right))] lg:left-[max(0.75rem,env(safe-area-inset-left))] lg:p-0"
>
	<div class="relative isolate flex h-14 items-center justify-center lg:h-16 lg:justify-between lg:px-5">
		<div
			aria-hidden="true"
			class={cn(
				'duration-fast pointer-events-none absolute inset-0 -z-10 hidden rounded-2xl transition-[background-color,box-shadow] [view-transition-name:site-header] lg:block',
				scrollY > 0 && 'glass border-surface-border shadow-soft border'
			)}
		></div>
		<Logo href="/" current={isActive('/')} />

		<NavigationMenu.Root bind:value={openMenu} aria-label={m.nav_mainnavigation()} class="hidden lg:flex">
			<NavigationMenu.List bind:ref={navContainerEl} class="relative flex items-center gap-1">
				{#if indicatorReady && activeNavIndex >= 0}
					<li
						aria-hidden="true"
						class="bg-muted ease-spring duration-fast pointer-events-none absolute inset-y-0 rounded-full transition-[left,width]"
						style:left="{indicatorLeft}px"
						style:width="{indicatorWidth}px"
					></li>
				{/if}

				<NavigationMenu.Item>
					<NavigationMenu.Link
						bind:ref={navItemEls[0]}
						href="/platform"
						active={isActive('/platform')}
						data-pressable
						class={cn(
							'relative inline-flex items-center rounded-full px-4 py-2 text-sm font-medium transition-colors pointer-coarse:min-h-11',
							isActive('/platform')
								? 'text-foreground'
								: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
						)}
					>
						{m.website_nav_platform()}
					</NavigationMenu.Link>
				</NavigationMenu.Item>

				<NavigationMenu.Item>
					<NavigationMenu.Link
						bind:ref={navItemEls[1]}
						href="/technology"
						active={isActive('/technology')}
						data-pressable
						class={cn(
							'relative inline-flex items-center rounded-full px-4 py-2 text-sm font-medium transition-colors pointer-coarse:min-h-11',
							isActive('/technology')
								? 'text-foreground'
								: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
						)}
					>
						{m.website_nav_technology()}
					</NavigationMenu.Link>
				</NavigationMenu.Item>

				<NavigationMenu.Item value="solutions">
					<NavigationMenu.Trigger
						bind:ref={navItemEls[2]}
						data-pressable
						aria-current={isActivePrefix('/solutions') ? 'page' : undefined}
						class={cn(
							'relative flex cursor-pointer items-center gap-1 rounded-full px-4 py-2 text-sm font-medium transition-colors pointer-coarse:min-h-11',
							isActivePrefix('/solutions')
								? 'text-foreground'
								: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
						)}
					>
						{m.website_nav_solutions()}
						<ChevronDown
							class={cn('h-3.5 w-3.5 transition-transform', openMenu === 'solutions' && 'rotate-180')}
							aria-hidden="true"
						/>
					</NavigationMenu.Trigger>
					<NavigationMenu.Content
						onInteractOutside={dismissOutside}
						class="absolute top-full left-1/2 z-50 w-[720px] -translate-x-1/2 pt-6"
					>
						<div
							class="glass border-border shadow-soft-lg max-h-[calc(100dvh-7rem)] overflow-y-auto rounded-xl border p-3"
						>
							{#each SOLUTIONS_NAV_GROUPS as group, groupIndex (group.key)}
								<p
									class={cn(
										'text-muted-foreground px-3 pb-2 text-xs font-semibold tracking-wider uppercase',
										groupIndex === 0 ? 'pt-1' : 'border-border mt-2 border-t pt-3'
									)}
								>
									{group.heading()}
								</p>
								<div class="grid grid-cols-3 gap-1">
									{#each group.entries as entry (entry.href)}
										<NavigationMenu.Link
											href={entry.href}
											active={isActive(entry.href)}
											data-pressable
											class="hover:bg-muted flex items-center gap-3 rounded-full px-3 py-2.5 transition-colors"
										>
											<div
												class={cn(
													'flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-white',
													entry.colorClass
												)}
											>
												<entry.icon class="h-4 w-4" aria-hidden="true" />
											</div>
											<div class="min-w-0">
												<p class="text-foreground text-sm font-medium">{entry.label()}</p>
												<p class="text-muted-foreground truncate text-xs">{entry.tagline()}</p>
											</div>
										</NavigationMenu.Link>
									{/each}
								</div>
							{/each}
						</div>
					</NavigationMenu.Content>
				</NavigationMenu.Item>

				<NavigationMenu.Item value="assistants">
					<NavigationMenu.Trigger
						bind:ref={navItemEls[3]}
						data-pressable
						aria-current={isActivePrefix('/assistants') ? 'page' : undefined}
						class={cn(
							'relative flex cursor-pointer items-center gap-1 rounded-full px-4 py-2 text-sm font-medium transition-colors pointer-coarse:min-h-11',
							isActivePrefix('/assistants')
								? 'text-foreground'
								: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
						)}
					>
						{m.website_nav_assistants()}
						<ChevronDown
							class={cn('h-3.5 w-3.5 transition-transform', openMenu === 'assistants' && 'rotate-180')}
							aria-hidden="true"
						/>
					</NavigationMenu.Trigger>
					<NavigationMenu.Content
						onInteractOutside={dismissOutside}
						class="absolute top-full left-1/2 z-50 w-[720px] -translate-x-1/2 pt-6"
					>
						<div
							class="glass border-border shadow-soft-lg max-h-[calc(100dvh-7rem)] overflow-y-auto rounded-xl border p-3"
						>
							<div class="grid grid-cols-3 gap-1">
								{#each ASSISTANT_ROLES as role (role.slug)}
									{@const roleMsgs = websiteRoleMessages(role.i18nKey)}
									<NavigationMenu.Link
										href={`/assistants/${role.slug}`}
										active={isActive(`/assistants/${role.slug}`)}
										data-pressable
										class="hover:bg-muted flex items-center gap-3 rounded-full px-3 py-2.5 transition-colors"
									>
										<div
											class={cn(
												'flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-white',
												role.colorClass
											)}
										>
											<role.icon class="h-4 w-4" aria-hidden="true" />
										</div>
										<div class="min-w-0">
											<p class="text-foreground text-sm font-medium">{roleMsgs?.name()}</p>
											<p class="text-muted-foreground truncate text-xs">{roleMsgs?.tagline()}</p>
										</div>
									</NavigationMenu.Link>
								{/each}
							</div>
						</div>
					</NavigationMenu.Content>
				</NavigationMenu.Item>

				<NavigationMenu.Item>
					<NavigationMenu.Link
						bind:ref={navItemEls[4]}
						href="/pricing"
						active={isActive('/pricing')}
						data-pressable
						class={cn(
							'relative inline-flex items-center rounded-full px-4 py-2 text-sm font-medium transition-colors pointer-coarse:min-h-11',
							isActive('/pricing') ? 'text-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
						)}
					>
						{m.website_nav_pricing()}
					</NavigationMenu.Link>
				</NavigationMenu.Item>
			</NavigationMenu.List>
		</NavigationMenu.Root>

		<div class="hidden items-center gap-3 lg:flex">
			<button
				type="button"
				onclick={() => theme.toggle()}
				class="text-muted-foreground hover:text-foreground hover:bg-muted flex min-h-[44px] min-w-[44px] cursor-pointer items-center justify-center rounded-full p-2 transition-colors"
				aria-label={theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()}
				data-pressable
			>
				<ThemeIcon class="h-4.5 w-4.5" />
			</button>

			{#if auth.state.isAuthenticated}
				<Button href={auth.state.hasWorkspace ? '/dashboard' : '/onboarding'} variant="default" size="sm">
					{auth.state.hasWorkspace ? m.website_nav_dashboard() : m.website_nav_continue()}
				</Button>
			{:else}
				<Button href="/login" variant="outline" size="sm">
					{m.website_nav_login()}
				</Button>
			{/if}
		</div>
	</div>
</header>
