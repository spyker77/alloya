import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { gsap } from 'gsap';
import ConversationStory from '#lib/components/website/ConversationStory.svelte';
import { INDUSTRY_STORIES } from '#lib/data/conversation-stories.js';
import { prefersReducedMotion } from '#lib/motion.js';

vi.mock('#lib/motion.js', async () => {
	const { fromStore, writable } = await import('svelte/store');
	return { prefersReducedMotion: fromStore(writable(false)), motionMs: () => 400 };
});

const preference = prefersReducedMotion as { current: boolean };
const intersections = new Map<Element, IntersectionObserverCallback>();
const visibility = new Map<Element, boolean>();
const mounted: ReturnType<typeof mount>[] = [];
const hoverMedia = new EventTarget() as MediaQueryList & { matches: boolean };
Object.defineProperty(hoverMedia, 'matches', { value: true, writable: true });

function show(variant: 'request' | 'ready' | 'question' | 'reminder' | 'outbound', featured: boolean) {
	const example = Object.values(INDUSTRY_STORIES)
		.flatMap((story) => story.examples)
		.find((item) => item.variant === variant)!;
	const target = document.createElement('div');
	target.dataset.storyCard = '';
	document.body.append(target);
	mounted.push(
		mount(ConversationStory, {
			target,
			props: { example, image: featured ? INDUSTRY_STORIES['auto-repair'].image : null, featured }
		})
	);
	flushSync();
	return target;
}

function reveal(target: HTMLElement, visible: boolean) {
	const root = target.querySelector('[data-conversation-story]')!;
	visibility.set(root, visible);
	intersections.get(root)?.(
		[{ target: root, isIntersecting: visible, intersectionRatio: visible ? 1 : 0 } as IntersectionObserverEntry],
		{} as IntersectionObserver
	);
	flushSync();
}

beforeEach(() => {
	preference.current = false;
	hoverMedia.matches = true;
	vi.stubGlobal('matchMedia', () => hoverMedia);
	vi.stubGlobal(
		'IntersectionObserver',
		class {
			private targets = new Set<Element>();
			constructor(private callback: IntersectionObserverCallback) {}
			observe(target: Element) {
				this.targets.add(target);
				intersections.set(target, this.callback);
				if (visibility.has(target))
					queueMicrotask(() => {
						if (intersections.get(target) === this.callback)
							this.callback(
								[
									{
										target,
										isIntersecting: visibility.get(target),
										intersectionRatio: visibility.get(target) ? 1 : 0
									} as IntersectionObserverEntry
								],
								{} as IntersectionObserver
							);
					});
			}
			disconnect() {
				for (const target of this.targets) intersections.delete(target);
			}
		}
	);
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	expect(intersections.size).toBe(0);
	expect(gsap.globalTimeline.getChildren().length).toBe(0);
	document.body.replaceChildren();
	visibility.clear();
	vi.unstubAllGlobals();
});

it('keeps every reduced-motion story complete without animation controls or work', async () => {
	preference.current = true;
	for (const { examples } of Object.values(INDUSTRY_STORIES)) {
		for (const example of examples) {
			const target = document.createElement('div');
			document.body.append(target);
			mounted.push(mount(ConversationStory, { target, props: { example, image: null, featured: false } }));
			flushSync();
			const illustration = target.querySelector('.illustration')!;
			for (const text of [example.prompt(), example.title(), example.detail()])
				expect(illustration.textContent).toContain(text);
			expect(illustration.querySelector('[data-story-start]')).not.toBeNull();
			expect(illustration.querySelectorAll('[data-story-result]')).toHaveLength(1);
		}
	}
	for (const variant of ['request', 'ready', 'question', 'reminder', 'outbound'] as const) {
		const target = show(variant, variant === 'request');
		reveal(target, true);
		target.dispatchEvent(new Event('pointerenter'));
		await vi.dynamicImportSettled();
		expect(target.querySelector('button')).toBeNull();
		expect(target.querySelector('.sr-only')?.textContent).not.toBe('');
		expect(gsap.globalTimeline.getChildren()).toHaveLength(0);
		expect(intersections.size).toBe(0);
		for (const element of target.querySelectorAll<HTMLElement>('[data-story-result]')) {
			expect(element.style.opacity).toBe('');
			expect(element.style.transform).toBe('');
		}
	}
});

