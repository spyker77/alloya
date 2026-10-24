import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import McpClient from '../../../../../src/routes/(website)/mcp/[integration]/+page.svelte';
import { MCP_API_KEY_ENV, MCP_INTEGRATIONS, getIntegrationBySlug } from '#lib/data/mcp-integrations.js';
import * as website from '#lib/i18n/messages-website.js';
import { mcpIntegrationMessages } from '#lib/i18n/lookups-website.js';
import * as shared from '#lib/i18n/messages-shared.js';
import * as browser from '#lib/utils/browser.js';
import * as dashboard from '#lib/i18n/messages-dashboard.js';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/mcp') } }));

let component: ReturnType<typeof mount>;

const CALL_REQUEST =
	'Подготовь звонок клиенту на <номер>: уточнить время доставки. Покажи номер и выбранного ассистента — я подтвержу.';

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it.each(MCP_INTEGRATIONS.filter((integration) => integration.slug !== 'n8n'))(
	'$slug renders copyable setup and the shared call request',
	async (integration) => {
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
		expect(steps.map((step) => step.querySelector('h3')?.textContent)).toEqual([
			website.website_mcp_setup_key_title(),
			website.website_mcp_setup_connection_title(),
			website.website_mcp_setup_verify_title()
		]);
		expect(steps.map((step) => step.querySelector('code')?.textContent ?? null)).toEqual([
			integration.envHint === null ? null : MCP_API_KEY_ENV,
			integration.configCode,
			integration.verifyCommand
		]);
		expect(steps[0].querySelector('p')?.textContent).toBe(messages.stepKey());
		const instructions = steps.map((step) => step.querySelector('div > p')!);
		expect(instructions.map((instruction) => instruction.className)).toEqual(Array(3).fill(instructions[0].className));
		expect(instructions[0].classList.contains('text-base')).toBe(true);
		expect(steps[0].textContent).toContain(dashboard.settings_apikeyaccessmembershort());
		expect(steps[0].textContent).toContain('30');
		expect(steps[0].textContent).toContain(integration.envHint ?? '');
		expect(steps[1].textContent).toContain(integration.configHint);
		expect(steps[1].querySelector('code')?.textContent).toContain(
			integration.envHint === null ? '<ваш ключ>' : 'Bearer ${ALLOYA_API_KEY}'
		);
		expect(steps[2].querySelector('p')?.textContent).toBe(messages.stepUse());

		expect(target.querySelectorAll('a[href="/dashboard/settings?tab=apikeys"]')).toHaveLength(1);
		const docs = target.querySelector<HTMLAnchorElement>(`a[href="${integration.docsUrl}"]`)!;
		expect(docs.textContent?.trim()).toBe(`Документация ${integration.name}`);
		expect(docs.getAttribute('target')).toBe('_blank');
		expect(docs.relList.contains('noopener')).toBe(true);

		for (const step of steps.filter((step) => step.querySelector('code') !== null)) {
			const button = step.querySelector('button')!;
			expect(button.getAttribute('aria-label')).toContain(shared.common_copy());
			button.click();
			await vi.waitFor(() => expect(button.getAttribute('aria-label')).toBe(shared.common_copied()));
			expect(button.getAttribute('data-copied')).toBe('true');
			expect(copy).toHaveBeenLastCalledWith(step.querySelector('code')!.textContent);
		}
		const request = target.querySelector('blockquote')!;
		expect(request.textContent).toBe(CALL_REQUEST);
		expect(request.parentElement!.classList.contains('copy-reveal')).toBe(true);
		expect(request.closest('section')!.querySelectorAll('p')).toHaveLength(0);
		const requestCopy = request.parentElement!.querySelector('button')!;
		requestCopy.click();
		await vi.waitFor(() => expect(requestCopy.getAttribute('aria-label')).toBe(shared.common_copied()));
		expect(copy).toHaveBeenLastCalledWith(CALL_REQUEST);
	}
);

it('offers the n8n workflow with credential setup, explicit paid-call review and distinct uncertain outcomes', async () => {
	const integration = getIntegrationBySlug('n8n')!;
	const copy = vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(McpClient, { target, props: { data: { integration } } });
	flushSync();
	expect(target.querySelector('h1')?.textContent).toBe(website.website_mcp_n8n_hero_title());
	expect(target.querySelector('blockquote')).toBeNull();
	expect(target.textContent).not.toContain('AI Studio');
	expect(target.textContent).not.toContain('${ALLOYA_API_KEY}');
	const steps = [...target.querySelectorAll('ol > li')];
	expect(steps).toHaveLength(5);
	expect(steps[0].querySelector('a[download]')).not.toBeNull();
	expect(steps[1].textContent).toContain('Bearer Auth');
	expect(steps[1].textContent).toContain(dashboard.settings_apikeyaccessmembershort());
	expect(steps[1].textContent).toContain('30');
	expect(steps[2].textContent).toContain('mode: discover');
	expect(steps[2].textContent).toContain('100 ассистентов и номеров');
	expect(steps[2].textContent).toContain('никому не звонит');
	expect(steps[3].textContent).toContain('платный звонок');
	expect(steps[3].textContent).toContain('approval_expires_at');
	expect(steps[4].textContent).toContain('проверьте звонок');
	const code = steps[1].querySelector('code')!;
	expect(code.textContent).toBe(integration.configCode);
	steps[1].querySelector('button')!.click();
	await vi.waitFor(() => expect(copy).toHaveBeenLastCalledWith(integration.configCode));
	const download = target.querySelector<HTMLAnchorElement>('a[download]')!;
	expect(download.textContent?.trim()).toBe(website.website_mcp_n8n_download());
	expect(download.getAttribute('href')).toBe('/integrations/n8n/alloya-call.json');
	expect(download.getAttribute('download')).toBe('alloya-call.json');
	const importBody = steps[0].querySelector('div')!;
	expect(importBody.contains(download)).toBe(true);
	expect(importBody.querySelectorAll('p')).toHaveLength(1);
	expect(target.querySelector(`a[href="${integration.docsUrl}"]`)?.textContent?.trim()).toBe('Документация n8n');
	expect(steps.every((step) => step.querySelector('h3')?.textContent)).toBe(true);
	expect(target.querySelectorAll('a[href="/dashboard/settings?tab=apikeys"]')).toHaveLength(1);
	for (const [question, expected] of [
		[website.website_mcp_n8n_faq_q1(), ['client_reference', 'в истории аллоя', 'после удаления звонка']],
		[website.website_mcp_n8n_faq_q2(), ['get_call', 'не отменяет сам звонок', '20', '15']],
		[website.website_mcp_n8n_faq_q3(), ['accepted', 'unknown', 'confirmed', 'Не повторяйте действие']],
		[website.website_mcp_n8n_faq_q4(), ['в РФ', 'до звонка']]
	] as const) {
		const trigger = [...target.querySelectorAll('button')].find((button) => button.textContent?.trim() === question)!;
		trigger.click();
		flushSync();
		const answer = trigger.closest('[data-accordion-item]')!.querySelector<HTMLElement>('[data-accordion-content]')!;
		await vi.waitFor(() => expect(answer.hidden).toBe(false));
		for (const text of expected) expect(answer.textContent).toContain(text);
	}
});
