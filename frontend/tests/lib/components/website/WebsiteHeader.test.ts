import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import WebsiteHeader from '#lib/components/website/WebsiteHeader.svelte';

const pageState = vi.hoisted(() => ({ url: new URL('http://localhost/') }));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { state: { isAuthenticated: false } } }));
vi.mock('#lib/stores/theme.svelte.js', () => ({ theme: { resolved: 'light', toggle: vi.fn() } }));

let component: ReturnType<typeof mount>;
let resize: ResizeObserverCallback;
let navWidth = 800;

function trigger(value: string) {
	return document.querySelector<HTMLButtonElement>(`[data-navigation-menu-trigger][data-value="${value}"]`)!;
}

function content() {
	return document.querySelector<HTMLElement>('[data-navigation-menu-content]');
}

function pointer(target: Element, type: string, pointerType: string) {
	const bubbles = type !== 'pointerenter' && type !== 'pointerleave';
	target.dispatchEvent(new PointerEvent(type, { bubbles, pointerType, clientX: 100, clientY: 100 }));
}

function enter(value: string, pointerType = 'mouse') {
	const button = trigger(value);
	pointer(button.closest('li')!, 'pointerenter', pointerType);
	pointer(button, 'pointerenter', pointerType);
	pointer(button, 'pointermove', pointerType);
}

function leave(value: string) {
	pointer(trigger(value), 'pointerleave', 'mouse');
	pointer(trigger(value).closest('li')!, 'pointerleave', 'mouse');
}

async function settle() {
	flushSync();
	await tick();
	await vi.advanceTimersByTimeAsync(250);
	flushSync();
	await tick();
}

beforeEach(() => {
	vi.useFakeTimers();
	pageState.url = new URL('http://localhost/');
	navWidth = 800;
	vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => navWidth);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			constructor(callback: ResizeObserverCallback) {
				resize = callback;
			}
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	component = mount(WebsiteHeader, { target: document.body });
	flushSync();
});

afterEach(async () => {
	await unmount(component);
	document.body.replaceChildren();
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

it('opens on sustained mouse hover without moving focus, and keeps the bridge into the panel traversable', async () => {
	trigger('solutions').focus();
	enter('solutions');
	expect(trigger('solutions').getAttribute('aria-expanded')).toBe('false');
	await settle();
	expect(trigger('solutions').getAttribute('aria-expanded')).toBe('true');
	expect(document.activeElement).toBe(trigger('solutions'));
	expect(content()?.querySelectorAll('a')).toHaveLength(12);
	pointer(trigger('solutions'), 'pointerleave', 'mouse');
	pointer(content()!, 'pointerenter', 'mouse');
	await settle();
	expect(content()).not.toBeNull();
	pointer(content()!, 'pointerleave', 'mouse');
	pointer(trigger('solutions').closest('li')!, 'pointerleave', 'mouse');
	await settle();
	expect(content()).toBeNull();
});

it('ignores passing hover, switches menus exclusively, and does not reopen after Escape until re-entry', async () => {
	enter('solutions');
	leave('solutions');
	await settle();
	expect(content()).toBeNull();
	enter('solutions');
	await settle();
	leave('solutions');
	enter('assistants');
	await settle();
	expect(trigger('solutions').getAttribute('aria-expanded')).toBe('false');
	expect(trigger('assistants').getAttribute('aria-expanded')).toBe('true');
	expect(content()?.querySelectorAll('a')).toHaveLength(9);
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
	await settle();
	expect(content()).toBeNull();
	pointer(trigger('assistants'), 'pointermove', 'mouse');
	await settle();
	expect(content()).toBeNull();
});

it('opens and switches on click during pending mouse hover and stays closed after a second click', async () => {
	for (const value of ['solutions', 'assistants']) {
		const button = trigger(value);
		enter(value);
		button.click();
		flushSync();
		expect(button.getAttribute('aria-expanded')).toBe('true');
		expect(document.querySelectorAll('[data-navigation-menu-trigger][aria-expanded="true"]')).toHaveLength(1);
		if (value === 'solutions') leave(value);
	}
	trigger('assistants').click();
	flushSync();
	expect(trigger('assistants').getAttribute('aria-expanded')).toBe('false');
	await settle();
	expect(content()).toBeNull();
});

it('leaves touch activation to click and closes when a destination is chosen', async () => {
	enter('solutions', 'touch');
	await settle();
	expect(content()).toBeNull();
	trigger('solutions').click();
	await settle();
	const link = content()!.querySelector<HTMLAnchorElement>('a')!;
	expect(link.getAttribute('href')).toBe('/solutions/beauty');
	link.addEventListener('click', (event) => event.preventDefault());
	link.click();
	await settle();
	expect(content()).toBeNull();
});

it('allows keyboard entry into links and Escape returns focus to the trigger', async () => {
	const button = trigger('assistants');
	button.focus();
	button.click();
	await settle();
	button.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
	await settle();
	expect(document.activeElement).toBe(content()!.querySelector('a'));
	document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
	await settle();
	expect(content()).toBeNull();
	expect(document.activeElement).toBe(button);
});

it('dismisses a touch-opened menu when tapping non-focusable content outside it', async () => {
	trigger('solutions').click();
	await settle();
	pointer(document.body, 'pointerdown', 'touch');
	await vi.advanceTimersByTimeAsync(20);
	pointer(document.body, 'pointerup', 'touch');
	document.body.click();
	await settle();
	expect(content()).toBeNull();
});

it('dismisses when focus leaves navigation or the desktop navigation is hidden', async () => {
	trigger('solutions').click();
	await settle();
	const login = document.querySelector<HTMLAnchorElement>('a[href="/login"]')!;
	login.focus();
	await settle();
	expect(content()).toBeNull();
	trigger('assistants').click();
	await settle();
	navWidth = 0;
	resize([], {} as ResizeObserver);
	await settle();
	expect(content()).toBeNull();
});

it('exposes the current page on direct and flyout links, not only through the visual indicator', async () => {
	for (const path of ['/platform', '/technology', '/pricing', '/solutions/beauty', '/assistants/sales']) {
		await unmount(component);
		document.body.replaceChildren();
		pageState.url = new URL(path, 'http://localhost');
		component = mount(WebsiteHeader, { target: document.body });
		flushSync();
		if (path.startsWith('/solutions/')) trigger('solutions').click();
		if (path.startsWith('/assistants/')) trigger('assistants').click();
		await settle();
		expect(document.querySelector(`a[href="${path}"]`)?.getAttribute('aria-current')).toBe('page');
		expect(document.querySelectorAll('a[aria-current="page"]')).toHaveLength(1);
	}
});
