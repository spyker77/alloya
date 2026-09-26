import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import McpClient from '../../../../../src/routes/(website)/mcp/[integration]/+page.svelte';
import { MCP_API_KEY_ENV, MCP_INTEGRATIONS } from '$lib/data/mcp-integrations';
import { mcpIntegrationMessages } from '$lib/i18n/lookups-website';
import * as shared from '$lib/i18n/messages-shared';
import * as browser from '$lib/utils/browser';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/mcp') } }));

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it.each(MCP_INTEGRATIONS)('$slug renders copyable setup steps', async (integration) => {
	const copy = vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(McpClient, { target, props: { data: { integration } } });
	flushSync();

	const messages = mcpIntegrationMessages(integration.i18nKey)!;
	expect(target.querySelector('h1')?.textContent).toBe(messages.heroTitle());
	expect(target.textContent).toContain(messages.intro());
	const steps = [...target.querySelectorAll('ol > li')];
	expect(steps).toHaveLength(3);
	expect(steps.map((step) => step.querySelector('code')?.textContent ?? null)).toEqual([
		integration.envHint === null ? null : MCP_API_KEY_ENV,
		integration.configCode,
		integration.verifyCommand
	]);
	expect(steps[0].querySelector('p')?.textContent).toBe(messages.stepKey());
	expect(steps[0].textContent).toContain(integration.envHint ?? '');
	expect(steps[1].textContent).toContain(integration.configHint);
	expect(steps[1].querySelector('code')?.textContent).toContain(
		integration.envHint === null ? '<ваш ключ>' : 'Bearer ${ALLOYA_API_KEY}'
	);
	expect(steps[2].querySelector('p')?.textContent).toBe(messages.stepUse());

	expect(target.querySelector('a[href="/dashboard/settings?tab=apikeys"]')).not.toBeNull();
	expect(target.querySelector(`a[href="${integration.docsUrl}"]`)).not.toBeNull();

	for (const step of steps.filter((step) => step.querySelector('code') !== null)) {
		const button = step.querySelector('button')!;
		expect(button.getAttribute('aria-label')).toContain(shared.common_copy());
		button.click();
		await vi.waitFor(() => expect(button.getAttribute('aria-label')).toBe(shared.common_copied()));
		expect(button.getAttribute('data-copied')).toBe('true');
		expect(copy).toHaveBeenLastCalledWith(step.querySelector('code')!.textContent);
	}
});
