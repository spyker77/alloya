<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { Avatar } from '$lib/components/ui/avatar';
	import { Button } from '$lib/components/ui/button';
	import { Select } from '$lib/components/ui/select';
	import { ArrowUpRight, Check, UsersRound } from '@lucide/svelte';
	import type { AssistantResponse } from '$lib/api/generated';

	interface Props {
		name: string;
		description: string;
		memberIds: string[];
		entryAssistantId: string | null;
		assistants: AssistantResponse[];
		currentTeamId?: string | null;
		disabled?: boolean;
	}

	let {
		name = $bindable(''),
		description = $bindable(''),
		memberIds = $bindable([]),
		entryAssistantId = $bindable(null),
		assistants,
		currentTeamId = null,
		disabled = false
	}: Props = $props();

	const members = $derived(assistants.filter((a) => memberIds.includes(a.id)));
	const membersWithoutKnowledge = $derived(members.filter((member) => member.knowledge_documents.length === 0));

	$effect(() => {
		if (entryAssistantId && !memberIds.includes(entryAssistantId)) {
			entryAssistantId = memberIds[0] ?? null;
		} else if (!entryAssistantId && memberIds.length > 0) {
			entryAssistantId = memberIds[0];
		}
	});

	function toggleMember(id: string) {
		if (disabled) return;
		memberIds = memberIds.includes(id) ? memberIds.filter((x) => x !== id) : [...memberIds, id];
	}
</script>

<div class="space-y-6">
	<Card>
		<CardHeader>
			<CardTitle>{m.teams_form_basicinfo()}</CardTitle>
		</CardHeader>
		<CardContent class="space-y-4">
			<div class="grid gap-2">
				<Label for="team-name">{m.teams_form_name()}</Label>
				<Input
					id="team-name"
					bind:value={name}
					placeholder={m.teams_form_nameplaceholder()}
					maxlength={255}
					{disabled}
					required
				/>
			</div>
			<div class="grid gap-2">
				<Label for="team-description">{m.teams_form_description()}</Label>
				<Textarea
					id="team-description"
					bind:value={description}
					placeholder={m.teams_form_descriptionplaceholder()}
					rows={2}
					{disabled}
				/>
			</div>
		</CardContent>
	</Card>

	<Card>
		<CardHeader>
			<CardTitle>{m.teams_form_members()}</CardTitle>
			<CardDescription>{m.teams_form_membershint()}</CardDescription>
		</CardHeader>
		<CardContent class="@container">
			{#if assistants.length === 0}
				<p class="text-muted-foreground text-sm">{m.teams_form_noassistants()}</p>
			{:else}
				<div class="grid gap-3 @2xl:grid-cols-2 @4xl:grid-cols-3">
					{#each assistants as assistant (assistant.id)}
						{@const selected = memberIds.includes(assistant.id)}
						<div
							class="flex min-w-0 items-center gap-1 rounded-lg border pr-1 {selected
								? 'border-primary bg-primary/5'
								: 'border-input'}"
						>
							<button
								type="button"
								onclick={() => toggleMember(assistant.id)}
								{disabled}
								aria-pressed={selected}
								class="hover:bg-muted/50 focus-visible:ring-ring duration-fast flex min-w-0 flex-1 items-center gap-3 rounded-full p-3 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none disabled:opacity-50 motion-reduce:transition-none"
							>
								<Avatar name={assistant.name} seed={assistant.id} size="sm" />
								<div class="min-w-0 flex-1">
									<p class="truncate text-sm font-medium">{assistant.name}</p>
									{#if assistant.description}
										<p class="text-muted-foreground truncate text-xs">{assistant.description}</p>
									{/if}
									{#if selected && assistant.id === entryAssistantId}
										<p class="text-primary text-xs font-medium">{m.teams_form_entrybadge()}</p>
									{/if}
									{#if assistant.team_id && assistant.team_id !== currentTeamId}
										<p class="text-warning-700 text-xs">{m.teams_form_inotherteam()}</p>
									{/if}
									{#if selected && assistant.knowledge_documents.length === 0}
										<p class="text-muted-foreground text-xs">{m.teams_form_noknowledge()}</p>
									{/if}
								</div>
								{#if selected}
									<Check class="text-primary h-4 w-4 shrink-0" />
								{/if}
							</button>
							<Button
								variant="ghost"
								size="icon"
								href="/dashboard/assistants/{assistant.id}"
								aria-label={m.teams_form_profile({ name: assistant.name })}
								title={m.teams_form_profile({ name: assistant.name })}
								class="shrink-0"
							>
								<ArrowUpRight />
							</Button>
						</div>
					{/each}
				</div>
				<p class="text-muted-foreground mt-4 flex items-center gap-1.5 text-sm">
					<UsersRound class="h-4 w-4" />
					{m.teams_memberscount({ count: memberIds.length })}
				</p>

				{#if membersWithoutKnowledge.length > 0}
					<p class="text-muted-foreground mt-3 text-xs">{m.teams_form_noknowledgehint()}</p>
				{/if}

				{#if members.length > 0}
					<div class="mt-6 space-y-2 border-t pt-4">
						<Label for="team-entry">{m.teams_form_entry()}</Label>
						<Select
							id="team-entry"
							value={entryAssistantId ?? ''}
							options={members.map((member) => ({ value: member.id, label: member.name }))}
							onchange={(id) => (entryAssistantId = id)}
							aria-describedby="team-entry-hint"
							{disabled}
						/>
						<p id="team-entry-hint" class="text-muted-foreground text-xs">{m.teams_form_entryhint()}</p>
					</div>
				{/if}
			{/if}
		</CardContent>
	</Card>
</div>
