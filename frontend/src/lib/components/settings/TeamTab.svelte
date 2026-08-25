<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { workspaceRoleLabel } from '$lib/i18n/lookups-dashboard';
	import { optimisticPatchItem } from '$lib/utils/optimistic';
	import {
		createInvite,
		deleteInvite,
		listInvites,
		listWorkspaceMembers,
		removeMember,
		updateMemberRole
	} from '$lib/api/generated';
	import type {
		WorkspaceMemberResponse as WorkspaceMember,
		InviteResponse as WorkspaceInvite,
		WorkspaceRoleEnum as WorkspaceRole
	} from '$lib/api/generated';
	import { toast } from 'svelte-sonner';
	import { Button } from '$lib/components/ui/button';
	import { EmailInput } from '$lib/components/ui/email-input';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Select } from '$lib/components/ui/select';
	import { Badge } from '$lib/components/ui/badge';
	import { RowActions } from '$lib/components/ui/row-actions';
	import { Spinner } from '$lib/components/ui/spinner';
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import {
		SortableTableHead,
		Table,
		TableBody,
		TableCell,
		TableHead,
		TableHeader,
		TableRow
	} from '$lib/components/ui/table';
	import { SkeletonTable } from '$lib/components/ui/skeleton';
	import { Dialog } from '$lib/components/ui/dialog';
	import { ConfirmDialog } from '$lib/components/ui/confirm-dialog';
	import { SegmentedControl } from '$lib/components/ui/segmented-control';
	import { SectionEmpty } from '$lib/components/ui/empty-state';
	import { formatDate, getErrorMessage, toggleSort, type SortDirection } from '$lib/utils';
	import { createCopyFeedback } from '$lib/utils/copy-feedback.svelte';
	import { createResource } from '$lib/utils/resource.svelte';
	import { LoadError } from '$lib/components/ui/load-error';
	import { Users, UserPlus, Plus, Check, Copy, Trash2 } from 'lucide-svelte';

	// Props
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

	// Team sub-section state
	type TeamSection = 'members' | 'invites';
	let activeTeamSection = $state<TeamSection>('members');

	// Members state
	let members = $state<WorkspaceMember[]>([]);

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
			return inviteSortDirection === 'asc' ? comparison : -comparison;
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
			return memberSortDirection === 'asc' ? comparison : -comparison;
		});
	});
	// Per-row action — keyed by member id, so stays ad-hoc rather than createResource.
	let memberActionInProgress = $state<string | null>(null);

	// Remove member confirmation dialog state
	let showRemoveMemberDialog = $state(false);
	let pendingRemoveMemberId = $state<string | null>(null);
	let pendingRemoveMemberEmail = $state('');

	// Invites state
	let invites = $state<WorkspaceInvite[]>([]);
	let showCreateInvite = $state(false);
	let newInviteRole = $state<WorkspaceRole>('member');
	let newInviteExpiry = $state(7);
	let newInviteMaxUses = $state<number | null>(null);
	let newInviteEmail = $state('');
	let inviteActionInProgress = $state<string | null>(null);
	let lastCreatedInviteCode = $state<string | null>(null);

	// Select options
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

	const membersLoad = createResource(
		async () => {
			members = await listWorkspaceMembers({ throwOnError: true });
		},
		{ onError: () => m.errors_loadingdata() }
	);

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
		if (membersLoad.error) toast.error(membersLoad.error);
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
		{ onError: (err) => getErrorMessage(err, m.errors_generic()) }
	);

	$effect(() => {
		if (createInviteAction.error) toast.error(createInviteAction.error);
	});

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
	<!-- Team Sub-tabs -->
	<SegmentedControl
		segments={[
			{ id: 'members', label: m.settings_members(), icon: Users },
			...(isAdmin ? [{ id: 'invites', label: m.settings_invites(), icon: UserPlus }] : [])
		]}
		value={activeTeamSection}
		onchange={(id) => (activeTeamSection = id as TeamSection)}
		class="w-fit"
	/>

	<!-- Members Section -->
	{#if activeTeamSection === 'members'}
		<Card>
			<CardHeader>
				<CardTitle>{m.settings_teammembers()}</CardTitle>
				<CardDescription>{m.settings_teammembersdesc({ count: members.length })}</CardDescription>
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

					<!-- Mobile card view -->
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
					<!-- Desktop table view -->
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

	<!-- Invites Section -->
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
											<div class="flex justify-end gap-2">
												<Button variant="outline" size="sm" onclick={() => copyInviteLink(invite.code)}>
													{copyFeedback.isCopied(invite.code) ? m.common_copied() : m.common_copy()}
												</Button>
												<Button
													variant="destructive"
													size="sm"
													disabled={inviteActionInProgress === invite.id}
													onclick={() => handleDeleteInvite(invite.id)}
												>
													{#if inviteActionInProgress === invite.id}
														<Spinner size="sm" />
													{:else}
														{m.common_delete()}
													{/if}
												</Button>
											</div>
										</TableCell>
									</TableRow>
								{/each}
							</TableBody>
						</Table>
					</div>
				{/if}
			</CardContent>
		</Card>

		<!-- Create Invite Modal -->
		<Dialog
			bind:open={showCreateInvite}
			title={lastCreatedInviteCode ? m.settings_inviteready() : m.settings_inviteteammember()}
			onOpenChange={(open) => {
				if (!open) lastCreatedInviteCode = null;
			}}
		>
			{#if lastCreatedInviteCode}
				<!-- Success State -->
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
				<!-- Form State -->
				<form onsubmit={handleCreateInvite} class="space-y-4">
					<!-- Email Field (Primary) -->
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

					<!-- Role Selection -->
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

					<div class="flex justify-end gap-2 pt-4">
						<Button
							variant="outline"
							type="button"
							onclick={() => (showCreateInvite = false)}
							disabled={createInviteAction.isLoading}
						>
							{m.common_cancel()}
						</Button>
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
					</div>
				</form>
			{/if}
		</Dialog>
	{/if}
</div>

<!-- Remove Member Confirmation Dialog -->
<ConfirmDialog
	bind:open={showRemoveMemberDialog}
	title={m.settings_confirmremovemember({ email: pendingRemoveMemberEmail })}
	description={m.settings_confirmremovemember({ email: pendingRemoveMemberEmail })}
	loading={memberActionInProgress !== null}
	onConfirm={confirmRemoveMember}
/>
