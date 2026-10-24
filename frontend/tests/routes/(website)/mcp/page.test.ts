import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import Mcp from '../../../../src/routes/(website)/mcp/+page.svelte';
import { CLAUDE_CALL_APPROVAL, MCP_CLIENT_CONFIGS } from '#lib/data/mcp-integrations.js';
import * as website from '#lib/i18n/messages-website.js';
import * as shared from '#lib/i18n/messages-shared.js';
import * as browser from '#lib/utils/browser.js';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/mcp') } }));

let component: ReturnType<typeof mount>;

const CALL_REQUEST =
	'Подготовь звонок клиенту на <номер>: уточнить время доставки. Покажи номер и выбранного ассистента — я подтвержу.';

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

it('keeps supported setup, one copyable call request and optional FAQ details', async () => {
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	const copy = vi.spyOn(browser, 'copyText').mockResolvedValue(true);
	const target = document.createElement('div');
	document.body.append(target);
	component = mount(Mcp, { target });
	flushSync();
	expect(target.textContent).toContain(website.website_mcp_hero_subtitle());
	expect(target.textContent).toContain(website.website_mcp_connect_desc());
	expect(target.querySelector('a[href="/mcp/n8n"]')?.textContent).toContain(website.website_mcp_integration_n8n_desc());
	const sections = [...target.querySelectorAll('h2')].map((heading) => heading.textContent);
	expect(sections.indexOf(website.website_mcp_integrations_title())).toBeLessThan(
		sections.indexOf(website.website_mcp_connect_title())
	);
	expect(sections.indexOf(website.website_mcp_journey_title())).toBeLessThan(
		sections.indexOf(website.website_mcp_tools_title())
	);
	expect(target.querySelectorAll('a[href="/dashboard/settings?tab=apikeys"]')).toHaveLength(1);
	expect(target.querySelector('a[href="https://code.claude.com/docs/en/mcp"]')).not.toBeNull();
	for (const config of MCP_CLIENT_CONFIGS) {
		[...target.querySelectorAll<HTMLButtonElement>('button')]
			.find((button) => button.textContent?.trim() === config.label)!
			.click();
		flushSync();
		const steps = [...target.querySelectorAll('ol > li')];
		expect(steps).toHaveLength(3);
		expect(steps.map((step) => step.querySelector('h3')?.textContent)).toEqual([
			website.website_mcp_setup_key_title(),
			website.website_mcp_setup_connection_title(),
			config.id === 'claude-code'
				? website.website_mcp_setup_approval_title()
				: website.website_mcp_setup_verify_title()
		]);
		const instructions = steps.map((step) => step.querySelector('div > p')!);
		expect(instructions.map((instruction) => instruction.className)).toEqual(Array(3).fill(instructions[0].className));
		expect(instructions[0].classList.contains('text-base')).toBe(true);
		expect(instructions[0].textContent).toBe(website.website_mcp_connect_desc());
		expect(instructions[1].textContent).toBe(website.website_mcp_client_config());
		expect(steps[0].querySelector('code')?.textContent ?? null).toBe(config.keySetup?.value ?? null);
		const code = steps[1].querySelector('code')!;
		expect(code.textContent).toBe(config.code);
		const approval = [...target.querySelectorAll('code')].find((code) => code.textContent === CLAUDE_CALL_APPROVAL);
		expect(Boolean(approval)).toBe(config.id === 'claude-code');
		for (const block of steps.flatMap((step) => [...step.querySelectorAll('code')])) {
			const button = block.closest('.code-block')!.querySelector<HTMLButtonElement>('button')!;
			button.click();
			await vi.waitFor(() => expect(button.getAttribute('aria-label')).toBe(shared.common_copied()));
			expect(copy).toHaveBeenLastCalledWith(block.textContent);
		}
		if (config.id === 'claude-code') {
			expect(JSON.parse(code.textContent!).mcpServers.alloya.headers.Authorization).toBe('Bearer ${ALLOYA_API_KEY}');
			expect(JSON.parse(approval!.textContent!).permissions.ask).toEqual([
				'mcp__alloya__make_call',
				'mcp__alloya__cancel_call'
			]);
		} else if (config.id === 'vscode') {
			const parsed = JSON.parse(code.textContent!);
			expect(parsed.servers.alloya.headers.Authorization).toBe('Bearer ${input:alloya-api-key}');
			expect(parsed.inputs).toEqual([
				{ type: 'promptString', id: 'alloya-api-key', description: 'API-ключ аллоя', password: true }
			]);
			expect(steps[0].textContent).toContain(website.website_mcp_client_key_input());
		} else if (config.id === 'gemini-cli') {
			expect(code.textContent).toBe(
				"gemini mcp add --transport http --header 'Authorization: Bearer ${ALLOYA_API_KEY}' alloya https://alloya.ru/mcp"
			);
		} else {
			expect(code.textContent).toContain("Authorization: !!js '`Bearer ${process.env.ALLOYA_API_KEY}`'");
		}
	}
	const request = target.querySelector('blockquote')!;
	expect(request.textContent).toBe(CALL_REQUEST);
	expect(request.parentElement!.classList.contains('copy-reveal')).toBe(true);
	expect(request.closest('section')!.querySelectorAll('p')).toHaveLength(0);
	const requestCopy = request.parentElement!.querySelector('button')!;
	requestCopy.click();
	await vi.waitFor(() => expect(requestCopy.getAttribute('aria-label')).toBe(shared.common_copied()));
	expect(copy).toHaveBeenLastCalledWith(CALL_REQUEST);

	expect(
		[...target.querySelectorAll('code')].some((code) => code.textContent?.includes('@modelcontextprotocol/inspector'))
	).toBe(false);
	for (const [question, answers] of [
		['Может ли агент совершать настоящие звонки?', ['Настройте своего агента', 'API-ключ сам по себе его не требует']],
		['Как проверить подключение без агента?', ['При необходимости', 'npx @modelcontextprotocol/inspector']],
		[
			'Завершённый звонок означает, что задача выполнена?',
			['Завершённый звонок — ещё не выполненная задача', 'подтверждение, принятие запроса или неопределённость']
		],
		[
			'Что произойдёт, если отключить ключ?',
			['Отключите его ключ в настройках', 'Новые запросы будут отклонены; уже начатую работу это не отменяет']
		]
	] as const) {
		const trigger = [...target.querySelectorAll<HTMLButtonElement>('button')].find(
			(button) => button.textContent?.trim() === question
		)!;
		const answer = trigger.closest('[data-accordion-item]')!.querySelector<HTMLElement>('[data-accordion-content]')!;
		expect(trigger.getAttribute('aria-expanded')).toBe('false');
		expect(answer.hidden).toBe(true);
		trigger.click();
		flushSync();
		expect(trigger.getAttribute('aria-expanded')).toBe('true');
		await vi.waitFor(() => expect(answer.hidden).toBe(false));
		for (const text of answers) expect(answer.textContent).toContain(text);
		trigger.click();
		flushSync();
		expect(trigger.getAttribute('aria-expanded')).toBe('false');
		await vi.waitFor(() => expect(answer.hidden).toBe(true));
	}
});
