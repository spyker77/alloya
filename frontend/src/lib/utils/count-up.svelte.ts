import { Tween } from 'svelte/motion';
import { cubicOut } from 'svelte/easing';
import { prefersReducedMotion } from '#lib/motion.js';

const DURATION = 220;

export function countUp(get: () => number) {
	const tween = new Tween(get(), { duration: DURATION, easing: cubicOut });
	$effect(() => {
		tween.set(get(), { duration: prefersReducedMotion.current ? 0 : DURATION });
	});
	return {
		get value() {
			return Math.round(tween.current);
		}
	};
}
