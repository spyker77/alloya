import { browser } from '$app/environment';

import { prefersReducedMotion } from 'svelte/motion';

export { prefersReducedMotion };

export function scrollBehavior(): ScrollBehavior {
	return prefersReducedMotion.current ? 'auto' : 'smooth';
}

export function motionMs(token: string, fallback = 0): number {
	if (!browser) return fallback;
	const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim();
	if (raw.endsWith('ms')) return parseFloat(raw);
	if (raw.endsWith('s')) return parseFloat(raw) * 1000;
	return fallback;
}
