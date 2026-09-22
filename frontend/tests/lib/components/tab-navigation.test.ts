import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount, type ComponentProps } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import TabNavigation from '$lib/components/ui/tab-navigation/tab-navigation.svelte';
import SegmentedControl from '$lib/components/ui/segmented-control/segmented-control.svelte';

type Props = ComponentProps<typeof TabNavigation>;

const tabs: Props['tabs'] = [
	{ id: 'account', label: 'Аккаунт' },
	{ id: 'notifications', label: 'Уведомления' },
	{ id: 'team', label: 'Команда' },
	{ id: 'partner', label: 'Партнёрство' },
	{ id: 'billing', label: 'Оплата' },
	{ id: 'apikeys', label: 'Ключи API' },
	{ id: 'compliance', label: 'Соответствие' }
];
const widths: Record<string, number> = {
	account: 100,
	notifications: 160,
	team: 116,
	partner: 143,
	billing: 97,
	apikeys: 120,
	compliance: 180
};

let viewportWidth: number;
const observers = new Set<GeometryResizeObserver>();
const mounted: Record<string, unknown>[] = [];
const nativeScrollIntoView = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');

class GeometryResizeObserver implements ResizeObserver {
	private targets = new Map<Element, DOMRect | undefined>();
	constructor(private callback: ResizeObserverCallback) {
		observers.add(this);
	}
	observe(target: Element) {
		this.targets.set(target, undefined);
	}
	unobserve(target: Element) {
		this.targets.delete(target);
	}
	disconnect() {
		this.targets.clear();
		observers.delete(this);
	}
	deliver() {
		const entries: ResizeObserverEntry[] = [];
		for (const [target, previous] of this.targets) {
			const contentRect = target.getBoundingClientRect();
			if (previous?.width === contentRect.width && previous?.height === contentRect.height) continue;
			this.targets.set(target, contentRect);
			entries.push({ target, contentRect } as ResizeObserverEntry);
		}
		if (entries.length) this.callback(entries, this);
	}
}

function triggers(list: Element) {
	return [...list.querySelectorAll<HTMLElement>('[role="tab"], [role="radio"]')];
}

function tabId(tab: HTMLElement) {
	return tab.dataset.value ?? tabs.find(({ label }) => label === tab.getAttribute('aria-label'))!.id;
}

function tabWidth(tab: HTMLElement) {
	return widths[tabId(tab)];
}

async function settle() {
	flushSync();
	await tick();
	for (const observer of observers) observer.deliver();
	await vi.runOnlyPendingTimersAsync();
	flushSync();
	await tick();
}

function show(kind: 'tabs' | 'segments', overrides: Partial<Props> = {}) {
	const target = document.createElement('div');
	const focusTarget = document.createElement('input');
	document.body.append(focusTarget, target);
	focusTarget.focus();
	target.scrollTop = 480;
	document.documentElement.scrollTop = 720;
	const visibleState = fromStore(writable(overrides.tabs ?? tabs));
	const activeState = fromStore(writable(overrides.activeTab ?? 'billing'));
	const component =
		kind === 'tabs'
			? mount(TabNavigation, {
					target,
					props: {
						get tabs() {
							return visibleState.current;
						},
						get activeTab() {
							return activeState.current;
						},
						onTabChange: (activeTab) => {
							activeState.current = activeTab;
						}
					},
					intro: false
				})
			: mount(SegmentedControl, {
					target,
					props: {
						get segments() {
							return visibleState.current.filter((tab) => !tab.hidden);
						},
						get value() {
							return activeState.current;
						},
						onchange: (value) => {
							activeState.current = value;
						}
					},
					intro: false
				});
	mounted.push(component);
	const list = target.querySelector<HTMLElement>('[role="tablist"], [role="radiogroup"]')!;
	Object.defineProperties(list, {
		clientWidth: { get: () => viewportWidth },
		scrollWidth: { get: () => triggers(list).reduce((width, tab) => width + tabWidth(tab) + 4, -4) }
	});
	const scrollTo = vi.fn((options?: ScrollToOptions | number, y?: number) => {
		const { left, top } = typeof options === 'number' ? { left: options, top: y } : (options ?? {});
		if (left !== undefined) {
			list.scrollLeft = Math.max(0, Math.min(left, list.scrollWidth - list.clientWidth));
		}
		if (top !== undefined) list.scrollTop = top;
	});
	list.scrollTo = scrollTo;
	return {
		list,
		scrollTo,
		update: (props: Partial<Props>) => {
			if (props.tabs !== undefined) visibleState.current = props.tabs;
			if (props.activeTab !== undefined) activeState.current = props.activeTab;
		},
		expectPageUnchanged: () => {
			expect(target.scrollTop).toBe(480);
			expect(document.documentElement.scrollTop).toBe(720);
			expect(document.activeElement).toBe(focusTarget);
		}
	};
}

