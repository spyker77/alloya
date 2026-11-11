import { afterEach, expect, it, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { ChatBubble } from '#lib/components/ui/chat-bubble/index.js';

let component: ReturnType<typeof mount> | undefined;

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.innerHTML = '';
});

it('reveals a timestamp from a complete touch tap even when WebKit reports its click as mouse', async () => {
	const seek = vi.fn();
	component = mount(ChatBubble, {
		target: document.body,
		props: { content: 'Уточните время доставки', role: 'caller', timestamp: '12:34:56', onclick: seek }
	});
	await tick();
	const bubble = document.querySelector<HTMLElement>('[tabindex="0"]')!;
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	bubble.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointercancel', { pointerType: 'touch', bubbles: true }));
	await tick();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	expect(seek).not.toHaveBeenCalled();
	bubble.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
	await tick();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	bubble.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	await tick();
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe('12:34:56'));
	expect(seek).toHaveBeenCalledTimes(1);
	bubble.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new FocusEvent('blur'));
	await tick();
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')).toBeNull());
	bubble.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	await tick();
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')).toBeNull());
	expect(seek).toHaveBeenCalledTimes(2);
	bubble.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'mouse', bubbles: true }));
	bubble.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	await tick();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	expect(seek).toHaveBeenCalledTimes(3);
	bubble.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
	expect(seek).toHaveBeenCalledTimes(4);
});

it('keeps timestamp-only bubbles available from touch without a seek action', async () => {
	component = mount(ChatBubble, {
		target: document.body,
		props: { content: 'Уточните время доставки', role: 'caller', timestamp: '12:34:56' }
	});
	await tick();
	const bubble = document.querySelector<HTMLElement>('[tabindex="0"]')!;
	bubble.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'touch', bubbles: true }));
	bubble.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	await tick();
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe('12:34:56'));
});
