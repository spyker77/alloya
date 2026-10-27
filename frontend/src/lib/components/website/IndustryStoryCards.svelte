<script lang="ts">
	import { websiteVerticalMessages } from '#lib/i18n/lookups-website.js';
	import { getRoleBySlug } from '#lib/data/assistant-roles.js';
	import { INDUSTRY_STORIES } from '#lib/data/conversation-stories.js';
	import type { IndustryVertical } from '#lib/data/industry-verticals.js';
	import ConversationStory from './ConversationStory.svelte';
	import TagBadge from './TagBadge.svelte';

	let { vertical }: { vertical: IndustryVertical } = $props();
	const msgs = $derived(websiteVerticalMessages(vertical.i18nKey));
	const story = $derived(INDUSTRY_STORIES[vertical.slug]);
	const role = $derived(getRoleBySlug(vertical.relevantRoles[0]));
</script>

{#if msgs && role}
	{#key vertical.slug}
		{@const first = msgs.usecases[0]}
		<div
			id="call-request"
			data-story-card
			class="surface border-surface-border shadow-soft grid scroll-mt-28 items-center gap-4 overflow-hidden rounded-3xl border p-6 sm:gap-8 sm:p-10 lg:grid-cols-[0.85fr_1.15fr] lg:p-12"
		>
			<div class="max-w-lg">
				<TagBadge icon={role.icon} label={first.label()} size="sm" class="mb-4" />
				<h3 class="text-foreground text-2xl font-bold tracking-tight text-balance sm:text-3xl">{first.title()}</h3>
				<p class="text-muted-foreground mt-4 text-base leading-relaxed sm:text-lg">{first.description()}</p>
			</div>
			<ConversationStory example={story.examples[0]} image={story.image} featured={true} />
		</div>
		<div class="@container mt-6">
			<div class="grid gap-6 @6xl:grid-cols-3">
				{#each story.examples.slice(1) as example, i (i)}
					{@const useCase = msgs.usecases[i + 1]}
					<article
						data-story-card
						class="surface border-surface-border shadow-soft grid overflow-hidden rounded-2xl border @xl:grid-cols-2 @xl:items-center @6xl:row-span-3 @6xl:grid-cols-1 @6xl:grid-rows-subgrid @6xl:items-start"
					>
						<div class="px-6 pt-6 @xl:px-8 @xl:pt-8"><ConversationStory {example} image={null} featured={false} /></div>
						<div
							class="px-6 pt-3 pb-6 @xl:px-8 @xl:py-8 @6xl:row-span-2 @6xl:grid @6xl:grid-rows-subgrid @6xl:gap-2 @6xl:pt-3"
						>
							<h3 class="text-foreground text-lg font-semibold">{useCase.title()}</h3>
							<p class="text-muted-foreground mt-2 text-sm leading-relaxed @6xl:mt-0">{useCase.description()}</p>
						</div>
					</article>
				{/each}
			</div>
		</div>
	{/key}
{/if}
