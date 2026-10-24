import { afterEach, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import TableLinkCell from '#lib/components/ui/table/table-link-cell.svelte';

const mounted: Record<string, unknown>[] = [];

afterEach(async () => {
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
});

it('keeps native table and link semantics with one keyboard stop per destination', () => {
	const table = document.createElement('table');
	const row = table.insertRow();
	document.body.append(table);
	for (const primary of [true, false]) {
		mounted.push(
			mount(TableLinkCell, {
				target: row,
				props: {
					href: '/dashboard/calls/call-id?from=all',
					primary,
					children: createRawSnippet(() => ({ render: () => '<span>Звонок</span>' }))
				}
			})
		);
	}
	flushSync();
	const links = [...row.querySelectorAll('a')];
	expect(row.cells.length).toBe(2);
	expect(row.getAttribute('role')).toBeNull();
	expect(links.map((link) => link.tabIndex)).toEqual([0, -1]);
	for (const link of links) {
		expect(link.getAttribute('href')).toBe('/dashboard/calls/call-id?from=all');
		expect(link.textContent).toBe('Звонок');
		for (const type of ['contextmenu', 'auxclick']) {
			const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 1 });
			link.dispatchEvent(event);
			expect(event.defaultPrevented).toBe(false);
		}
	}
});

it('does not navigate after selecting text, while keyboard and modified clicks remain links', () => {
	const row = document.createElement('table').insertRow();
	document.body.append(row.parentElement!.parentElement!);
	const onclick = vi.fn();
	mounted.push(
		mount(TableLinkCell, {
			target: row,
			props: {
				href: '/dashboard/calls/example',
				primary: true,
				onclick,
				children: createRawSnippet(() => ({ render: () => '<span>Selectable call</span>' }))
			}
		})
	);
	flushSync();
	const link = row.querySelector('a')!;
	let intercepted = false;
	row.addEventListener('click', (event) => {
		intercepted = event.defaultPrevented;
		event.preventDefault();
	});
	const range = document.createRange();
	range.selectNodeContents(link.querySelector('span')!);
	const selection = window.getSelection()!;
	selection.removeAllRanges();
	selection.addRange(range);
	const dragClick = new MouseEvent('click', { bubbles: true, cancelable: true, detail: 1 });
	link.dispatchEvent(dragClick);
	expect(intercepted).toBe(true);
	expect(onclick).not.toHaveBeenCalled();
	for (const init of [{ detail: 0 }, { detail: 1, metaKey: true }, { detail: 1, ctrlKey: true }]) {
		const event = new MouseEvent('click', { bubbles: true, cancelable: true, ...init });
		link.dispatchEvent(event);
		expect(intercepted).toBe(false);
	}
	expect(onclick).toHaveBeenCalledTimes(3);
	selection.removeAllRanges();
});
