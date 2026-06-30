<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Command } from 'bits-ui';
	import { goto } from '$app/navigation';
	import { tick } from 'svelte';
	import { listAssistants, listCalls } from '$lib/api/generated';
	import { collectPaged } from '$lib/utils/paginate';
	import { theme } from '$lib/stores/theme.svelte';
	import { auth } from '$lib/stores/auth.svelte';
	import {
		Search,
		LayoutDashboard,
		BookOpen,
		Calendar,
		Users,
		Phone,
		Activity,
		Settings,
		Plus,
		LogOut,
		ArrowRight
	} from 'lucide-svelte';
	import { ThemeIcon } from '$lib/components/ui/theme';

	import { resolveLabel, isToggleShortcut, isCloseShortcut, type CommandItem } from './helpers';

	let open = $state(false);
	let search = $state('');
	let assistantItems = $state<CommandItem[]>([]);
	let recentCallItems = $state<CommandItem[]>([]);
	let loadingEntities = $state(false);
	let inputEl = $state<HTMLInputElement | null>(null);

	// Static navigation commands — mirrors the sidebar's navItems pattern
	// with labelKey for i18n and keywords for fuzzy search.
	const navigationCommands: CommandItem[] = [
		{
			id: 'nav-dashboard',
			label: () => m.nav_dashboard(),
			group: 'navigation',
			keywords: ['home', 'overview', 'analytics', 'stats'],
			icon: LayoutDashboard,
			href: '/dashboard'
		},
		{
			id: 'nav-knowledge',
			label: () => m.nav_knowledge(),
			group: 'navigation',
			keywords: ['docs', 'documents', 'files', 'upload', 'knowledge base'],
			icon: BookOpen,
			href: '/dashboard/knowledge'
		},
		{
			id: 'nav-campaigns',
			label: () => m.nav_campaigns(),
			group: 'navigation',
			keywords: ['outbound', 'batch', 'contacts', 'bulk'],
			icon: Calendar,
			href: '/dashboard/campaigns'
		},
		{
			id: 'nav-assistants',
			label: () => m.nav_assistants(),
			group: 'navigation',
			keywords: ['agents', 'bots', 'ai', 'manage'],
			icon: Users,
			href: '/dashboard/assistants'
		},
		{
			id: 'nav-calls',
			label: () => m.nav_calls(),
			group: 'navigation',
			keywords: ['history', 'log', 'transcripts', 'recordings'],
			icon: Phone,
			href: '/dashboard/calls'
		},
		{
			id: 'nav-live',
			label: () => m.nav_live(),
			group: 'navigation',
			keywords: ['monitor', 'real-time', 'active', 'realtime'],
			icon: Activity,
			href: '/dashboard/live'
		},
		{
			id: 'nav-settings',
			label: () => m.nav_settings(),
			group: 'navigation',
			keywords: ['account', 'team', 'billing', 'api', 'keys', 'phone numbers', 'config', 'preferences'],
			icon: Settings,
			href: '/dashboard/settings'
		}
	];

	// Static action commands
	const actionCommands: CommandItem[] = $derived([
		{
			id: 'action-new-assistant',
			label: () => m.commandpalette_actions_newassistant(),
			group: 'actions',
			keywords: ['add', 'hire', 'new', 'bot', 'agent'],
			icon: Plus,
			href: '/dashboard/assistants/new'
		},
		{
			id: 'action-new-campaign',
			label: () => m.commandpalette_actions_newcampaign(),
			group: 'actions',
			keywords: ['add', 'new', 'outbound', 'batch'],
			icon: Plus,
			href: '/dashboard/campaigns/new'
		},
		{
			id: 'action-toggle-theme',
			label: () => m.commandpalette_actions_toggletheme(),
			group: 'actions',
			keywords: ['dark', 'light', 'mode', 'theme', 'appearance'],
			icon: ThemeIcon,
			action: () => {
				theme.toggle();
			}
		},
		{
			id: 'action-logout',
			label: () => m.nav_logout(),
			group: 'actions',
			keywords: ['sign out', 'exit', 'leave'],
			icon: LogOut,
			action: () => {
				auth.logout();
			}
		}
	]);

	// Load dynamic entities when the palette opens
	async function loadEntities() {
		if (assistantItems.length > 0 || loadingEntities) return;
		loadingEntities = true;
		try {
			const [assistants, callsResponse] = await Promise.all([
				collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
				listCalls({ query: { page: 1, page_size: 10 }, throwOnError: true })
			]);

			assistantItems = assistants.map((a) => ({
				id: `assistant-${a.id}`,
				label: a.name,
				group: 'assistants' as const,
				keywords: [a.language, a.voice, a.description ?? '', 'assistant', 'agent'],
				icon: Users,
				href: `/dashboard/assistants/${a.id}`,
				subtitle: a.description ?? a.language
			}));

			recentCallItems = callsResponse.items.map((c) => ({
				id: `call-${c.id}`,
				label: c.called_number || c.outgoing_number,
				group: 'recent_calls' as const,
				keywords: [c.status, c.direction, c.call_sid ?? '', 'call'],
				icon: Phone,
				href: `/dashboard/calls/${c.id}`,
				subtitle: `${c.direction} · ${c.status} · ${c.duration ? `${Math.round(c.duration)}s` : '0s'}`
			}));
		} catch {
			// Silent fail — palette still works with static commands
		} finally {
			loadingEntities = false;
		}
	}

	function handleKeydown(e: KeyboardEvent) {
		if (isToggleShortcut(e)) {
			e.preventDefault();
			open = !open;
		}
		if (isCloseShortcut(e, open)) {
			e.preventDefault();
			open = false;
			search = '';
		}
	}

	function handleSelect(item: CommandItem) {
		open = false;
		search = '';
		if (item.action) {
			item.action();
		} else if (item.href) {
			goto(item.href);
		}
	}

	$effect(() => {
		if (open) {
			loadEntities();
			document.body.style.overflow = 'hidden';
			tick().then(() => inputEl?.focus());
		} else {
			document.body.style.overflow = '';
		}
	});
