<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { websiteRoleMessages } from '$lib/i18n/lookups-website';

	import { page } from '$app/state';
	import { auth } from '$lib/stores/auth.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { cn } from '$lib/utils';
	import { onMount } from 'svelte';
	import { Popover } from 'bits-ui';
	import { ChevronDown } from '@lucide/svelte';
	import { ThemeIcon } from '$lib/components/ui/theme';
	import { Logo } from '$lib/components/ui/logo';
	import { Button } from '$lib/components/ui/button';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { SOLUTIONS_NAV_GROUPS } from '$lib/data/solutions-nav';

	let isAssistantsOpen = $state(false);
	let isSolutionsOpen = $state(false);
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
				isAssistantsOpen = false;
				isSolutionsOpen = false;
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
	class="absolute inset-x-0 top-0 z-50 pt-[env(safe-area-inset-top)] pr-[env(safe-area-inset-right)] pl-[env(safe-area-inset-left)] [view-transition-name:site-header] lg:fixed lg:top-[max(0.75rem,env(safe-area-inset-top))] lg:right-[max(0.75rem,env(safe-area-inset-right))] lg:left-[max(0.75rem,env(safe-area-inset-left))] lg:p-0"
>
	<nav
		aria-label={m.nav_mainnavigation()}
		class={cn(
			'duration-fast relative flex h-14 items-center justify-center transition-[background-color,box-shadow] lg:h-16 lg:justify-between lg:rounded-2xl lg:px-5',
			scrollY > 0 && 'lg:glass lg:border-surface-border lg:shadow-soft lg:border'
		)}
	>
		<Logo href="/" current={isActive('/')} />

		<div bind:this={navContainerEl} class="relative hidden items-center gap-1 lg:flex">
			{#if indicatorReady && activeNavIndex >= 0}
				<div
					class="bg-muted ease-spring duration-fast pointer-events-none absolute inset-y-0 rounded-full transition-[left,width]"
					style:left="{indicatorLeft}px"
					style:width="{indicatorWidth}px"
				></div>
			{/if}

			<a
				bind:this={navItemEls[0]}
				href="/platform"
				aria-current={isActive('/platform') ? 'page' : undefined}
				data-pressable
				class={cn(
					'relative rounded-full px-4 py-2 text-sm font-medium transition-colors',
					isActive('/platform') ? 'text-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
				)}
			>
				{m.website_nav_platform()}
			</a>

			<a
				bind:this={navItemEls[1]}
				href="/technology"
				aria-current={isActive('/technology') ? 'page' : undefined}
				data-pressable
				class={cn(
					'relative rounded-full px-4 py-2 text-sm font-medium transition-colors',
					isActive('/technology') ? 'text-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
				)}
			>
				{m.website_nav_technology()}
			</a>

			<Popover.Root bind:open={isSolutionsOpen}>
				<Popover.Trigger
					bind:ref={navItemEls[2]}
					data-pressable
					aria-current={isActivePrefix('/solutions') ? 'page' : undefined}
					class={cn(
						'relative flex cursor-pointer items-center gap-1 rounded-full px-4 py-2 text-sm font-medium transition-colors',
						isActivePrefix('/solutions')
							? 'text-foreground'
							: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
					)}
				>
					{m.website_nav_solutions()}
					<ChevronDown
						class={cn('h-3.5 w-3.5 transition-transform', isSolutionsOpen && 'rotate-180')}
						aria-hidden="true"
					/>
				</Popover.Trigger>
				<Popover.Portal>
					<Popover.Content
						side="bottom"
						sideOffset={24}
						class="dropdown-panel glass border-border shadow-soft-lg z-50 w-[720px] rounded-xl border p-3"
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
									<a
										href={entry.href}
										aria-current={isActive(entry.href) ? 'page' : undefined}
										onclick={() => (isSolutionsOpen = false)}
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
									</a>
								{/each}
							</div>
						{/each}
					</Popover.Content>
				</Popover.Portal>
			</Popover.Root>

			<Popover.Root bind:open={isAssistantsOpen}>
				<Popover.Trigger
					bind:ref={navItemEls[3]}
					data-pressable
					aria-current={isActivePrefix('/assistants') ? 'page' : undefined}
					class={cn(
						'relative flex cursor-pointer items-center gap-1 rounded-full px-4 py-2 text-sm font-medium transition-colors',
						isActivePrefix('/assistants')
							? 'text-foreground'
							: 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
					)}
				>
					{m.website_nav_assistants()}
					<ChevronDown
						class={cn('h-3.5 w-3.5 transition-transform', isAssistantsOpen && 'rotate-180')}
						aria-hidden="true"
					/>
				</Popover.Trigger>
				<Popover.Portal>
					<Popover.Content
						side="bottom"
						sideOffset={24}
						class="dropdown-panel glass border-border shadow-soft-lg z-50 w-[720px] rounded-xl border p-3"
					>
						<div class="grid grid-cols-3 gap-1">
							{#each ASSISTANT_ROLES as role (role.slug)}
								{@const roleMsgs = websiteRoleMessages(role.i18nKey)}
								<a
									href={`/assistants/${role.slug}`}
									aria-current={isActive(`/assistants/${role.slug}`) ? 'page' : undefined}
									onclick={() => (isAssistantsOpen = false)}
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
								</a>
							{/each}
						</div>
					</Popover.Content>
				</Popover.Portal>
			</Popover.Root>

			<a
				bind:this={navItemEls[4]}
				href="/pricing"
				aria-current={isActive('/pricing') ? 'page' : undefined}
				data-pressable
				class={cn(
					'relative rounded-full px-4 py-2 text-sm font-medium transition-colors',
					isActive('/pricing') ? 'text-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted/50'
				)}
			>
				{m.website_nav_pricing()}
			</a>
		</div>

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
	</nav>
</header>
