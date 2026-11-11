<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { workspaceRoleLabel } from '#lib/i18n/lookups-dashboard.js';
	import { optimisticPatchItem } from '#lib/utils/optimistic.js';
	import {
		createInvite,
		deleteInvite,
		listInvites,
		listWorkspaceMembers,
		removeMember,
		updateMemberRole
	} from '#lib/api/generated/index.js';
	import type {
		WorkspaceMemberResponse as WorkspaceMember,
		InviteResponse as WorkspaceInvite,
		WorkspaceRoleEnum as WorkspaceRole
	} from '#lib/api/generated/index.js';
	import { toast } from 'svelte-sonner';
	import { Button } from '#lib/components/ui/button/index.js';
	import { EmailInput } from '#lib/components/ui/email-input/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { RowActions } from '#lib/components/ui/row-actions/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '#lib/components/ui/card/index.js';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow
	} from '#lib/components/ui/table/index.js';
	import { SkeletonTable } from '#lib/components/ui/skeleton/index.js';
	import { Dialog } from '#lib/components/ui/dialog/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { SegmentedControl } from '#lib/components/ui/segmented-control/index.js';
	import { SectionEmpty } from '#lib/components/ui/empty-state/index.js';
	import { applySortDirection, formatDate, getErrorMessage, toggleSort, type SortDirection } from '#lib/utils/index.js';
	import { createCopyFeedback } from '#lib/utils/copy-feedback.svelte.js';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { LoadError } from '#lib/components/ui/load-error/index.js';
	import { Users, UserPlus, Plus, Check, Copy, Trash2 } from '@lucide/svelte';

	let {
		currentUser,
		isOwner,
		isAdmin
	}: {
		currentUser: {
			id: string;
			email: string;
			workspace_role: string;
		} | null;
		isOwner: boolean;
		isAdmin: boolean;
	} = $props();

	type TeamSection = 'members' | 'invites';
	let activeTeamSection = $state<TeamSection>('members');

	const membersLoad = createResource((signal) => listWorkspaceMembers({ signal, throwOnError: true }), {
		onError: () => m.errors_loadingdata(),
		toast: true
	});

	let members = $derived(membersLoad.data ?? []);

	type MemberSortColumn = 'email' | 'role' | 'joined';
	let memberSortColumn = $state<MemberSortColumn | null>(null);
	let memberSortDirection = $state<SortDirection>('asc');

	function handleMemberSort(column: MemberSortColumn) {
		const result = toggleSort(memberSortColumn, memberSortDirection, column, ['joined']);
		memberSortColumn = result.column;
		memberSortDirection = result.direction;
	}

	type InviteSortColumn = 'role' | 'uses' | 'expires';
	let inviteSortColumn = $state<InviteSortColumn | null>(null);
	let inviteSortDirection = $state<SortDirection>('asc');

	function handleInviteSort(column: InviteSortColumn) {
		const result = toggleSort(inviteSortColumn, inviteSortDirection, column, ['expires']);
		inviteSortColumn = result.column;
		inviteSortDirection = result.direction;
	}

	const sortedInvites = $derived.by(() => {
		if (!inviteSortColumn) return invites;
		return [...invites].sort((a, b) => {
			let comparison = 0;
			switch (inviteSortColumn) {
				case 'role':
					comparison = a.role.localeCompare(b.role);
					break;
				case 'uses':
					comparison = a.uses - b.uses;
					break;
				case 'expires':
					comparison = (a.expires_at ?? '').localeCompare(b.expires_at ?? '');
					break;
			}
			return applySortDirection(comparison, inviteSortDirection);
		});
	});

	const sortedMembers = $derived.by(() => {
		if (!memberSortColumn) return members;
		return [...members].sort((a, b) => {
			let comparison = 0;
			switch (memberSortColumn) {
				case 'email':
					comparison = a.email.localeCompare(b.email);
					break;
				case 'role':
					comparison = a.workspace_role.localeCompare(b.workspace_role);
					break;
				case 'joined':
					comparison = a.created_at.localeCompare(b.created_at);
					break;
			}
			return applySortDirection(comparison, memberSortDirection);
		});
	});
	let memberActionInProgress = $state<string | null>(null);

	let showRemoveMemberDialog = $state(false);
	let pendingRemoveMemberId = $state<string | null>(null);
	let pendingRemoveMemberEmail = $state('');

	let invites = $state<WorkspaceInvite[]>([]);
	let showCreateInvite = $state(false);
	let newInviteRole = $state<WorkspaceRole>('member');
	let newInviteExpiry = $state(7);
	let newInviteMaxUses = $state<number | null>(null);
	let newInviteEmail = $state('');
	let inviteActionInProgress = $state<string | null>(null);
	let lastCreatedInviteCode = $state<string | null>(null);

	const roleOptions = $derived([
		{ value: 'owner', label: m.settings_role_owner() },
		{ value: 'admin', label: m.settings_role_admin() },
		{ value: 'member', label: m.settings_role_member() },
		{ value: 'viewer', label: m.settings_role_viewer() }
	]);
	const inviteRoleOptions = $derived([
		{ value: 'member', label: m.settings_role_member() },
		{ value: 'admin', label: m.settings_role_admin() },
		{ value: 'viewer', label: m.settings_role_viewer() }
	]);
	const inviteExpiryOptions = $derived([
		{ value: '1', label: `1 ${m.settings_day()}` },
		{ value: '7', label: `7 ${m.time_days()}` },
		{ value: '30', label: `30 ${m.time_days()}` }
	]);

	const invitesLoad = createResource(
		async () => {
			invites = await listInvites({ throwOnError: true });
		},
		{ onError: () => m.errors_loadingdata() }
	);

	$effect(() => {
		if (activeTeamSection === 'members' && membersLoad.data === null && !membersLoad.isLoading && !membersLoad.error) {
			void membersLoad.run();
		} else if (
			activeTeamSection === 'invites' &&
			invitesLoad.data === null &&
			!invitesLoad.isLoading &&
			!invitesLoad.error
		) {
			void invitesLoad.run();
		}
	});

	$effect(() => {
		if (invitesLoad.error) toast.error(invitesLoad.error);
	});

	async function handleUpdateMemberRole(memberId: string, newRole: WorkspaceRole) {
		memberActionInProgress = memberId;
		try {
			await optimisticPatchItem(
				() => members,
				(next) => (members = next),
				(mem) => mem.id === memberId,
				{ workspace_role: newRole },
				() => updateMemberRole({ path: { user_id: memberId }, body: { role: newRole }, throwOnError: true })
			);
			toast.success(m.settings_memberroleupdated());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			memberActionInProgress = null;
		}
	}

	function handleRemoveMember(memberId: string, memberEmail: string) {
		pendingRemoveMemberId = memberId;
		pendingRemoveMemberEmail = memberEmail;
		showRemoveMemberDialog = true;
	}

	async function confirmRemoveMember() {
		if (!pendingRemoveMemberId) return;
		const memberId = pendingRemoveMemberId;
		showRemoveMemberDialog = false;
		pendingRemoveMemberId = null;
		pendingRemoveMemberEmail = '';
		memberActionInProgress = memberId;
		try {
			await removeMember({ path: { user_id: memberId }, throwOnError: true });
			await membersLoad.refresh();
			toast.success(m.settings_memberremoved());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			memberActionInProgress = null;
		}
	}

	const createInviteAction = createResource(
		async () => {
			const emailToSend = newInviteEmail.trim() || null;
			const invite = await createInvite({
				body: {
					role: newInviteRole,
					expires_in_days: newInviteExpiry,
					max_uses: newInviteMaxUses,
					email: emailToSend
				},
				throwOnError: true
			});
			invites = [...invites, invite];
			lastCreatedInviteCode = invite.code;

			newInviteRole = 'member';
			newInviteExpiry = 7;
			newInviteMaxUses = null;
			newInviteEmail = '';

			if (emailToSend) {
				toast.success(m.settings_invitesenttoemail({ email: emailToSend }));
			} else {
				toast.success(m.settings_invitecreated());
			}
		},
		{ onError: (err) => getErrorMessage(err, m.errors_generic()), toast: true }
	);

	async function handleCreateInvite(e: SubmitEvent) {
		e.preventDefault();
		await createInviteAction.run();
	}

	async function handleDeleteInvite(inviteId: string) {
		inviteActionInProgress = inviteId;
		try {
			await deleteInvite({ path: { invite_id: inviteId }, throwOnError: true });
			invites = invites.filter((i) => i.id !== inviteId);
			toast.success(m.settings_invitedeleted());
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_generic()));
		} finally {
			inviteActionInProgress = null;
		}
	}

	const copyFeedback = createCopyFeedback();

	async function copyInviteLink(code: string) {
		await copyFeedback.copy(`${window.location.origin}/join?invite=${code}`, code);
	}

	function getRoleBadgeVariant(role: string): 'default' | 'secondary' | 'outline' | 'destructive' {
		switch (role) {
			case 'owner':
				return 'default';
			case 'admin':
				return 'secondary';
			default:
				return 'outline';
		}
	}