</script>

<svelte:document onkeydown={handleKeydown} />

<!-- Backdrop -->
{#if open}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		class="glass-overlay fixed inset-0 z-[100]"
		onclick={() => {
			open = false;
			search = '';
		}}
	>
		<!-- svelte-ignore a11y_click_events_have_key_events -->
		<!-- svelte-ignore a11y_interactive_supports_focus -->
		<div
			class="fixed inset-0 z-[101] flex items-start justify-center pt-[env(safe-area-inset-top)] sm:inset-auto sm:top-[20%] sm:left-1/2 sm:w-full sm:max-w-lg sm:-translate-x-1/2 sm:px-4"
			onclick={(e) => e.stopPropagation()}
			role="dialog"
			aria-modal="true"
			aria-label={m.commandpalette_title()}
		>
			<Command.Root
				class="glass border-border flex h-full w-full flex-col overflow-hidden sm:h-auto sm:rounded-xl sm:border sm:shadow-soft-lg"
				shouldFilter={true}
				loop={true}
			>
				<!-- Input -->
				<div class="border-border flex items-center gap-3 border-b px-4">
					<Search class="text-muted-foreground h-5 w-5 shrink-0 sm:h-4 sm:w-4" />
					<Command.Input
						placeholder={m.commandpalette_placeholder()}
						class="placeholder:text-muted-foreground flex h-14 w-full border-0 bg-transparent text-base focus-visible:ring-0 focus-visible:outline-none sm:h-12 sm:text-sm"
						bind:value={search}
						bind:ref={inputEl}
					/>
					<button
						onclick={() => {
							open = false;
							search = '';
						}}
						class="text-muted-foreground hover:text-foreground rounded-md px-2 py-1 text-xs font-medium sm:hidden"
					>
						{m.commandpalette_footer_close()}
					</button>
					<kbd
						class="bg-muted text-muted-foreground pointer-events-none hidden h-5 items-center gap-1 rounded-sm border px-1.5 font-mono text-[10px] font-medium sm:inline-flex"
					>
						ESC
					</kbd>
				</div>

				<!-- Results -->
				<Command.List class="flex-1 overflow-y-auto p-2 sm:max-h-80">
					<Command.Empty class="text-muted-foreground py-8 text-center text-sm">
						{m.commandpalette_noresults()}
					</Command.Empty>

					<!-- Navigation -->
					<Command.Group>
						<Command.GroupHeading class="text-muted-foreground px-2 pt-2 pb-1.5 text-xs font-medium">
							{m.commandpalette_groups_navigation()}
						</Command.GroupHeading>
						<Command.GroupItems>
							{#each navigationCommands as item (item.id)}
								<Command.Item
									value={resolveLabel(item)}
									keywords={item.keywords}
									onSelect={() => handleSelect(item)}
									class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-lg px-2 py-3 text-sm transition-colors sm:py-2.5"
								>
									{#if item.icon}
										<item.icon class="text-muted-foreground h-4 w-4 shrink-0" />
									{/if}
									<span>{resolveLabel(item)}</span>
								</Command.Item>
							{/each}
						</Command.GroupItems>
					</Command.Group>

					<!-- Assistants -->
					{#if assistantItems.length > 0}
						<Command.Separator class="bg-border -mx-2 my-1.5 h-px" />
						<Command.Group>
							<Command.GroupHeading class="text-muted-foreground px-2 pt-2 pb-1.5 text-xs font-medium">
								{m.commandpalette_groups_assistants()}
							</Command.GroupHeading>
							<Command.GroupItems>
								{#each assistantItems as item (item.id)}
									<Command.Item
										value={resolveLabel(item)}
										keywords={item.keywords}
										onSelect={() => handleSelect(item)}
										class="group data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-lg px-2 py-2.5 text-sm transition-colors"
									>
										{#if item.icon}
											<item.icon class="text-muted-foreground h-4 w-4 shrink-0" />
										{/if}
										<div class="flex min-w-0 flex-1 flex-col">
											<span class="truncate">{item.label}</span>
											{#if item.subtitle}
												<span class="text-muted-foreground truncate text-xs">{item.subtitle}</span>
											{/if}
										</div>
										<ArrowRight
											class="text-muted-foreground h-3 w-3 shrink-0 opacity-0 group-data-[selected]:opacity-100"
										/>
									</Command.Item>
								{/each}
							</Command.GroupItems>
						</Command.Group>
					{/if}

					<!-- Recent Calls -->
					{#if recentCallItems.length > 0}
						<Command.Separator class="bg-border -mx-2 my-1.5 h-px" />
						<Command.Group>
							<Command.GroupHeading class="text-muted-foreground px-2 pt-2 pb-1.5 text-xs font-medium">
								{m.commandpalette_groups_recentcalls()}
							</Command.GroupHeading>
							<Command.GroupItems>
								{#each recentCallItems as item (item.id)}
									<Command.Item
										value={resolveLabel(item)}
										keywords={item.keywords}
										onSelect={() => handleSelect(item)}
										class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-lg px-2 py-3 text-sm transition-colors sm:py-2.5"
									>
										{#if item.icon}
											<item.icon class="text-muted-foreground h-4 w-4 shrink-0" />
										{/if}
										<div class="flex min-w-0 flex-1 flex-col">
											<span class="truncate font-mono text-xs">{item.label}</span>
											{#if item.subtitle}
												<span class="text-muted-foreground truncate text-xs">{item.subtitle}</span>
											{/if}
										</div>
									</Command.Item>
								{/each}
							</Command.GroupItems>
						</Command.Group>
					{/if}

					<!-- Actions -->
					<Command.Separator class="bg-border -mx-2 my-1.5 h-px" />
					<Command.Group>
						<Command.GroupHeading class="text-muted-foreground px-2 pt-2 pb-1.5 text-xs font-medium">
							{m.commandpalette_groups_actions()}
						</Command.GroupHeading>
						<Command.GroupItems>
							{#each actionCommands as item (item.id)}
								<Command.Item
									value={resolveLabel(item)}
									keywords={item.keywords}
									onSelect={() => handleSelect(item)}
									class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-lg px-2 py-3 text-sm transition-colors sm:py-2.5"
								>
									{#if item.icon}
										<item.icon class="text-muted-foreground h-4 w-4 shrink-0" />
									{/if}
									<span>{resolveLabel(item)}</span>
								</Command.Item>
							{/each}
						</Command.GroupItems>
					</Command.Group>
				</Command.List>

				<!-- Footer — hidden on mobile (no physical keyboard) -->
				<div
					class="border-border text-muted-foreground hidden items-center justify-between border-t px-4 py-2 text-xs sm:flex"
				>
					<div class="flex items-center gap-3">
						<span class="flex items-center gap-1">
							<kbd class="bg-muted rounded-sm border px-1 py-0.5 font-mono text-[10px]">↑↓</kbd>
							{m.commandpalette_footer_navigate()}
						</span>
						<span class="flex items-center gap-1">
							<kbd class="bg-muted rounded-sm border px-1 py-0.5 font-mono text-[10px]">↵</kbd>
							{m.commandpalette_footer_select()}
						</span>
					</div>
					<span class="flex items-center gap-1">
						<kbd class="bg-muted rounded-sm border px-1 py-0.5 font-mono text-[10px]">esc</kbd>
						{m.commandpalette_footer_close()}
					</span>
				</div>
			</Command.Root>
		</div>
	</div>
{/if}
