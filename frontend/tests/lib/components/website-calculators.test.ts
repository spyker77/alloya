import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount, type Component } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import PartnerEarningsProjector from '#lib/components/website/PartnerEarningsProjector.svelte';
import RoiCalculator from '#lib/components/website/RoiCalculator.svelte';
import VerticalLossCalculator from '#lib/components/website/VerticalLossCalculator.svelte';
import Slider from '#lib/components/ui/slider/slider.svelte';
import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';
import { MISSED_CALLS_CALCULATOR } from '#lib/data/loss-calculator.js';
import { formatCostMajor, formatNumber } from '#lib/utils/index.js';
import * as m from '#lib/i18n/messages-website.js';

vi.mock('#lib/motion.js', () => ({ prefersReducedMotion: { current: true } }));

const mounted: ReturnType<typeof mount>[] = [];

function show<Props extends object>(component: Component<Props>, props: Props) {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(component, { target, props, intro: false }));
	flushSync();
	return target;
}

function move(target: HTMLElement, label: string, key: string) {
	const slider = target.querySelector<HTMLElement>(`[role="slider"][aria-label="${label}"]`)!;
	slider.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
	flushSync();
	return Number(slider.getAttribute('aria-valuenow'));
}

function amounts(target: HTMLElement) {
	return [...target.querySelectorAll('[aria-live="polite"] .sr-only')].map((node) => node.textContent);
}

const rubles = (value: number) => formatCostMajor(value, 'RUB', 0);

beforeEach(() => {
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
});

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

it('reconciles partner amounts, qualification and starter bonus through repeated keyboard changes', async () => {
	const target = show(PartnerEarningsProjector, {});
	const clients = m.website_partners_projector_clients_label();
	const arpu = m.website_partners_projector_arpu_label();
	expect(amounts(target)).toEqual([199000, 19900, 238800, 39800, 477600, 59700, 716400].map(rubles));
	expect(target.textContent).toContain(m.website_partners_projector_starter_bonus_hint({ amount: rubles(59700) }));
	for (const [key, expected] of [
		['End', [4990000, 499000, 5988000, 998000, 11976000, 1497000, 17964000]],
		['Home', [9900, 990, 11880, 1980, 23760, 2970, 35640]],
		['End', [4990000, 499000, 5988000, 998000, 11976000, 1497000, 17964000]]
	] as const) {
		move(target, clients, key);
		move(target, arpu, key);
		expect(amounts(target)).toEqual(expected.map(rubles));
	}
	expect(target.textContent).not.toContain('до уровня');
	expect(target.textContent).not.toContain('первые 90 дней');
	await vi.waitFor(() => {
		for (const node of target.querySelectorAll('[aria-live] .sr-only')) {
			expect(node.previousElementSibling?.getAttribute('aria-hidden')).toBe('true');
			expect(node.previousElementSibling?.textContent).toBe(node.textContent);
		}
	});
});

it('selects the cheapest tariff and exposes coherent final savings, with duration units', () => {
	const target = show(RoiCalculator, {});
	const calls = m.website_pricing_calc_calls_per_day();
	const duration = m.website_pricing_calc_avg_duration();
	expect(amounts(target)).toEqual([41460, 88000, 46540].map(rubles));
	expect(move(target, calls, 'End')).toBe(200);
	expect(move(target, duration, 'End')).toBe(15);
	expect(amounts(target)).toEqual([1319900, 792000, 527900].map(rubles));
	expect(target.textContent).toContain(m.website_pricing_calc_extra_cost());
	expect(target.textContent).not.toContain(m.website_pricing_calc_savings());
	expect(target.querySelector(`[aria-label="${duration}"]`)?.getAttribute('aria-valuetext')).toBe('15 мин');
	move(target, calls, 'Home');
	move(target, duration, 'Home');
	expect(amounts(target)).toEqual([9900, 88000, 78100].map(rubles));
	expect(target.textContent).toContain(m.website_pricing_calc_savings());
	expect(target.textContent).not.toContain(m.website_pricing_calc_extra_cost());
	move(target, calls, 'ArrowRight');
	move(target, duration, 'ArrowRight');
	expect(amounts(target)).toEqual([9900, 88000, 78100].map(rubles));
});

it('resets loss inputs when the industry changes, including equal defaults, without losing later edits', () => {
	const selected = fromStore(writable(INDUSTRY_VERTICALS[0].lossCalc));
	const target = show(VerticalLossCalculator, {
		get config() {
			return selected.current;
		}
	});
	const missed = m.website_losscalc_missed_label();
	const check = m.website_losscalc_check_label();
	for (const cfg of [...INDUSTRY_VERTICALS.map((vertical) => vertical.lossCalc), MISSED_CALLS_CALCULATOR]) {
		selected.current = cfg;
		flushSync();
		expect(target.querySelector(`[aria-label="${missed}"]`)?.getAttribute('aria-valuenow')).toBe(
			String(cfg.missedPerMonth.default)
		);
		expect(target.querySelector(`[aria-label="${check}"]`)?.getAttribute('aria-valuenow')).toBe(
			String(cfg.avgCheck.default)
		);
		for (const key of ['End', 'Home', 'End']) {
			const calls = move(target, missed, key);
			const price = move(target, check, key);
			expect(amounts(target)).toEqual(
				[Math.round(calls * cfg.bookingShare * 0.7 * price), Math.round(calls * cfg.bookingShare * price)].map(
					(value) => formatNumber(value)
				)
			);
			expect(target.querySelector('p.text-primary')?.textContent?.trim()).toBe(String(Math.ceil(9900 / price)));
		}
	}
});

it('clamps keyboard movement and ignores input while disabled', () => {
	const target = show(Slider, { value: 4000, min: 1500, max: 50000, step: 500, ariaLabel: 'Check' });
	expect(move(target, 'Check', 'ArrowRight')).toBe(4500);
	expect(move(target, 'Check', 'Home')).toBe(1500);
	expect(move(target, 'Check', 'ArrowLeft')).toBe(1500);
	expect(move(target, 'Check', 'End')).toBe(50000);
	expect(move(target, 'Check', 'ArrowRight')).toBe(50000);
	const disabled = show(Slider, { value: 50, disabled: true, ariaLabel: 'Disabled' });
	expect(move(disabled, 'Disabled', 'End')).toBe(50);
	expect(disabled.querySelector('[role="slider"]')?.getAttribute('aria-disabled')).toBe('true');
});
