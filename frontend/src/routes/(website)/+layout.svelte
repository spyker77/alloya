<script lang="ts">
	import { onMount } from 'svelte';
	import { onNavigate } from '$app/navigation';
	import { page } from '$app/state';
	import * as mShared from '$lib/i18n/messages-shared';
	import * as mWebsite from '$lib/i18n/messages-website';
	const m = { ...mShared, ...mWebsite };
	import { localizeHref, deLocalizeHref } from '$lib/i18n/runtime';
	import { auth } from '$lib/stores/auth.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { SPECULATION_RULES_JSON } from '$lib/speculation-rules';
	import { websiteRoleMessages, websiteVerticalMessages } from '$lib/i18n/lookups-website';
	import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';
	import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
	import { BottomTabBar } from '$lib/components/ui/bottom-tab-bar';
	import { House, Layers, Briefcase, Users, CreditCard, LayoutDashboard, LogIn } from 'lucide-svelte';
	import { ThemeIcon, ThemeLabel } from '$lib/components/ui/theme';
	import { LEGAL } from '$lib/legal';
	import { BRAND, CONTACTS } from '$lib/identity';
	import WebsiteHeader from '$lib/components/website/WebsiteHeader.svelte';
	import WebsiteFooter from '$lib/components/website/WebsiteFooter.svelte';
	import JsonLd from '$lib/components/website/JsonLd.svelte';
	import CookieNotice from '$lib/components/website/CookieNotice.svelte';
	import YandexMetrika from '$lib/components/website/YandexMetrika.svelte';
	import { captureFirstTouch } from '$lib/utils/attribution';

	let { children } = $props();

	// First-touch ad attribution (yclid/UTM) — re-checks on navigation, no-ops once captured.
	$effect(() => {
		captureFirstTouch(page.url);
	});

	const canonicalUrl = $derived(`${page.url.origin}${page.url.pathname}`);
	const orgJsonLd = $derived({
		'@context': 'https://schema.org',
		'@type': 'Organization',
		name: BRAND.NAME_RU,
		legalName: LEGAL.ENTITY_NAME,
		url: page.url.origin,
		sameAs: [CONTACTS.LINKEDIN_URL, CONTACTS.TELEGRAM_BOT_URL],
		contactPoint: {
			'@type': 'ContactPoint',
			contactType: 'sales',
			availableLanguage: ['Russian']
		}
	});

	const websiteTabItems = $derived([
		{
			href: localizeHref('/'),
			label: () => m.website_nav_home(),
			icon: House,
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
			label: () => (theme.resolved === 'dark' ? m.nav_lightmode() : m.nav_darkmode()),
			labelComponent: ThemeLabel,
			icon: ThemeIcon,
			action: () => theme.toggle()
		},
		{
			href: auth.state.isAuthenticated ? localizeHref('/dashboard') : localizeHref('/login'),
			label: () => (auth.state.isAuthenticated ? m.website_nav_dashboard() : m.website_nav_login()),
			icon: auth.state.isAuthenticated ? LayoutDashboard : LogIn
		}
	]);

	onNavigate((navigation) => {
		if (!document.startViewTransition) return;
		return new Promise((resolve) => {
			document.startViewTransition(async () => {
				resolve();
				await navigation.complete;
			});
		});
	});

	onMount(() => {
		const saved = sessionStorage.getItem('__locale_scroll');
		if (saved) {
			sessionStorage.removeItem('__locale_scroll');
			requestAnimationFrame(() => window.scrollTo(0, Number(saved)));
		}
	});
</script>

<JsonLd value={orgJsonLd} />

<svelte:head>
	<link rel="canonical" href={canonicalUrl} />

	<meta property="og:type" content="website" />
	<meta property="og:site_name" content={BRAND.NAME_RU} />
	<meta property="og:url" content={canonicalUrl} />
	<meta property="og:locale" content="ru_RU" />

	<!-- eslint-disable-next-line svelte/no-at-html-tags -->
	{@html `<script type="speculationrules">${SPECULATION_RULES_JSON}</` + `script>`}
</svelte:head>

<div class="bg-background flex min-h-dvh flex-col">
	<a
		href="#main-content"
		class="bg-primary text-primary-foreground fixed top-2 left-1/2 z-[100] -translate-x-1/2 -translate-y-[calc(100%+1rem)] rounded-lg px-4 py-2 text-sm font-medium shadow-lg transition-transform focus:translate-y-0"
	>
		{m.nav_skiptocontent()}
	</a>
	<WebsiteHeader />
	<main id="main-content" class="flex-1 pb-[calc(4.5rem+env(safe-area-inset-bottom))] lg:pb-0">
		{@render children()}
	</main>
	<WebsiteFooter />
	<BottomTabBar items={websiteTabItems} />
	<CookieNotice />
	<YandexMetrika />
</div>
