export function revealHorizontally(viewport: HTMLElement, active: HTMLElement) {
	const visible = viewport.getBoundingClientRect();
	const selected = active.getBoundingClientRect();
	if (selected.left >= visible.left && selected.right <= visible.right) return;

	const instant = document.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
	const centered = selected.left - visible.left - (visible.width - selected.width) / 2;
	viewport.scrollTo({ left: viewport.scrollLeft + centered, behavior: instant ? 'auto' : 'smooth' });
}
