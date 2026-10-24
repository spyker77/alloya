import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const EMAIL_DIR = resolve(__dirname, '../../backend/src/templates/email');

const SURFACES: Record<string, string> = {
	dashboard: readFileSync(resolve(__dirname, '../src/lib/i18n/messages-dashboard.ts'), 'utf8'),
	shared: readFileSync(resolve(__dirname, '../src/lib/i18n/messages-shared.ts'), 'utf8'),
	website: ['messages-website.ts', 'messages-legal.ts']
		.map((name) => readFileSync(resolve(__dirname, '../src/lib/i18n', name), 'utf8'))
		.join('\n')
};
for (const name of readdirSync(EMAIL_DIR)) {
	SURFACES['email:' + name] = readFileSync(resolve(EMAIL_DIR, name), 'utf8');
}

const BACKEND_COPY_ROOTS = ['services', 'notifications', 'taskiq/tasks'].map((d) =>
	resolve(__dirname, '../../backend/src', d)
);
const MODEL_FACING_MODULES = new Set(['demo.py', 'reflection.py']);
const RUSSIAN_LITERAL = /(?:"([^"\n]*[а-яА-ЯёЁ][^"\n]*)"|'([^'\n]*[а-яА-ЯёЁ][^'\n]*)')/g;

function pythonModules(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return pythonModules(path);
		return entry.name.endsWith('.py') && !MODEL_FACING_MODULES.has(entry.name) ? [path] : [];
	});
}

for (const root of BACKEND_COPY_ROOTS) {
	for (const path of pythonModules(root)) {
		const spoken = readFileSync(path, 'utf8')
			.split('\n')
			.filter((line) => !line.includes('logger.') && !line.trimStart().startsWith('#'))
			.flatMap((line) => [...line.matchAll(RUSSIAN_LITERAL)].map((m) => m[1] ?? m[2]))
			.join('\n');
		if (spoken) SURFACES['backend:' + path.split('/backend/src/')[1]] = spoken;
	}
}

interface Rule {
	pattern: RegExp;
	useInstead: string;
	allowedOn: string[];
}

const LEXICON: Record<string, Rule> = {
	'тональность (настроение звонка)': {
		pattern: /[Тт]ональност/,
		useInstead: '«настроение» — the word every call surface uses (таблица, детали звонка, аналитика, CSV)',
		allowedOn: []
	},
	'транскрипция/транскрипт': {
		pattern: /[Тт]ранскрип/,
		useInstead: '«расшифровка» — the one artifact word, aligned across UI, emails and legal texts',
		allowedOn: []
	},
	'бот/робот': {
		pattern: /(?<![\wа-яё])[Бб]от(?![\wа-яё])|(?<![\wа-яё])[Бб]от[аоыу](?![\wа-яё])|(?<![\wа-яё])[Рр]обот/,
		useInstead: 'ассистент — the taboo category word appears only as contrast copy on the website',
		allowedOn: ['website']
	},
	'положительное/отрицательное (тональность)': {
		pattern: /[Пп]оложительн[а-яё]+|[Оо]трицательн[а-яё]+/,
		useInstead: 'позитивное / негативное — the sentiment pair the whole app uses',
		allowedOn: ['website']
	},
	'настройки ассистента (профиль)': {
		pattern: /[Нн]астройки ассистента|[Нн]астройки ассистентов/,
		useInstead:
			'«профиль» — the assistant page already labels this Профиль; an ИИ-сотрудник has a profile, a device has settings',
		allowedOn: []
	},
	'стрелка-аффорданс в строке': {
		pattern: /→'|→`|→ ?"/,
		useInstead:
			'иконка ArrowRight в разметке — literal → at the END of a UI string cannot be styled or aligned; mid-string arrows (пути «Настройки → API», потоки, статистика) are content and stay',
		allowedOn: []
	},
	'база знаний (знания)': {
		pattern: /[Бб]аз[аеуой] знаний|[Бб]азы знаний/,
		useInstead:
			'«Знания» — an ИИ-сотрудник has knowledge; the category term stays on the website for search and in model-facing prompts',
		allowedOn: ['website']
	},
	стенограмма: {
		pattern: /[Сс]тенограм/,
		useInstead: '«расшифровка»',
		allowedOn: []
	},
	англицизмы: {
		pattern: /воркспейс|дашборд|онбординг|апгрейд|фича|имейл|емейл/i,
		useInstead: 'рабочее пространство / панель / подключение / улучшение / возможность / почта',
		allowedOn: []
	},
	'руб.': {
		pattern: /(?<![\wа-яё])руб\./,
		useInstead: '₽ рядом с числом, «рублей» в связном тексте',
		allowedOn: []
	},
	'сделано в России (происхождение)': {
		pattern: /[Сс]делано в России|[Рр]азработано в России|отечественн[а-яё]+ разработк|российск[а-яё]+ разработк/,
		useInstead:
			'«серверы в России» / «хостинг в России» — data residency and the RF operator are true; development happens in Belarus, so a claim about where the product is MADE is not',
		allowedOn: []
	},
	'Аллоя с заглавной': {
		pattern: /Аллоя|Аллои|Аллое|Аллою/,
		useInstead: 'бренд пишется строчными: «аллоя», латиницей — alloya',
		allowedOn: []
	},
	'Вы с заглавной в середине предложения': {
		pattern: /[а-яё,] Вы(?![\wа-яё])|[а-яё,] Ваш/,
		useInstead: 'строчное «вы» — современный регистр продукта; юридические тексты используют «Пользователь»',
		allowedOn: []
	}
};