function expectSelectedVisible(list: HTMLElement, id: string) {
	const selected = list.querySelector<HTMLElement>('[aria-selected="true"], [aria-checked="true"]');
	expect(selected && tabId(selected)).toBe(id);
	const bounds = selected!.getBoundingClientRect();
	const viewport = list.getBoundingClientRect();
	expect(bounds.left).toBeGreaterThanOrEqual(viewport.left);
	expect(bounds.right).toBeLessThanOrEqual(viewport.right);
}

beforeEach(() => {
	viewportWidth = 390;
	vi.useFakeTimers();
	vi.stubGlobal('ResizeObserver', GeometryResizeObserver);
	vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
		configurable: true,
		value: () => {
			document.documentElement.scrollTop = 0;
		}
	});
	vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
		if (this.classList.contains('w-max')) {
			const list = this.closest<HTMLElement>('[role="radiogroup"]')!;
			return new DOMRect(0, -220, Math.max(viewportWidth, list.scrollWidth), 44);
		}
		if (['tab', 'radio'].includes(this.getAttribute('role') ?? '')) {
			const list = this.closest<HTMLElement>('[role="tablist"], [role="radiogroup"]')!;
			const siblings = triggers(list);
			const left = siblings.slice(0, siblings.indexOf(this)).reduce((x, tab) => x + tabWidth(tab) + 4, 0);
			return new DOMRect(left - list.scrollLeft, -220, tabWidth(this), 44);
		}
		return new DOMRect(0, -220, viewportWidth, 44);
	});
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	document.documentElement.scrollTop = 0;
	observers.clear();
	vi.unstubAllGlobals();
	vi.useRealTimers();
	if (nativeScrollIntoView) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', nativeScrollIntoView);
	else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
});

describe.each(['tabs', 'segments'] as const)('%s selected control visibility', (kind) => {
	it('does not move a below-the-fold page when the selection already fits horizontally', async () => {
		const view = show(kind, { activeTab: 'account' });
		await settle();
		expectSelectedVisible(view.list, 'account');
		expect(view.scrollTo).not.toHaveBeenCalled();
		view.expectPageUnchanged();
	});

	it('reveals the selected tab when permissions make it visible after mount', async () => {
		const view = show(kind, { tabs: tabs.map((tab, index) => ({ ...tab, hidden: index >= 3 })) });
		await settle();
		expect(triggers(view.list)).toHaveLength(3);
		expect(view.list.querySelector('[aria-selected="true"]')).toBeNull();
		expect(view.scrollTo).not.toHaveBeenCalled();

		view.update({ tabs });
		await settle();
		expect(triggers(view.list)).toHaveLength(7);
		expectSelectedVisible(view.list, 'billing');
		view.expectPageUnchanged();
	});

	it.each([1100, 800])('reveals the same selected tab when %ipx shrinks to mobile', async (width) => {
		viewportWidth = width;
		const view = show(kind);
		await settle();
		expectSelectedVisible(view.list, 'billing');
		expect(view.scrollTo).not.toHaveBeenCalled();

		viewportWidth = 390;
		expect(
			view.list.querySelector('[aria-selected="true"], [aria-checked="true"]')!.getBoundingClientRect().right
		).toBe(632);
		await settle();
		expectSelectedVisible(view.list, 'billing');
		view.expectPageUnchanged();
	});

	it.each([
		{ reduced: false, hidden: false, behavior: 'smooth' },
		{ reduced: true, hidden: false, behavior: 'auto' },
		{ reduced: false, hidden: true, behavior: 'auto' }
	])(
		'reveals an initially available tab with $behavior motion (reduced=$reduced, hidden=$hidden)',
		async ({ reduced, hidden, behavior }) => {
			const matchMedia = window.matchMedia;
			vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({ ...matchMedia(query), matches: reduced }));
			vi.spyOn(document, 'hidden', 'get').mockReturnValue(hidden);
			const view = show(kind);
			await settle();
			expectSelectedVisible(view.list, 'billing');
			expect(view.scrollTo).toHaveBeenLastCalledWith({ left: 388.5, behavior });
			view.expectPageUnchanged();
		}
	);

	it('leaves manual horizontal scrolling alone until the selection changes', async () => {
		const view = show(kind);
		await settle();
		expectSelectedVisible(view.list, 'billing');
		view.scrollTo.mockClear();
		view.list.scrollLeft = 0;
		view.list.dispatchEvent(new Event('scroll'));
		await settle();
		expect(view.list.scrollLeft).toBe(0);
		expect(view.scrollTo).not.toHaveBeenCalled();

		view.update({ activeTab: 'compliance' });
		await settle();
		expectSelectedVisible(view.list, 'compliance');
		view.update({ activeTab: 'account' });
		await settle();
		expectSelectedVisible(view.list, 'account');
		view.expectPageUnchanged();
	});
});
