<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mDashboard from '$lib/i18n/messages-dashboard';
	const m = { ...mShared, ...mDashboard };
	import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '$lib/components/ui/card';
	import { Input } from '$lib/components/ui/input';
	import { Label } from '$lib/components/ui/label';
	import { Textarea } from '$lib/components/ui/textarea';
	import { Avatar } from '$lib/components/ui/avatar';
	import { Alert } from '$lib/components/ui/alert';
	import { Check, UsersRound } from '@lucide/svelte';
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
			<CardTitle>{m.teams_title()}</CardTitle>
			<CardDescription>{m.teams_form_carddesc()}</CardDescription>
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
		<CardContent>
			{#if assistants.length === 0}
				<p class="text-muted-foreground text-sm">{m.teams_form_noassistants()}</p>
			{:else}
				<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
					{#each assistants as assistant (assistant.id)}
						{@const selected = memberIds.includes(assistant.id)}
						<button
							type="button"
							onclick={() => toggleMember(assistant.id)}
							{disabled}
							aria-pressed={selected}
							class="group relative flex min-w-0 items-center gap-3 rounded-lg border p-3 text-left transition-colors {selected
								? 'border-primary bg-primary/5 ring-primary/20 ring-2'
								: 'border-input hover:border-primary/50'}"
						>
							<Avatar name={assistant.name} seed={assistant.id} size="sm" />
							<div class="min-w-0 flex-1">
								<p class="truncate text-sm font-medium">{assistant.name}</p>
								{#if assistant.description}
									<p class="text-muted-foreground truncate text-xs">{assistant.description}</p>
								{/if}
								{#if selected && assistant.id === entryAssistantId}
									<span class="text-primary text-xs font-medium">{m.teams_form_entrybadge()}</span>
								{:else if assistant.team_id && assistant.team_id !== currentTeamId}
									<span class="text-warning-700 text-xs">{m.teams_form_inotherteam()}</span>
								{/if}
							</div>
							{#if selected}
								<div class="bg-primary text-primary-foreground absolute top-2 right-2 rounded-full p-1">
									<Check class="h-3 w-3" strokeWidth={3} />
								</div>
							{/if}
						</button>
					{/each}
				</div>
				<p class="text-muted-foreground mt-4 flex items-center gap-1.5 text-sm">
					<UsersRound class="h-4 w-4" />
					{m.teams_memberscount({ count: memberIds.length })}
				</p>

				{#if membersWithoutKnowledge.length > 0}
					<Alert variant="info" class="mt-4 space-y-2">
						<p class="font-medium">{m.teams_form_noknowledge()}</p>
						<p>{m.teams_form_noknowledgehint()}</p>
						<ul class="space-y-1">
							{#each membersWithoutKnowledge as member (member.id)}
								<li>
									<a
										href="/dashboard/assistants/{member.id}"
										class="focus-visible:ring-ring inline-flex min-w-0 items-center rounded-sm wrap-anywhere underline underline-offset-4 focus-visible:ring-2 focus-visible:outline-none pointer-coarse:min-h-11"
										>{member.name}</a
									>
								</li>
							{/each}
						</ul>
					</Alert>
				{/if}

				{#if members.length > 0}
					<div class="mt-6 space-y-2 border-t pt-4">
						<Label>{m.teams_form_entry()}</Label>
						<p class="text-muted-foreground text-xs">{m.teams_form_entryhint()}</p>
						<div class="mt-2 space-y-1">
							{#each members as member (member.id)}
								<label
									class="flex cursor-pointer items-center gap-3 rounded-lg border p-2.5 transition-colors {entryAssistantId ===
									member.id
										? 'border-primary bg-primary/5'
										: 'border-input hover:bg-muted/50'}"
								>
									<input
										type="radio"
										name="team-entry"
										value={member.id}
										checked={entryAssistantId === member.id}
										onchange={() => (entryAssistantId = member.id)}
										{disabled}
										class="accent-primary"
									/>
									<Avatar name={member.name} seed={member.id} size="sm" />
									<span class="min-w-0 flex-1 truncate text-sm font-medium">{member.name}</span>
								</label>
							{/each}
						</div>
					</div>
				{/if}
			{/if}
		</CardContent>
	</Card>
</div>