it('unfolds every story on card hover, reverses without jumps and retains the touch result', async () => {
	for (const variant of ['request', 'ready', 'question', 'reminder', 'outbound'] as const) {
		hoverMedia.matches = true;
		const target = show(variant, variant === 'request');
		const hovered = vi.spyOn(target, 'matches').mockReturnValue(false);
		reveal(target, true);
		hovered.mockReturnValue(true);
		await vi.waitFor(() => expect(gsap.globalTimeline.getChildren(false, false, true)).toHaveLength(1));
		const timeline = gsap.globalTimeline.getChildren(false, false, true)[0];
		const result = target.querySelector<HTMLElement>('[data-story-result]')!;
		expect(timeline.reversed()).toBe(false);
		expect(timeline.duration()).toBeLessThanOrEqual(0.65);
		timeline.progress(0);
		expect(Number(gsap.getProperty(result, 'opacity'))).toBe(0);
		target.dispatchEvent(new Event('pointerenter'));
		expect(timeline.reversed()).toBe(false);
		timeline.progress(0.6);
		const transform = result.style.transform;
		target.dispatchEvent(new Event('pointerleave'));
		expect(timeline.reversed()).toBe(true);
		expect(result.style.transform).toBe(transform);
		target.dispatchEvent(new Event('pointerenter'));
		expect(timeline.reversed()).toBe(false);
		expect(result.style.transform).toBe(transform);
		timeline.progress(1);
		expect(Number(gsap.getProperty(result, 'opacity'))).toBe(1);
		expect(Number(gsap.getProperty(result, 'y'))).toBe(0);
		expect(Number(gsap.getProperty(target.querySelector('[data-story-start]')!, 'y'))).toBe(-6);
		if (variant === 'request')
			expect(Number(gsap.getProperty(target.querySelector('.scene-art')!, 'xPercent'))).toBe(4);
		hoverMedia.matches = false;
		hoverMedia.dispatchEvent(new Event('change'));
		target.dispatchEvent(new Event('pointerleave'));
		expect(timeline.reversed()).toBe(false);
		reveal(target, false);
		reveal(target, true);
		expect(timeline.progress()).toBe(1);
		hovered.mockReturnValue(false);
		hoverMedia.matches = true;
		hoverMedia.dispatchEvent(new Event('change'));
		expect(timeline.reversed()).toBe(true);
		expect(target.querySelector('button')).toBeNull();
		await unmount(mounted.pop()!);
		target.remove();
	}
});

it('suspends offscreen or hidden motion and restores the static result on a preference change', async () => {
	let hidden = false;
	vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
	hoverMedia.matches = false;
	const target = show('request', true);
	reveal(target, true);
	await vi.waitFor(() => expect(gsap.globalTimeline.getChildren(false, false, true)).toHaveLength(1));
	const timeline = gsap.globalTimeline.getChildren(false, false, true)[0];
	timeline.totalTime(0.5);
	for (const reason of ['offscreen', 'hidden']) {
		if (reason === 'offscreen') reveal(target, false);
		else {
			hidden = true;
			document.dispatchEvent(new Event('visibilitychange'));
		}
		const pausedTime = timeline.time();
		expect(timeline.paused()).toBe(true);
		gsap.globalTimeline.totalTime(gsap.globalTimeline.time() + 0.3);
		expect(timeline.time()).toBe(pausedTime);
		hidden = false;
		reveal(target, true);
		document.dispatchEvent(new Event('visibilitychange'));
		expect(timeline.paused()).toBe(false);
	}
	preference.current = true;
	flushSync();
	expect(gsap.globalTimeline.getChildren()).toHaveLength(0);
	expect(intersections.size).toBe(0);
	for (const element of target.querySelectorAll<HTMLElement>(
		'[data-wave], [data-story-result], [data-story-start], .scene-art, .key-placement'
	)) {
		expect(element.style.opacity).toBe('');
		expect(element.style.transform).toBe('');
		expect(element.getAttribute('transform') ?? '').toBe('');
	}
	expect(target.textContent).toContain('Шиномонтаж');
	preference.current = false;
	flushSync();
	reveal(target, true);
	await vi.waitFor(() => expect(gsap.globalTimeline.getChildren(false, false, true)).toHaveLength(1));
});

it('ignores a late import after removal or a reduced-motion change', async () => {
	for (const remove of [false, true]) {
		preference.current = false;
		const target = show('request', true);
		reveal(target, true);
		if (remove) await unmount(mounted.pop()!);
		else {
			preference.current = true;
			flushSync();
		}
		await vi.dynamicImportSettled();
		expect(target.querySelector('button')).toBeNull();
		expect(gsap.globalTimeline.getChildren()).toHaveLength(0);
		if (!remove) await unmount(mounted.pop()!);
		target.remove();
	}
});
