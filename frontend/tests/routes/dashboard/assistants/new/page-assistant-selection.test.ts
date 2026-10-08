import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import * as api from '$lib/api/generated';
import { dashboardRoleMessages, voiceLabel, ampluaLabel } from '$lib/i18n/lookups-dashboard';
import * as m from '$lib/i18n/messages-dashboard';
import AssistantNew from '../../../../../src/routes/dashboard/assistants/new/+page.svelte';

vi.mock('$lib/api/generated', async (original) => ({
	...(await original<typeof api>()),
	listDocuments: vi.fn().mockResolvedValue({ items: [] }),
	listConnections: vi.fn().mockResolvedValue({ items: [] }),
	listProviders: vi.fn().mockResolvedValue({ items: [] }),
	listVoices: vi.fn().mockResolvedValue(['sofia', 'vera', 'denis']),
	listMcpConnections: vi.fn().mockResolvedValue({ items: [] })
}));

const roles: api.RoleDefinitionResponse[] = [api.AgentRoleEnum.CUSTOM, api.AgentRoleEnum.SALES_AGENT].map((role) => ({
	role,
	name: role,
	description: '',
	icon: '',
	use_case: '',
	default_prompt: `Instructions for ${role}`,
	default_first_message: null,
	default_first_message_mode: api.FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST,
	default_voice: api.YandexVoiceEnum.SOFIA,
	default_amplua: api.YandexAmpluaEnum.CASUAL,
	default_enabled_builtin_tools: []
}));

let target: HTMLDivElement;
let component: ReturnType<typeof mount>;

beforeEach(async () => {
	vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
	vi.stubGlobal(
		'AudioContext',
		class {
			constructor() {
				throw new Error('Preview unavailable');
			}
		}
	);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	vi.stubGlobal(
		'IntersectionObserver',
		class {
			observe() {}
			disconnect() {}
		}
	);
	target = document.createElement('div');
	document.body.append(target);
	component = mount(AssistantNew, { target, props: { data: { roles } } });
	flushSync();
	await vi.waitFor(() => expect(target.querySelector('button[aria-pressed]')?.textContent).toBeTruthy());
	await Promise.resolve();
	flushSync();
});

afterEach(async () => {
	await unmount(component);
	document.body.replaceChildren();
	vi.unstubAllGlobals();
});

it('exposes the applied role and keeps exactly one role selected after changing it', () => {
	const options = [...target.querySelectorAll<HTMLButtonElement>('button:has(h4)')];
	expect(options).toHaveLength(2);
	expect(options[0].getAttribute('aria-pressed')).toBe('true');
	expect(options[1].getAttribute('aria-pressed')).toBe('false');
	options[1].click();
	flushSync();
	expect(options[0].getAttribute('aria-pressed')).toBe('false');
	expect(options[1].getAttribute('aria-pressed')).toBe('true');
	expect(options[1].textContent).toContain(dashboardRoleMessages(api.AgentRoleEnum.SALES_AGENT)!.name());
	expect(target.querySelector('.markdown-preview')?.textContent).toContain(roles[1].default_prompt);
});

it('preserves the name and description when the selected role is clicked again or another template is chosen', () => {
	const name = target.querySelector<HTMLInputElement>(`input[placeholder="${m.assistants_form_nameplaceholder()}"]`)!;
	const description = target.querySelector<HTMLInputElement>(
		`input[placeholder="${m.assistants_form_descriptionplaceholder()}"]`
	)!;
	name.value = 'Нина';
	name.dispatchEvent(new Event('input', { bubbles: true }));
	description.value = 'Наша регистратура';
	description.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	const options = [...target.querySelectorAll<HTMLButtonElement>('button:has(h4)')];
	options[0].click();
	flushSync();
	expect(name.value).toBe('Нина');
	expect(description.value).toBe('Наша регистратура');
	options[1].click();
	flushSync();
	expect(name.value).toBe('Нина');
	expect(description.value).toBe('Наша регистратура');
	expect(target.querySelector('.markdown-preview')?.textContent).toContain(roles[1].default_prompt);
});

it('shows a non-colour selection indicator for the chosen voice and amplua, including after preview failure', () => {
	const options = [...target.querySelectorAll<HTMLButtonElement>('form button[aria-pressed]')];
	for (const label of [voiceLabel('sofia'), ampluaLabel('casual')]) {
		const option = options.find((item) => item.textContent?.trim() === label)!;
		expect(option.getAttribute('aria-pressed')).toBe('true');
		expect(option.querySelector('svg.lucide-check')).not.toBeNull();
		option.click();
		flushSync();
		expect(target.textContent).toContain(m.assistants_voicestudio_error());
		expect(option.getAttribute('aria-pressed')).toBe('true');
		expect(option.querySelector('svg.lucide-check')).not.toBeNull();
	}
	const casual = options.find((item) => item.textContent?.trim() === ampluaLabel('casual'))!;
	const support = options.find((item) => item.textContent?.trim() === ampluaLabel('support'))!;
	support.click();
	flushSync();
	expect(casual.getAttribute('aria-pressed')).toBe('false');
	expect(support.getAttribute('aria-pressed')).toBe('true');
	expect(casual.querySelector('.lucide-check')?.classList.contains('invisible')).toBe(true);
	expect(support.querySelector('.lucide-check')?.classList.contains('invisible')).toBe(false);
});
