<script lang="ts">
	import * as m from '$lib/i18n/messages';
	import { websiteRoleMessages } from '$lib/i18n/lookups.js';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { cn } from '$lib/utils';
	import { CircleCheck } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import RoleGrid from '$lib/components/website/RoleGrid.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import { ASSISTANT_ROLES, getRoleBySlug } from '$lib/data/assistant-roles';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	const role = $derived(data.role);
	const roleMsgs = $derived(websiteRoleMessages(role.i18nKey));
	// Related roles: resolved from co-occurrence data in assistant-roles.ts
	const relatedRoles = $derived(
		role.relatedRoles.map((slug) => getRoleBySlug(slug)).filter(Boolean) as typeof ASSISTANT_ROLES
	);

	const pageTitle = $derived(`${roleMsgs?.name()} · ${m.meta_titlesuffix()}`);
	const pageDesc = $derived(roleMsgs?.metaDescription());

	const breadcrumbJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		// Each ListItem MUST have `item` (URL) — only the final entry may omit it,
		// but adding it silences GSC's recommendation. No /assistants index route
		// exists, so we don't include a phantom intermediate.
		itemListElement: [
			{ '@type': 'ListItem', position: 1, name: m.website_nav_home(), item: `${page.url.origin}/` },
			{
				'@type': 'ListItem',
				position: 2,
				name: roleMsgs?.name() ?? role.slug,
				item: `${page.url.origin}${page.url.pathname}`
			}
		]
	});
</script>

<PageMeta title={pageTitle} description={pageDesc ?? ''} />
<JsonLd value={breadcrumbJsonLd} />

<!-- Hero -->
<section aria-label={m.website_sections_rolehero()} class="pb-16 sm:pb-20">
	<div class="website-container pt-16 sm:pt-32 lg:pt-40">
		<div class="mx-auto max-w-3xl text-center">
			<!-- Role icon -->
			<div
				class={cn(
					'shadow-soft-lg mx-auto flex h-20 w-20 items-center justify-center rounded-2xl text-white',
					role.colorClass
				)}
			>
				<role.icon class="h-10 w-10" aria-hidden="true" />
			</div>

			<!-- Title -->
			<h1 class="text-foreground mt-6 text-3xl font-extrabold tracking-tight sm:text-4xl lg:text-5xl">
				{websiteRoleMessages(role.i18nKey)?.name()}
			</h1>

			<!-- Tagline -->
			<p class="text-muted-foreground mx-auto mt-4 max-w-2xl text-lg sm:text-xl">
				{websiteRoleMessages(role.i18nKey)?.tagline()}
			</p>
		</div>
	</div>
</section>

<!-- Description & Use Cases -->
<section aria-label={m.website_sections_aboutthisrole()} class="pb-20 sm:pb-28 lg:pb-32">
	<div class="website-container">
		<div class="mx-auto max-w-3xl">
			<div class="glass relative rounded-2xl p-8 sm:p-10">
				<div class="bg-primary/10 absolute -inset-[1px] -z-10 rounded-2xl" aria-hidden="true"></div>

				<h2 class="text-foreground text-xl font-bold sm:text-2xl">
					{websiteRoleMessages(role.i18nKey)?.aboutTitle()}
				</h2>
				<p class="text-muted-foreground mt-3 text-base leading-relaxed">
					{websiteRoleMessages(role.i18nKey)?.aboutDescription()}
				</p>

				<!-- Key Features -->
				<div class="mt-8">
					<h3 class="text-foreground text-lg font-semibold">
						{m.website_assistants_keyfeatures()}
					</h3>
					<ul class="mt-4 space-y-3">
						{#each websiteRoleMessages(role.i18nKey)?.features ?? [] as featureFn, idx (idx)}
							<li class="flex items-start gap-3">
								<CircleCheck class="text-success mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
								<span class="text-muted-foreground text-sm">
									{featureFn()}
								</span>
							</li>
						{/each}
					</ul>
				</div>
			</div>
		</div>
	</div>
</section>

<!-- Related Roles -->
<section aria-label={m.website_sections_relatedroles()} class="py-20 sm:py-28 lg:py-32">
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_assistants_relatedroles_title()}{/snippet}
		</SectionHeading>

		<RoleGrid roles={relatedRoles} />
	</div>
</section>

<!-- CTA with navigation buttons -->
<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	label={m.website_sections_trythisrole()}
	class="py-12 sm:py-16"
	primaryHref={localizeHref('/pricing')}
/>
