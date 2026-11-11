import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import LearningJournal from '#lib/components/assistant-learning/LearningJournal.svelte';

const list = vi.hoisted(() => vi.fn());
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<object>()),
	listAssistantGuidelines: list
}));

it('keeps the expanded rule and its matching filter until another result arrives', async () => {
	const target = document.createElement('div');
	document.body.append(target);
	const counts = { active: 1, reverted: 1 };
	const active = {
		id: 'one',
		guideline: 'Первое правило',
		status: 'active',
		reason: 'Основание',
		excerpt_turns: [],
		created_at: '2026-11-10T09:00:00Z'
	};
	const reverted = { ...active, id: 'two', guideline: 'Второе правило', status: 'reverted' };
	const pending = Promise.withResolvers<never>();
	list
		.mockRejectedValueOnce(new Error())
		.mockResolvedValueOnce({ items: [active, reverted], total: 2, counts })
		.mockReturnValueOnce(pending.promise)
		.mockResolvedValueOnce({ items: [reverted], total: 1, counts });
	const component = mount(LearningJournal, { target, props: { assistantId: 'qa' } });
	try {
		const button = (text: string) =>
			[...target.querySelectorAll('button')].find((node) => node.textContent?.includes(text))!;
		await vi.waitFor(() => expect(button('Повторить')).toBeDefined());
		button('Повторить').click();
		await vi.waitFor(() => expect(button(active.guideline)).toBeDefined());
		button(active.guideline).click();
		button('Отменено · 1').click();
		flushSync();
		expect(button('Все · 2').getAttribute('aria-checked')).toBe('true');
		expect(target.textContent).toContain(active.reason);
		pending.reject(new Error());
		await vi.waitFor(() => expect(target.querySelector('[aria-busy="true"]')).toBeNull());
		expect(button(active.guideline).getAttribute('aria-expanded')).toBe('true');
		button('Отменено · 1').click();
		await vi.waitFor(() => expect(button(active.guideline)).toBeUndefined());
		expect(button(reverted.guideline).getAttribute('aria-expanded')).toBe('false');
		expect(button('Отменено · 1').getAttribute('aria-checked')).toBe('true');
	} finally {
		await unmount(component);
		target.remove();
	}
});
