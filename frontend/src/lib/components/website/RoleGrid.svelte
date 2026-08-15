<script lang="ts">
	import { websiteRoleMessages } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { cn } from '$lib/utils';
	import type { AssistantRole } from '$lib/data/assistant-roles';

	interface Props {
		roles: AssistantRole[];
	}

	let { roles }: Props = $props();
</script>

<div class="mx-auto grid max-w-4xl grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-4">
	{#each roles as role (role.slug)}
		<a
			href={localizeHref(`/assistants/${role.slug}`)}
			data-pressable
			class="glass group hover:shadow-soft-sm duration-slow flex flex-col items-center gap-3 rounded-xl p-5 text-center transition-[transform,box-shadow] hover:-translate-y-0.5"
		>
			<div class={cn('flex h-12 w-12 items-center justify-center rounded-xl text-white', role.colorClass)}>
				<role.icon class="h-6 w-6" aria-hidden="true" />
			</div>
			<p class="text-foreground text-sm font-semibold">
				{websiteRoleMessages(role.i18nKey)?.name()}
			</p>
			<p class="text-muted-foreground line-clamp-2 text-xs">
				{websiteRoleMessages(role.i18nKey)?.tagline()}
			</p>
		</a>
	{/each}
</div>