describe('terminology coherence', () => {
	for (const [term, rule] of Object.entries(LEXICON)) {
		it(`keeps «${term}» out of every surface except: ${rule.allowedOn.join(', ') || 'none'}`, () => {
			const offenders = Object.entries(SURFACES)
				.filter(([surface]) => !rule.allowedOn.includes(surface))
				.filter(([, text]) => rule.pattern.test(text))
				.map(([surface, text]) => {
					const match = text.match(rule.pattern);
					const at = match?.index ?? 0;
					return `${surface}: «…${text.slice(Math.max(0, at - 40), at + 50).replace(/\n/g, ' ')}…» → ${rule.useInstead}`;
				});

			expect(offenders).toEqual([]);
		});
	}

	it('keeps no stale allowances', () => {
		const stale = Object.entries(LEXICON)
			.flatMap(([term, rule]) => rule.allowedOn.map((surface) => [term, surface] as const))
			.filter(([, surface]) => !(surface in SURFACES))
			.map(([term, surface]) => `${term} allows unknown surface ${surface}`);

		expect(stale).toEqual([]);
	});
});

const SRC = resolve(__dirname, '../src');

function svelteFiles(dir: string = SRC): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('money renders through one formatter', () => {
	it('reads the markup the guard is meant to cover', () => {
		expect(svelteFiles().length).toBeGreaterThan(100);
	});

	it('never hand-appends ₽ to an interpolated value — formatCostMajor/Minor owns the separator and grouping', () => {
		const offenders = svelteFiles()
			.filter((path) => /\}\s*₽/.test(readFileSync(path, 'utf8')))
			.map((path) => path.split('/src/')[1]);

		expect(offenders).toEqual([]);
	});
});

describe('subtitle voice', () => {
	function describedKeys(): string[] {
		const keys = svelteFiles().flatMap((file) =>
			[...readFileSync(file, 'utf8').matchAll(/description=\{([^}]*)\}/g)]
				.filter(([, expression]) => !expression.includes('+'))
				.flatMap(([, expression]) => [...expression.matchAll(/\bm\.(\w+)\(\)/g)].map(([, key]) => key))
		);
		return [...new Set(keys)];
	}

	function messageFor(key: string): string | null {
		for (const source of [SURFACES.dashboard, SURFACES.shared]) {
			const found = source.match(new RegExp(`export const ${key} = \\(\\): string => '([^']*)';`));
			if (found) return found[1];
		}
		return null;
	}

	it('reads historical, security and destructive-action context without requiring redundant subtitles', () => {
		const resolved = describedKeys().filter((key) => messageFor(key) !== null);

		expect(resolved).toEqual(
			expect.arrayContaining([
				'calls_details_assistantconfigdescription',
				'mcpservers_tokenkeephint',
				'teams_deleteconfirm_description'
			])
		);
	});

	it('writes descriptions as sentences, not system labels', () => {
		const offenders = describedKeys()
			.map((key) => [key, messageFor(key)] as const)
			.filter(([, text]) => text !== null && !/[.!?]$/.test(text))
			.map(([key, text]) => `${key}: «${text}»`);

		expect(offenders, 'a subtitle without a full stop reads as a system label, not the product voice').toEqual([]);
	});
});

describe('marketing promises only what the notification actually carries', () => {
	const TRANSCRIPT_ON_A_PUSH_CHANNEL = [
		/расшифровк[а-яё]*\s+(?:в\s+)?(?:ваш[а-яё]*\s+)?Telegram/i,
		/(?:на|в)\s+почт[а-яё]+\s+расшифровк/i,
		/присыла[а-яё]+\s+(?:вам\s+)?расшифровк/i,
		/пришл[её][а-яё]*\s+(?:вам\s+)?расшифровк/i,
		/отправ[а-яё]+\s+(?:вам\s+)?расшифровк/i
	];

	function strings(): [string, string][] {
		return [...SURFACES.website.matchAll(/export const (\w+) = \(\): string =>\s*'([^']*)'/g)].map(([, key, text]) => [
			key,
			text
		]);
	}

	it('reads the marketing strings the guard is meant to cover', () => {
		expect(strings().length).toBeGreaterThan(300);
	});

	it('never promises the full расшифровка on a push channel — Telegram and email carry the резюме', () => {
		const offenders = strings().flatMap(([key, text]) =>
			TRANSCRIPT_ON_A_PUSH_CHANNEL.filter((pattern) => pattern.test(text)).map((pattern) => `${key}: ${pattern.source}`)
		);

		expect(offenders).toEqual([]);
	});
});