</script>

<div class="space-y-6">
	<SegmentedControl
		segments={[
			{ id: 'members', label: m.settings_members(), icon: Users },
			...(isAdmin ? [{ id: 'invites', label: m.settings_invites(), icon: UserPlus }] : [])
		]}
		value={activeTeamSection}
		onchange={(id) => (activeTeamSection = id as TeamSection)}
		class="w-fit"
	/>

	{#if activeTeamSection === 'members'}
		<Card>
			<CardHeader>
				<CardTitle>{m.settings_teammembers()}</CardTitle>
				{#if membersLoad.data}
					<CardDescription>{m.settings_teammembersdesc({ count: members.length })}</CardDescription>
				{:else if !membersLoad.error}
					<div class="skeleton-shimmer h-5 w-56 max-w-full rounded-sm" aria-hidden="true"></div>
				{/if}
			</CardHeader>
			<CardContent>
				{#if membersLoad.isLoading}
					<SkeletonTable columns={4} />
				{:else if membersLoad.error}
					<LoadError onRetry={() => membersLoad.run()} />
				{:else if members.length === 0}
					<SectionEmpty icon={Users} title={m.settings_nomembers()} />
				{:else}
					{#snippet memberActionControls(member: WorkspaceMember, selectClass: string)}
						<Select
							value={member.workspace_role}
							options={roleOptions}
							disabled={memberActionInProgress === member.id}
							onchange={(v) => handleUpdateMemberRole(member.id, v as WorkspaceRole)}
							class={selectClass}
						/>
						<RowActions
							actions={[
								{
									label: m.settings_remove(),
									icon: Trash2,
									kind: 'destructive',
									busy: memberActionInProgress === member.id,
									onclick: () => handleRemoveMember(member.id, member.email)
								}
							]}
						/>
					{/snippet}

					<div class="grid grid-cols-1 gap-3 md:hidden">
						{#each members as member (member.id)}
							{@const isCurrentUser = member.id === currentUser?.id}
							<Card>
								<CardContent class="p-4">
									<div class="flex items-start justify-between gap-3">
										<div class="min-w-0 flex-1">
											<p class="truncate font-medium">{member.email}</p>
											<div class="mt-1 flex flex-wrap items-center gap-2">
												<Badge variant={getRoleBadgeVariant(member.workspace_role)}>
													{workspaceRoleLabel(member.workspace_role)}
												</Badge>
												{#if isCurrentUser}
													<Badge variant="outline">{m.settings_you()}</Badge>
												{/if}
											</div>
											<p class="text-muted-foreground mt-1 text-xs">
												{formatDate(member.created_at)}
											</p>
										</div>
									</div>
									{#if isOwner && !isCurrentUser}
										<div class="mt-3 flex items-center gap-2 border-t pt-3">
											{@render memberActionControls(member, 'h-8 flex-1 py-1 text-sm')}
										</div>
									{/if}
								</CardContent>
							</Card>
						{/each}
					</div>
					<div class="hidden overflow-x-auto md:block">
						<Table>
							<TableHeader>
								<TableRow>
									<SortableTableHead
										column="email"
										label={m.settings_memberemail()}
										sortColumn={memberSortColumn}
										sortDirection={memberSortDirection}
										ontoggle={handleMemberSort}
									/>
									<SortableTableHead
										column="role"
										label={m.settings_memberrole()}
										sortColumn={memberSortColumn}
										sortDirection={memberSortDirection}
										ontoggle={handleMemberSort}
									/>
									<SortableTableHead
										column="joined"
										label={m.settings_memberjoined()}
										sortColumn={memberSortColumn}
										sortDirection={memberSortDirection}
										ontoggle={handleMemberSort}
									/>
									{#if isOwner}
										<TableHead class="text-right">{m.common_actions()}</TableHead>
									{/if}
								</TableRow>
							</TableHeader>
							<TableBody>
								{#each sortedMembers as member (member.id)}
									{@const isCurrentUser = member.id === currentUser?.id}
									<TableRow>
										<TableCell class="font-medium">
											{member.email}
											{#if isCurrentUser}
												<Badge variant="outline" class="ml-2">{m.settings_you()}</Badge>
											{/if}
										</TableCell>
										<TableCell>
											<Badge variant={getRoleBadgeVariant(member.workspace_role)}>
												{workspaceRoleLabel(member.workspace_role)}
											</Badge>
										</TableCell>
										<TableCell>{formatDate(member.created_at)}</TableCell>
										{#if isOwner}
											<TableCell class="text-right">
												{#if !isCurrentUser}
													<div class="flex justify-end gap-2">
														{@render memberActionControls(member, 'h-8 w-32 py-1 text-sm')}
													</div>
												{:else}
													<span class="text-muted-foreground text-sm">—</span>
												{/if}
											</TableCell>
										{/if}
									</TableRow>
								{/each}
							</TableBody>
						</Table>
					</div>
				{/if}
			</CardContent>
		</Card>
	{/if}

	{#if activeTeamSection === 'invites' && isAdmin}
		<Card>
			<CardHeader class="flex-col items-stretch gap-3 space-y-0 sm:flex-row sm:items-start sm:justify-between">
				<div class="space-y-1.5">
					<CardTitle>{m.settings_invitestitle()}</CardTitle>
					<CardDescription>{m.settings_invitesdesc()}</CardDescription>
				</div>
				<Button onclick={() => (showCreateInvite = true)}>
					<Plus class="mr-2 h-4 w-4" />
					{m.settings_createinvite()}
				</Button>
			</CardHeader>
			<CardContent>
				{#if invitesLoad.isLoading}
					<SkeletonTable columns={4} />
				{:else if invitesLoad.error}
					<LoadError onRetry={() => invitesLoad.run()} />
				{:else if invites.length === 0}
					<SectionEmpty icon={UserPlus} title={m.settings_noinvites()} description={m.settings_noinvitesdesc()} />
				{:else}
					<div class="overflow-x-auto">
						<Table>
							<TableHeader>
								<TableRow>
									<TableHead>{m.settings_invitecode()}</TableHead>
									<SortableTableHead
										column="role"
										label={m.settings_inviterole()}
										sortColumn={inviteSortColumn}
										sortDirection={inviteSortDirection}
										ontoggle={handleInviteSort}
									/>
									<SortableTableHead
										column="uses"
										label={m.settings_inviteuses()}
										sortColumn={inviteSortColumn}
										sortDirection={inviteSortDirection}
										ontoggle={handleInviteSort}
									/>
									<SortableTableHead
										column="expires"
										label={m.settings_inviteexpires()}
										sortColumn={inviteSortColumn}
										sortDirection={inviteSortDirection}
										ontoggle={handleInviteSort}
									/>
									<TableHead class="text-right">{m.common_actions()}</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{#each sortedInvites as invite (invite.id)}
									<TableRow>
										<TableCell>
											<code class="bg-muted rounded-sm px-2 py-1 font-mono text-sm">{invite.code}</code>
										</TableCell>
										<TableCell>
											<Badge variant={getRoleBadgeVariant(invite.role)}>
												{workspaceRoleLabel(invite.role)}
											</Badge>
										</TableCell>
										<TableCell>
											{invite.uses}{invite.max_uses ? ` / ${invite.max_uses}` : ''}
										</TableCell>
										<TableCell>
											{#if invite.expires_at}
												{formatDate(invite.expires_at)}
											{:else}
												<Badge variant="outline">{m.settings_noexpiry()}</Badge>
											{/if}
										</TableCell>
										<TableCell class="text-right">
											<RowActions
												actions={[
													{
														label: m.common_copylink(),
														feedback: copyFeedback.isCopied(invite.code) ? m.common_copied() : undefined,
														icon: copyFeedback.isCopied(invite.code) ? Check : Copy,
														onclick: () => copyInviteLink(invite.code)
													},
													{
														label: m.common_delete(),
														icon: Trash2,
														kind: 'destructive',
														busy: inviteActionInProgress === invite.id,
														onclick: () => handleDeleteInvite(invite.id)
													}
												]}
											/>
										</TableCell>
									</TableRow>
								{/each}
							</TableBody>
						</Table>
					</div>
				{/if}
			</CardContent>
		</Card>

		<Dialog
			bind:open={showCreateInvite}
			title={lastCreatedInviteCode ? m.settings_inviteready() : m.settings_inviteteammember()}
			onOpenChange={(open) => {
				if (!open) lastCreatedInviteCode = null;
			}}
		>
			{#if lastCreatedInviteCode}
				<div class="text-center">
					<div class="bg-success/10 mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-full">
						<Check class="text-success-700 h-6 w-6" />
					</div>
					<p class="text-muted-foreground mb-4 text-sm">{m.settings_invitereadydesc()}</p>

					<div class="bg-muted/60 mb-4 rounded-xl p-4">
						<p class="text-muted-foreground mb-1 text-xs tracking-wide uppercase">
							{m.settings_invitelink()}
						</p>
						<code class="text-foreground text-sm break-all"
							>{window.location.origin}/join?invite={lastCreatedInviteCode}</code
						>
					</div>

					<div class="flex gap-2">
						<Button
							variant="outline"
							class="flex-1"
							onclick={() => {
								showCreateInvite = false;
								lastCreatedInviteCode = null;
							}}
						>
							{m.common_done()}
						</Button>
						<Button
							class="flex-1"
							onclick={() => {
								if (lastCreatedInviteCode) copyInviteLink(lastCreatedInviteCode);
							}}
						>
							{#if lastCreatedInviteCode && copyFeedback.isCopied(lastCreatedInviteCode)}
								<Check class="mr-2 h-4 w-4" />
								{m.common_copied()}
							{:else}
								<Copy class="mr-2 h-4 w-4" />
								{m.common_copylink()}
							{/if}
						</Button>
					</div>
				</div>
			{:else}
				<form onsubmit={handleCreateInvite} class="space-y-4">
					<div class="space-y-2">
						<Label for="inviteEmail">{m.settings_inviteemail()}</Label>
						<EmailInput
							id="inviteEmail"
							autocomplete="off"
							enterkeyhint="send"
							bind:value={newInviteEmail}
							placeholder={m.settings_inviteemailplaceholder()}
							disabled={createInviteAction.isLoading}
						/>
						<p class="text-muted-foreground text-sm">{m.settings_inviteemaildesc()}</p>
					</div>

					<div class="space-y-2">
						<Label for="inviteRole">{m.settings_inviterole()}</Label>
						<Select
							id="inviteRole"
							bind:value={newInviteRole}
							options={inviteRoleOptions}
							disabled={createInviteAction.isLoading}
						/>
					</div>

					<div class="space-y-4">
						<div class="grid grid-cols-2 gap-4">
							<div class="space-y-2">
								<Label for="inviteExpiry">{m.settings_inviteexpiry()}</Label>
								<Select
									id="inviteExpiry"
									value={String(newInviteExpiry)}
									options={inviteExpiryOptions}
									disabled={createInviteAction.isLoading}
									onchange={(v) => (newInviteExpiry = Number(v))}
								/>
							</div>
							<div class="space-y-2">
								<Label for="inviteMaxUses">{m.settings_invitemaxuses()}</Label>
								<Input
									id="inviteMaxUses"
									type="number"
									min="1"
									bind:value={newInviteMaxUses}
									placeholder={m.settings_unlimited()}
									disabled={createInviteAction.isLoading}
								/>
							</div>
						</div>
					</div>

					<ActionGroup layout="stack" class="pt-4 sm:justify-end">
						<Button type="submit" disabled={createInviteAction.isLoading}>
							{#if createInviteAction.isLoading}
								<Spinner size="sm" class="mr-2" />
							{/if}
							{#if newInviteEmail.trim()}
								{m.settings_sendinvite()}
							{:else}
								{m.settings_createlink()}
							{/if}
						</Button>
						<Button
							variant="outline"
							type="button"
							onclick={() => (showCreateInvite = false)}
							disabled={createInviteAction.isLoading}
						>
							{m.common_cancel()}
						</Button>
					</ActionGroup>
				</form>
			{/if}
		</Dialog>
	{/if}
</div>

<ConfirmDialog
	bind:open={showRemoveMemberDialog}
	title={m.settings_removemember_title()}
	description={m.settings_confirmremovemember({ email: pendingRemoveMemberEmail })}
	loading={memberActionInProgress !== null}
	onConfirm={confirmRemoveMember}
/>
