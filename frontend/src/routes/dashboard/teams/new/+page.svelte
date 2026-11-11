<script lang="ts">
	import { ActionGroup } from '#lib/components/ui/action-group/index.js';
	import * as mShared from '#lib/i18n/messages-shared.js';
	import * as mDashboard from '#lib/i18n/messages-dashboard.js';
	const m = { ...mShared, ...mDashboard };
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import { applyTeamTemplate, createTeam } from '#lib/api/generated/index.js';
	import type { TeamCreate, TeamTemplateResponse } from '#lib/api/generated/index.js';
	import {
		Building2,
		Dumbbell,
		GraduationCap,
		Plane,
		Scale,
		Scissors,
		ShoppingCart,
		Stethoscope,
		Users,
		Wrench
	} from '@lucide/svelte';
	import type { IconComponent } from '#lib/types.js';
	import DashboardPageMeta from '#lib/components/DashboardPageMeta.svelte';
	import PageHeader from '#lib/components/ui/page-header/page-header.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '#lib/components/ui/card/index.js';
	import { TeamForm } from '#lib/components/team-form/index.js';
	import { getErrorMessage } from '#lib/utils/index.js';
	import { onMount } from 'svelte';
	import { createResource } from '#lib/utils/resource.svelte.js';
	import { trackUnsaved } from '#lib/stores/unsaved-changes.svelte.js';

	let { data } = $props();

	let name = $state('');
	let description = $state('');
	let memberIds = $state<string[]>([]);
	let entryAssistantId = $state<string | null>(null);
	let applyingId = $state<string | null>(null);

	const unsavedTracker = trackUnsaved('team-new', () => ({
		name,
		description,
		memberIds: [...memberIds],
		entryAssistantId
	}));
	onMount(() => unsavedTracker.capture());

	const TEMPLATE_ICONS: Record<string, IconComponent> = {
		stethoscope: Stethoscope,
		wrench: Wrench,
		'building-2': Building2,
		'shopping-cart': ShoppingCart,
		scissors: Scissors,
		scale: Scale,
		dumbbell: Dumbbell,
		'graduation-cap': GraduationCap,
		plane: Plane
	};

	async function applyTemplate(template: TeamTemplateResponse) {
		if (applyingId) return;
		applyingId = template.id;
		try {
			const created = await applyTeamTemplate({
				path: { template_id: template.id },
				body: {},
				throwOnError: true
			});
			unsavedTracker.release();
			toast.success(m.toasts_teamfromtemplate());
			goto(`/dashboard/teams/${created.id}`);
		} catch (err) {
			toast.error(getErrorMessage(err, m.errors_failedtocreate()));
			applyingId = null;
		}
	}

	const createAction = createResource(
		async () => {
			const payload: TeamCreate = {
				name,
				description: description || null,
				member_ids: memberIds,
				entry_assistant_id: entryAssistantId
			};
			await createTeam({ body: payload, throwOnError: true });
			unsavedTracker.release();
			toast.success(m.toasts_teamcreated());
			goto('/dashboard/teams');
		},
		{ onError: (err) => getErrorMessage(err, m.errors_failedtocreate()), toast: true }
	);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!name.trim()) {
			toast.error(m.errors_validationerror());
			return;
		}
		await createAction.run();
	}
</script>

<DashboardPageMeta title={m.teams_new_title()} />

<div class="space-y-6">
	<PageHeader backHref="/dashboard/teams" title={m.teams_new_title()} />

	<Card>
		<CardHeader>
			<CardTitle>{m.teams_templates_title()}</CardTitle>
			<CardDescription>{m.teams_templates_description()}</CardDescription>
		</CardHeader>
		<CardContent>
			<div class="grid gap-4 @xl:grid-cols-2 @4xl:grid-cols-3">
				{#each data.templates as template (template.id)}
					{@const Icon = TEMPLATE_ICONS[template.icon] ?? Users}
					<button
						type="button"
						onclick={() => applyTemplate(template)}
						disabled={applyingId !== null}
						class="group card-interactive border-input hover:border-primary/50 relative flex flex-col items-start rounded-lg border p-4 text-left disabled:cursor-not-allowed disabled:opacity-60"
					>
						<div
							class="bg-muted text-muted-foreground group-hover:bg-primary/10 group-hover:text-primary mb-3 flex h-10 w-10 items-center justify-center rounded-full"
						>
							{#if applyingId === template.id}
								<Spinner class="h-5 w-5" />
							{:else}
								<Icon class="h-5 w-5" />
							{/if}
						</div>
						<h4 class="font-medium">{template.name}</h4>
						<p class="text-muted-foreground mt-1 line-clamp-2 text-sm">{template.description}</p>
						<p class="text-muted-foreground/70 mt-2 text-xs">
							{m.teams_memberscount({ count: template.members.length })}
						</p>
					</button>
				{/each}
			</div>
		</CardContent>
	</Card>

	<div class="flex items-center gap-3">
		<div class="bg-border h-px flex-1"></div>
		<span class="text-muted-foreground text-sm">{m.teams_orcreatemanually()}</span>
		<div class="bg-border h-px flex-1"></div>
	</div>

	<form onsubmit={handleSubmit} novalidate class="space-y-6">
		<TeamForm
			bind:name
			bind:description
			bind:memberIds
			bind:entryAssistantId
			assistants={data.assistants}
			disabled={createAction.isLoading}
		/>

		<ActionGroup layout="stack">
			<Button type="submit" disabled={createAction.isLoading}>
				{#if createAction.isLoading}
					<Spinner />
				{/if}
				{m.teams_createteam()}
			</Button>
			<Button variant="outline" href="/dashboard/teams" disabled={createAction.isLoading}>
				{m.common_cancel()}
			</Button>
		</ActionGroup>
	</form>
</div>
