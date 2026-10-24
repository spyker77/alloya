<script lang="ts">
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { Command, Dialog } from 'bits-ui';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import { listAssistants, listCalls } from '#lib/api/generated/index.js';
	import { collectPaged } from '#lib/utils/paginate.js';
	import { callCounterparty } from '#lib/utils/index.js';
	import { theme } from '#lib/stores/theme.svelte.js';
	import { auth } from '#lib/stores/auth.svelte.js';
	import { Search, Users, Phone, LogOut, ArrowRight } from '@lucide/svelte';
	import { ThemeIcon } from '#lib/components/ui/theme/index.js';

	import { resolveLabel, type CommandItem } from './helpers';
	import { isCommandPaletteShortcut } from '#lib/utils/shortcuts.js';
	import { ALL_NAV_ENTRIES, CREATE_ACTIONS } from '#lib/data/dashboard-nav.js';

	let open = $state(false);
	let search = $state('');
	let assistantItems = $state<CommandItem[]>([]);
	let recentCallItems = $state<CommandItem[]>([]);
	let loadingEntities = $state(false);
	let inputEl = $state<HTMLInputElement | null>(null);

	const navigationCommands: CommandItem[] = ALL_NAV_ENTRIES.map((entry) => ({
		id: `nav-${entry.href.split('/').pop() || 'dashboard'}`,
		label: entry.label,
		group: 'navigation',
		keywords: entry.keywords,
		icon: entry.icon,
		href: entry.href
	}));

	const actionCommands: CommandItem[] = $derived([
		...CREATE_ACTIONS.map((entry) => ({
			id: `action-new-${entry.href.split('/').at(-2)}`,
			label: entry.label,
			group: 'actions' as const,
			keywords: entry.keywords,
			icon: entry.icon,
			href: entry.href
		})),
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
				keywords: [a.voice, a.description ?? '', 'assistant', 'agent'],
				icon: Users,
				href: `/dashboard/assistants/${a.id}`,
				subtitle: a.description ?? a.voice
			}));

			recentCallItems = callsResponse.items.map((c) => ({
				id: `call-${c.id}`,
				label: callCounterparty(c),
				group: 'recent_calls' as const,
				keywords: [c.status, c.direction, c.call_sid ?? '', 'call'],
				icon: Phone,
				href: `/dashboard/calls/${c.id}`,
				subtitle: `${c.direction} · ${c.status} · ${c.duration ? `${Math.round(c.duration)}s` : '0s'}`
			}));
		} catch {
		} finally {
			loadingEntities = false;
		}
	}

	function handleKeydown(e: KeyboardEvent) {
		if (isCommandPaletteShortcut(e)) {
			e.preventDefault();
			open = !open;
		}
	}

	function handleOpenChange(value: boolean) {
		open = value;
		if (value) {
			loadEntities();
		} else {
			search = '';
		}
	}

	function handleSelect(item: CommandItem) {
		open = false;
		if (item.action) {
			item.action();
		} else if (item.href) {
			goto(item.href);
		}
	}

	function isCurrentDestination(href?: string): boolean {
		if (!href) return false;
		return page.url.pathname === href || (href !== '/dashboard' && page.url.pathname.startsWith(href));
	}
</script>

<svelte:document onkeydown={handleKeydown} />

<Dialog.Root bind:open onOpenChange={handleOpenChange}>
	<Dialog.Portal>
		<Dialog.Overlay
			class="glass-overlay data-[state=open]:animate-overlay-in data-[state=closed]:animate-overlay-out fixed inset-0 z-[100]"
		/>
		<Dialog.Content
			class="fixed inset-0 z-[101] flex items-start justify-center pt-[env(safe-area-inset-top)] pr-[env(safe-area-inset-right)] pb-[env(safe-area-inset-bottom)] pl-[env(safe-area-inset-left)] sm:top-[max(20dvh,env(safe-area-inset-top))] sm:right-[env(safe-area-inset-right)] sm:bottom-auto sm:left-[env(safe-area-inset-left)] sm:mx-auto sm:max-h-[calc(100dvh-max(20dvh,env(safe-area-inset-top))-max(1rem,env(safe-area-inset-bottom)))] sm:max-w-lg sm:px-4 sm:py-0"
			onOpenAutoFocus={(e) => {
				e.preventDefault();
				tick().then(() => inputEl?.focus());
			}}
		>
			<Dialog.Title class="sr-only">{m.commandpalette_title()}</Dialog.Title>
			<Command.Root
				class="glass border-border sm:shadow-soft-lg flex h-full max-h-full min-h-0 w-full flex-col overflow-hidden sm:h-auto sm:max-h-[inherit] sm:rounded-xl sm:border"
				shouldFilter={true}
				loop={true}
			>
				<div class="border-border flex shrink-0 items-center gap-3 border-b px-4">
					<Search class="text-muted-foreground h-5 w-5 shrink-0 sm:h-4 sm:w-4" />
					<Command.Input
						placeholder={m.commandpalette_placeholder()}
						class="placeholder:text-muted-foreground flex h-14 w-full border-0 bg-transparent text-base focus-visible:ring-0 focus-visible:outline-none sm:h-12 sm:text-sm"
						bind:value={search}
						bind:ref={inputEl}
					/>
					<button
						type="button"
						onclick={() => (open = false)}
						class="text-muted-foreground hover:text-foreground shrink-0 rounded-full px-2 py-1 text-xs font-medium pointer-coarse:min-h-11 pointer-coarse:min-w-11 pointer-fine:sm:hidden"
					>
						{m.commandpalette_footer_close()}
					</button>
					<kbd
						class="bg-muted text-muted-foreground pointer-events-none hidden h-5 items-center gap-1 rounded-sm border px-1.5 font-mono text-[10px] font-medium pointer-fine:sm:inline-flex"
					>
						ESC
					</kbd>
				</div>

				<Command.List class="min-h-0 flex-1 overflow-y-auto p-2 sm:max-h-80">
					<Command.Empty class="text-muted-foreground py-8 text-center text-sm">
						{m.commandpalette_noresults()}
					</Command.Empty>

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
									aria-current={isCurrentDestination(item.href) ? 'page' : undefined}
									class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-full px-2 py-3 text-sm transition-colors sm:py-2.5 pointer-coarse:min-h-11"
								>
									{#if item.icon}
										<item.icon class="text-muted-foreground h-4 w-4 shrink-0" />
									{/if}
									<span>{resolveLabel(item)}</span>
								</Command.Item>
							{/each}
						</Command.GroupItems>
					</Command.Group>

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
										class="group data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-full px-2 py-2.5 text-sm transition-colors pointer-coarse:min-h-11"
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
										class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-full px-2 py-3 text-sm transition-colors sm:py-2.5 pointer-coarse:min-h-11"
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
									class="data-[selected]:bg-muted data-[selected]:text-foreground flex cursor-pointer items-center gap-3 rounded-full px-2 py-3 text-sm transition-colors sm:py-2.5 pointer-coarse:min-h-11"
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

				<div
					class="border-border text-muted-foreground hidden shrink-0 items-center justify-between border-t px-4 py-2 text-xs pointer-fine:sm:flex"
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
		</Dialog.Content>
	</Dialog.Portal>
</Dialog.Root>
