import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { MoodWave } from '#lib/components/ui/mood-wave/index.js';

const mounted: ReturnType<typeof mount>[] = [];

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
});

function render(points: Array<{ score: number; caller_turn_index: number }>, fractions: number[], endFraction: number) {
	const target = document.createElement('div');
	document.body.append(target);
	const onseek = vi.fn();
	mounted.push(
		mount(MoodWave, { target, props: { points, timeFractions: fractions, endFraction, onseek, progress: 0.5 } })
	);
	flushSync();
	return { target, onseek, slider: target.querySelector<HTMLElement>('[role="slider"]')! };
}

it('renders one assessment as a constant line without inventing endpoint observations', () => {
	const { target } = render([{ score: 0.5, caller_turn_index: 3 }], [0.2], 0.75);
	expect(target.querySelector('path[fill="none"]')?.getAttribute('d')).toBe('M 0,12 L 80,12 L 300,12');
	expect(target.querySelector('path[stroke-dasharray], circle')).toBeNull();
	expect(target.textContent).toContain('Оценки настроения по репликам собеседника: 1');
	expect(target.textContent).toContain('Первая оценка');
	expect(target.textContent).not.toContain('Начался с настроением');
});

it('extends the continuous curve to both edges while preserving score times and the handoff boundary', () => {
	const { target } = render(
		[
			{ score: -0.5, caller_turn_index: 1 },
			{ score: 0.5, caller_turn_index: 4 }
		],
		[0.2, 0.5],
		0.75
	);
	const line = target.querySelector('path[fill="none"]:not([stroke-dasharray])')!;
	expect(line.getAttribute('d')).toBe('M 0,28 L 80,28 C 140,28 140,12 200,12 L 300,12');
	expect(target.querySelector('path[stroke-dasharray]')).toBeNull();
	expect(target.textContent).toContain('на реплике 5');
	expect(target.textContent).toContain('на реплике 2');
});

it('leaves empty assessments empty and isolates accessible descriptions across instances', () => {
	const first = render([], [], 1);
	const second = render([{ score: 0, caller_turn_index: 0 }], [0.8], 1);
	expect(first.target.querySelector('path, circle')).toBeNull();
	expect(first.target.textContent).toContain('нет оценки');
	const firstId = first.slider.getAttribute('aria-describedby')!;
	const secondId = second.slider.getAttribute('aria-describedby')!;
	expect(firstId).not.toBe(secondId);
	expect(document.getElementById(firstId)?.textContent).toContain('нет оценки');
	expect(document.getElementById(secondId)?.textContent).toContain('Оценки настроения');
});

it('seeks across unassessed time and supports endpoint and arrow navigation', () => {
	const { slider, onseek } = render([{ score: 0.6, caller_turn_index: 1 }], [0.4], 0.7);
	vi.spyOn(slider, 'getBoundingClientRect').mockReturnValue({ left: 20, width: 400 } as DOMRect);
	slider.dispatchEvent(new MouseEvent('click', { clientX: 380, bubbles: true }));
	expect(onseek).toHaveBeenLastCalledWith(0.9);
	for (const [key, fraction] of [
		['Home', 0],
		['End', 1],
		['ArrowRight', 0.55],
		['ArrowLeft', 0.45]
	] as const) {
		slider.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
		expect(onseek).toHaveBeenLastCalledWith(fraction);
	}
});

it('uses the same original-assessment inspection on both extensions without permanently showing text', async () => {
	const { target, slider } = render([{ score: 0.6, caller_turn_index: 4 }], [0.4], 0.75);
	vi.spyOn(slider, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 400 } as DOMRect);
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	slider.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', clientX: 260, bubbles: true }));
	slider.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', clientX: 260, bubbles: true }));
	await tick();
	expect(document.querySelector('[data-tooltip-content]')).toBeNull();
	slider.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'touch', clientX: 260, bubbles: true }));
	slider.dispatchEvent(new MouseEvent('click', { clientX: 260, bubbles: true }));
	flushSync();
	await tick();
	flushSync();
	await vi.waitFor(() =>
		expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe('Реплика 5 · очень позитивное')
	);
	slider.dispatchEvent(new PointerEvent('pointermove', { clientX: 40, bubbles: true }));
	flushSync();
	expect(slider.getAttribute('aria-valuetext')).toBe('Реплика 5 · очень позитивное');
	expect(target.querySelector('circle')?.getAttribute('cx')).toBe('160');
});

it('uses the final coincident assessment for the tail and dismisses inspection on keyboard blur', async () => {
	const { target, slider } = render(
		[
			{ score: -0.5, caller_turn_index: 1 },
			{ score: 0.6, caller_turn_index: 2 }
		],
		[0.3, 0.3],
		1
	);
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }));
	slider.focus();
	flushSync();
	await tick();
	flushSync();
	await vi.waitFor(() =>
		expect(document.querySelector('[data-tooltip-content]')?.textContent).toBe('Реплика 3 · очень позитивное')
	);
	expect(target.querySelector('circle')?.getAttribute('cy')).toBe('10.4');
	slider.blur();
	flushSync();
	await tick();
	flushSync();
	await vi.waitFor(() => expect(document.querySelector('[data-tooltip-content]')).toBeNull());
});
