<script lang="ts">
	import { websiteRoleMessages } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { cn } from '$lib/utils';
	import TileCard from './TileCard.svelte';
	import type { AssistantRole } from '$lib/data/assistant-roles';

	interface Props {
		roles: AssistantRole[];
	}

	let { roles }: Props = $props();
</script>

<div class="mx-auto grid max-w-4xl grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-4">
	{#each roles as role (role.slug)}
		{@const msgs = websiteRoleMessages(role.i18nKey)}
		<TileCard
			href={localizeHref(`/assistants/${role.slug}`)}
			label={msgs?.name() ?? role.slug}
			description={msgs?.tagline()}
		>
			{#snippet tile()}
				<div class={cn('flex h-12 w-12 items-center justify-center rounded-xl text-white', role.colorClass)}>
					<role.icon class="h-6 w-6" aria-hidden="true" />
				</div>
			{/snippet}
		</TileCard>
	{/each}
</div>
