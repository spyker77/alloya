import { afterEach, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import AssistantConfigSnapshot from '#lib/components/calls/assistant-config-snapshot.svelte';
import * as m from '#lib/i18n/messages-dashboard.js';
import type { AssistantConfigSnapshot as Snapshot } from '#lib/api/generated/index.js';

let component: ReturnType<typeof mount> | undefined;
afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it('renders historical instructions and learning as safe Markdown, with settings behind the shared disclosure', () => {
	const config: Snapshot = {
		workspace_id: 'workspace',
		name: 'Мария',
		voice: 'marina',
		amplua: 'neutral',
		specialty: 'Служебная специализация',
		description: 'Запись на приём',
		raw_system_prompt:
			'# Инструкции\n\n- Уточняйте **имя**\n\n## Усвоенные рекомендации\n\nНе обещайте скидку\n\n<script>alert(1)</script><img src="https://tracker.invalid/pixel" onerror="alert(1)"><a href="javascript:alert(1)">ссылка</a>',
		enabled_integration_connection_ids: null,
		enabled_mcp_connection_ids: [],
		first_message_mode: 'assistant-speaks-first',
		first_message: 'Здравствуйте! Чем могу помочь?',
		recording_enabled: false
	};
	component = mount(AssistantConfigSnapshot, { target: document.body, props: { config } });
	flushSync();
	expect(document.querySelector('.markdown-preview h1')?.textContent).toBe('Инструкции');
	expect(document.querySelector('.markdown-preview li strong')?.textContent).toBe('имя');
	expect(document.querySelector('.markdown-preview h2')?.textContent).toBe('Усвоенные рекомендации');
	expect(document.querySelector('.markdown-preview')?.textContent).toContain('Не обещайте скидку');
	expect(document.querySelectorAll('script, img, [onerror], [href^="javascript:"]')).toHaveLength(0);
	expect(document.body.textContent).not.toContain('Полные инструкции');
	const toggle = document.querySelector<HTMLButtonElement>('button[aria-expanded]')!;
	expect(toggle.textContent).toContain(m.calls_snapshot_settings());
	const settings = document.getElementById(toggle.getAttribute('aria-controls')!)!;
	expect(settings.hidden).toBe(true);
	toggle.click();
	flushSync();
	expect(settings.hidden).toBe(false);
	expect(settings.textContent).toContain(m.calls_snapshot_access_all());
	expect(settings.textContent).toContain(m.calls_snapshot_access_none());
	expect(settings.textContent).toContain(m.calls_snapshot_disabled());
	expect(
		Array.from(settings.querySelectorAll('dt, h3')).filter(
			(label) => label.textContent === m.assistants_form_firstmessage()
		)
	).toHaveLength(1);
	expect(settings.querySelector('dd')?.textContent?.trim()).toBe('Марина · Нейтральное');
	expect(Array.from(settings.querySelectorAll('section p'), (p) => p.textContent)).toEqual([config.first_message]);
	expect(document.body.textContent).toContain(config.description);
	expect(document.body.textContent).not.toContain(config.specialty);
});
