<script lang="ts">
	import * as m from '$lib/i18n/messages-website';
	import { websiteRoleMessages, websiteVerticalMessages } from '$lib/i18n/lookups-website';
	import { localizeHref } from '$lib/i18n/runtime';
	import { Logo } from '$lib/components/ui/logo';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';
</script>

<footer class="border-border bg-surface-0 border-t">
	<div class="website-container py-12">
		<div class="flex flex-col gap-10 xl:flex-row xl:justify-between">
			<!-- Logo & Tagline -->
			<div class="flex flex-col items-center gap-3 md:items-start">
				<Logo href={localizeHref('/')} />
				<p class="text-muted-foreground text-sm">
					{m.website_footer_tagline()}
				</p>
			</div>

			<!-- Nav columns -->
			<div class="grid grid-cols-1 gap-10 sm:grid-cols-2 lg:grid-cols-4">
				<!-- Product column -->
				<nav aria-label={m.website_footer_productcolumn()} class="flex flex-col items-center gap-1 md:items-start">
					<p class="text-foreground mb-2 text-xs font-semibold tracking-wider uppercase">
						{m.website_footer_productcolumn()}
					</p>
					<a
						href={localizeHref('/platform')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_platform()}
					</a>
					<a
						href={localizeHref('/pricing')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_pricing()}
					</a>
					<a
						href={localizeHref('/mcp')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_mcp()}
					</a>
					<!-- NOTE: Do not localize this link -->
					<a
						href="/docs"
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_api()}
					</a>
				</nav>

				<!-- Solutions column -->
				<nav aria-label={m.website_nav_solutions()} class="flex flex-col items-center gap-1 md:items-start">
					<p class="text-foreground mb-2 text-xs font-semibold tracking-wider uppercase">
						{m.website_nav_solutions()}
					</p>
					{#each INDUSTRY_VERTICALS as v (v.slug)}
						<a
							href={localizeHref(`/solutions/${v.slug}`)}
							class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
						>
							{websiteVerticalMessages(v.i18nKey)?.navLabel()}
						</a>
					{/each}
				</nav>

				<!-- Assistants column -->
				<nav aria-label={m.website_nav_assistants()} class="flex flex-col items-center gap-1 md:items-start">
					<p class="text-foreground mb-2 text-xs font-semibold tracking-wider uppercase">
						{m.website_nav_assistants()}
					</p>
					{#each ASSISTANT_ROLES as role (role.slug)}
						<a
							href={localizeHref(`/assistants/${role.slug}`)}
							class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
						>
							{websiteRoleMessages(role.i18nKey)?.name()}
						</a>
					{/each}
				</nav>

				<!-- Company column -->
				<nav aria-label={m.website_footer_companycolumn()} class="flex flex-col items-center gap-1 md:items-start">
					<p class="text-foreground mb-2 text-xs font-semibold tracking-wider uppercase">
						{m.website_footer_companycolumn()}
					</p>
					<a
						href={localizeHref('/about')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_about()}
					</a>
					<a
						href={localizeHref('/contacts')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_contacts()}
					</a>
					<a
						href={localizeHref('/partners')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_nav_partners()}
					</a>
					<a
						href={localizeHref('/partner-agreement')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_footer_partneragreement()}
					</a>
					<a
						href={localizeHref('/terms')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_footer_terms()}
					</a>
					<a
						href={localizeHref('/privacy')}
						class="text-muted-foreground hover:text-foreground inline-block px-1 py-1.5 text-sm transition-colors"
					>
						{m.website_footer_privacy()}
					</a>
				</nav>
			</div>
		</div>

		<!-- Bottom Bar -->
		<div class="border-border mt-8 flex flex-col items-center gap-3 border-t pt-8 sm:flex-row sm:justify-between">
			<p class="text-muted-foreground text-xs">
				&copy; {new Date().getFullYear()}
				{m.website_footer_copyright()}
			</p>
			<p class="text-muted-foreground text-xs">
				{m.website_footer_madein()}
			</p>
		</div>
	</div>
</footer>
