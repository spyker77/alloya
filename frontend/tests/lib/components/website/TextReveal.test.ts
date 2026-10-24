import { expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import TextReveal from '#lib/components/website/TextReveal.svelte';

it('renders the headline with its reveal active before any intersection event', async () => {
	vi.stubGlobal(
		'IntersectionObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(TextReveal, {
		target,
		props: {
			delay: 600,
			children: createRawSnippet(() => ({ render: () => '<span>без очереди</span>' }))
		}
	});
	try {
		flushSync();
		const text = target.querySelector<HTMLSpanElement>('.text-reveal-inner')!;
		expect(text.textContent).toBe('без очереди');
		expect(text.classList.contains('[animation:var(--animate-text-reveal-wipe)]')).toBe(true);
		expect(text.style.getPropertyValue('--text-reveal-delay')).toBe('600ms');
	} finally {
		await unmount(component);
		target.remove();
		vi.unstubAllGlobals();
	}
});
