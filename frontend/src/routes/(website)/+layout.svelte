<script lang="ts">
	import { onMount } from 'svelte';
	import { onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import * as m from '$lib/i18n/messages';
	import { localizeHref, deLocalizeHref } from '$lib/i18n/runtime';
	import { auth } from '$lib/stores/auth.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { websiteVerticalMessages, websiteRoleMessages } from '$lib/i18n/lookups';
	import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { BottomTabBar } from '$lib/components/ui/bottom-tab-bar';
	import { Home, Layers, Briefcase, Users, CreditCard, LayoutDashboard, LogIn } from 'lucide-svelte';
	import { ThemeIcon, ThemeLabel } from '$lib/components/ui/theme';
	import WebsiteHeader from '$lib/components/website/WebsiteHeader.svelte';
	import WebsiteFooter from '$lib/components/website/WebsiteFooter.svelte';

	let { children } = $props();

	const canonicalUrl = $derived(`${page.url.origin}${page.url.pathname}`);
	const orgJsonLd = $derived(
		JSON.stringify({
			'@context': 'https://schema.org',
			'@type': 'Organization',
			name: 'ООО «Аллоя»',
			url: page.url.origin,
			logo: `${page.url.origin}/og-image.png`,
			sameAs: [],
			contactPoint: {
				'@type': 'ContactPoint',
				contactType: 'sales',
				availableLanguage: ['Russian']
			}
		})
	);

	// Scrollable website bottom tab bar: all nav items + auth
	const websiteTabItems = $derived([
		{
			href: localizeHref('/'),
			label: () => m.website_nav_home(),
			icon: Home,
			isActive: () => deLocalizeHref(page.url.pathname) === '/'
		},
		{
			href: localizeHref('/platform'),
			label: () => m.website_nav_platform(),
			icon: Layers,
			isActive: () => deLocalizeHref(page.url.pathname) === '/platform'
		},
		{
			key: 'solutions',
			label: () => m.website_nav_solutions(),
			icon: Briefcase,
			isActive: () => deLocalizeHref(page.url.pathname).startsWith('/solutions'),
			children: INDUSTRY_VERTICALS.map((v) => {
				const msgs = websiteVerticalMessages(v.i18nKey);
				return {
					href: localizeHref(`/solutions/${v.slug}`),
					label: () => msgs?.navLabel() ?? v.slug,
					icon: v.icon,
					colorClass: v.colorClass,
					description: msgs ? () => msgs.navTagline() : undefined
				};
			})
		},
		{
			key: 'assistants',
			label: () => m.website_nav_assistants(),
			icon: Users,
			isActive: () => deLocalizeHref(page.url.pathname).startsWith('/assistants'),
			children: ASSISTANT_ROLES.filter((r) => r.slug !== 'custom').map((r) => {
				const msgs = websiteRoleMessages(r.i18nKey);
				return {
					href: localizeHref(`/assistants/${r.slug}`),
					label: () => msgs?.name() ?? r.slug,
					icon: r.icon,
					colorClass: r.colorClass,
					description: msgs ? () => msgs.tagline() : undefined
				};
			})
		},
		{
			href: localizeHref('/pricing'),
			label: () => m.website_nav_pricing(),
			icon: CreditCard,
			isActive: () => deLocalizeHref(page.url.pathname) === '/pricing'
		},
		{
			key: 'theme',
			// Plain `label()` is used for `aria-label` (read by screen readers
			// from the accessibility tree, not the DOM). The visible label uses
			// `labelComponent` so the swap is CSS-driven and SSR-stable.
			label: () => (theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()),
			labelComponent: ThemeLabel,
			icon: ThemeIcon,
			action: () => theme.toggle()
		},
		{
			href: auth.state.isAuthenticated ? '/dashboard' : '/login',
			label: () => (auth.state.isAuthenticated ? m.website_nav_dashboard() : m.website_nav_login()),
			icon: auth.state.isAuthenticated ? LayoutDashboard : LogIn
		}
	]);

	// View Transitions API — smooth cross-fade between page navigations.
	// Progressive enhancement: falls back to instant navigation in unsupported browsers.
	onNavigate((navigation) => {
		if (!document.startViewTransition) return;
		return new Promise((resolve) => {
			document.startViewTransition(async () => {
				resolve();
				await navigation.complete;
			});
		});
	});

	// Restore scroll position after locale switch (full-page reload)
	onMount(() => {
		const saved = sessionStorage.getItem('__locale_scroll');
		if (saved) {
			sessionStorage.removeItem('__locale_scroll');
			requestAnimationFrame(() => window.scrollTo(0, Number(saved)));
		}
	});
</script>

<svelte:head>
	<link rel="canonical" href={canonicalUrl} />

	<!-- Organization structured data (JSON-LD) -->
	<!-- SAFETY: orgJsonLd is JSON.stringify of hardcoded data with no user input -->
	<!-- eslint-disable-next-line svelte/no-at-html-tags, @typescript-eslint/no-unused-expressions -->
	{@html '<script type="application/ld+json">' + orgJsonLd + '</script>'}

	<!-- Open Graph defaults (per-page title/description override via their own svelte:head) -->
	<meta property="og:type" content="website" />
	<meta property="og:site_name" content="аллоя" />
	<meta property="og:url" content={canonicalUrl} />
	<meta property="og:image" content="{page.url.origin}/og-image.png" />
	<meta name="twitter:card" content="summary_large_image" />
	<meta name="twitter:image" content="{page.url.origin}/og-image.png" />
</svelte:head>

<div class="bg-background flex min-h-dvh flex-col">
	<!-- Skip to content link (WCAG 2.4.1) -->
	<a
		href="#main-content"
		class="bg-primary text-primary-foreground fixed -top-full left-1/2 z-[100] -translate-x-1/2 rounded-lg px-4 py-2 text-sm font-medium shadow-lg transition-[top] focus:top-2"
	>
		{m.nav_skiptocontent()}
	</a>
	<WebsiteHeader />
	<main id="main-content" class="flex-1 pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:pb-0">
		{@render children()}
	</main>
	<WebsiteFooter />
	<!-- Mobile bottom tab bar (website navigation) -->
	<BottomTabBar items={websiteTabItems} />
</div>
