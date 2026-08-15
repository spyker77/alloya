<script lang="ts">
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { websiteRoleMessages } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { page } from '$app/state';
	import { CircleCheck } from 'lucide-svelte';
	import PageMeta from '$lib/components/website/PageMeta.svelte';
	import SectionHeading from '$lib/components/website/SectionHeading.svelte';
	import CtaSection from '$lib/components/website/CtaSection.svelte';
	import RoleGrid from '$lib/components/website/RoleGrid.svelte';
	import Section from '$lib/components/website/Section.svelte';
	import PageHero from '$lib/components/website/PageHero.svelte';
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
<PageHero
	title={websiteRoleMessages(role.i18nKey)?.name() ?? ''}
	subtitle={websiteRoleMessages(role.i18nKey)?.tagline() ?? ''}
/>

<!-- Description & Use Cases -->
<Section pad="bottom" ariaLabel={m.website_sections_aboutthisrole()}>
	<div class="website-container">
		<div class="mx-auto max-w-3xl">
			<div class="glass shadow-soft-lg rounded-3xl p-8 sm:p-12">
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
								<CircleCheck class="text-success-700 mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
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
</Section>

<!-- Related Roles -->
<Section ariaLabel={m.website_sections_relatedroles()}>
	<div class="website-container">
		<SectionHeading>
			{#snippet title()}{m.website_assistants_relatedroles_title()}{/snippet}
		</SectionHeading>

		<RoleGrid roles={relatedRoles} />
	</div>
</Section>

<!-- CTA with navigation buttons -->
<CtaSection
	title={m.website_pricing_alt_title()}
	subtitle={m.website_pricing_alt_subtitle()}
	compact
	label={m.website_sections_trythisrole()}
	primaryHref={localizeHref('/pricing')}
/>