describe('marketing only claims connectors that actually ship', () => {
	const CITATION_ONLY = ['website_verticals_oteli_stats_source'];
	const NON_MESSAGE_COPY: [string, string][] = [
		['llms.txt', readFileSync(resolve(__dirname, '../src/routes/llms.txt/+server.ts'), 'utf8')]
	];
	const CYRILLIC_ALIASES: Record<string, string[]> = { Bitrix24: ['Битрикс24', 'Битрикс'] };

	function vendorNames(): string[] {
		const names = [...SURFACES.dashboard.matchAll(/integrations_\w+_name = \(\): string => '([^']+)'/g)].map(
			([, name]) => name
		);
		return names.flatMap((name) => [name, ...(CYRILLIC_ALIASES[name] ?? [])]);
	}

	function marketingEntries(): [string, string][] {
		const fromMessages: [string, string][] = [
			...SURFACES.website.matchAll(/export const (\w+) = \(\)[^=]*=>\s*([\s\S]*?);\n/g)
		].map(([, key, body]) => [key, body]);
		return [...fromMessages, ...NON_MESSAGE_COPY];
	}

	it('reads the vendor list from the connector catalogue', () => {
		const names = vendorNames();

		expect(names).toContain('YCLIENTS');
		expect(names).toContain('amoCRM');
		expect(names.length).toBeGreaterThan(5);
	});

	const WRITES_INTO_A_CUSTOMER_SYSTEM = [
		/синхронизи[а-яё]+ с (?:вашим|вашей|вашими)/i,
		/в (?:ваш|вашу|вашем|вашей|вашу) (?:календар|CRM|систем|учётн|табличк)/i,
		/в систему (?:доставки|учёта|бронирования)/i,
		/выгру[а-яё]+ в (?:ваш|вашу)/i
	];

	it('never promises to write into a customer system while no connector ships', () => {
		const offenders = marketingEntries().flatMap(([key, body]) =>
			WRITES_INTO_A_CUSTOMER_SYSTEM.filter((pattern) => pattern.test(body)).map(
				(pattern) => `${key} claims ${pattern.source}`
			)
		);

		expect(offenders).toEqual([]);
	});

	function shippingProviders(): Set<string> {
		const dir = resolve(__dirname, '../../backend/src/integrations');
		return new Set(
			readdirSync(dir, { withFileTypes: true })
				.filter((entry) => entry.isDirectory())
				.filter((entry) => {
					const spec = join(dir, entry.name, 'provider.py');
					return existsSync(spec) && /\bready\s*=\s*True\b/.test(readFileSync(spec, 'utf8'));
				})
				.map((entry) => entry.name)
		);
	}

	it('reads the provider registry the guard is meant to cover', () => {
		const dir = resolve(__dirname, '../../backend/src/integrations');
		const specs = readdirSync(dir, { withFileTypes: true })
			.filter((entry) => entry.isDirectory())
			.filter((entry) => existsSync(join(dir, entry.name, 'provider.py')));

		expect(specs.length).toBeGreaterThanOrEqual(5);
	});

	it('gives every registered provider an explicit ready declaration', () => {
		const dir = resolve(__dirname, '../../backend/src/integrations');
		const offenders = readdirSync(dir, { withFileTypes: true })
			.filter((entry) => entry.isDirectory())
			.filter((entry) => existsSync(join(dir, entry.name, 'provider.py')))
			.filter(
				(entry) => !/\bready\s*=\s*(?:True|False)\b/.test(readFileSync(join(dir, entry.name, 'provider.py'), 'utf8'))
			)
			.map((entry) => entry.name);

		expect(offenders).toEqual([]);
	});

	it('never names a connector the registry has not marked ready', () => {
		const shipping = shippingProviders();
		const vendors = vendorNames().filter((name) => !shipping.has(name.toLowerCase()));

		const offenders = marketingEntries()
			.filter(([key]) => !CITATION_ONLY.includes(key))
			.flatMap(([key, body]) => vendors.filter((v) => body.includes(v)).map((v) => `${key} claims ${v}`));

		expect(offenders).toEqual([]);
	});
});

describe('a settled-to-zero call is not shown as unbilled', () => {
	const TRUTHY_COST_RE = /billed_cost\s*(?:\}|\?(?!\?)|&&)/;

	function offenders(): string[] {
		return svelteFiles().flatMap((path) =>
			readFileSync(path, 'utf8')
				.split('\n')
				.map((line, index) => [line, `${path.split('/src/')[1]}:${index + 1}`] as const)
				.filter(([line]) => TRUTHY_COST_RE.test(line))
				.map(([line, where]) => `${where}  ${line.trim()}`)
		);
	}

	it('reads the markup the guard is meant to cover', () => {
		const seen = svelteFiles().filter((path) => /billed_cost/.test(readFileSync(path, 'utf8')));

		expect(seen.length).toBeGreaterThanOrEqual(5);
	});

	it('never branches on billed_cost truthiness — 0 ₽ is a real, correctly-billed amount', () => {
		expect(offenders()).toEqual([]);
	});
});
