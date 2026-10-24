import type { RequestHandler } from './$types';
import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';
import { LEGAL } from '#lib/legal.js';
import { BRAND } from '#lib/identity.js';

export const prerender = true;

export const GET: RequestHandler = async ({ url }) => {
	const origin = url.origin;
	const verticalLinks = INDUSTRY_VERTICALS.map((v) => `- [${v.slug}](${origin}/solutions/${v.slug})`).join('\n');
	const scenarioLinks = [
		`- [missed-calls](${origin}/solutions/missed-calls)`,
		`- [voice-robot](${origin}/solutions/golosovoy-robot)`,
		`- [call-forwarding](${origin}/solutions/call-forwarding)`
	].join('\n');
	const roleLinks = ASSISTANT_ROLES.map((r) => `- [${r.slug}](${origin}/assistants/${r.slug})`).join('\n');

	const body = `# ${BRAND.NAME_RU}

> Платформа голосового ИИ для малого и среднего бизнеса в России и СНГ.
> Готовый ИИ-сотрудник, который отвечает на звонки без пауз, ведёт запись
> и расшифровку каждого разговора, подключается к вашим системам через
> REST API и MCP и работает по российскому законодательству (152-ФЗ).

## Ключевые страницы

- [Главная](${origin}/)
- [Платформа](${origin}/platform) — техническая архитектура и интеграции
- [Технологии](${origin}/technology) — нейросети Яндекса, движок разговора и замеры на звонках в шуме
- [Цены](${origin}/pricing) — тарифы и калькулятор окупаемости
- [Партнёрам](${origin}/partners) — партнёрская программа с прямым контактом основателей
- [Условия использования](${origin}/terms) — публичная оферта о предоставлении доступа к сервису
- [Партнёрский договор](${origin}/partner-agreement) — публичная оферта о заключении партнёрского договора
- [Политика конфиденциальности](${origin}/privacy)
- [О нас](${origin}/about)
- [Контакты](${origin}/contacts)

## Решения по отраслям

${verticalLinks}
${scenarioLinks}

## Голосовые ИИ-ассистенты

${roleLinks}

## Юридическое лицо

${LEGAL.ENTITY_NAME} — инфраструктура и хранение персональных данных на территории Российской Федерации,
полное соответствие законодательству о защите персональных данных (152-ФЗ).

## Канонический sitemap

${origin}/sitemap.xml
`;

	return new Response(body, {
		headers: {
			'Content-Type': 'text/plain; charset=utf-8',
			'Cache-Control': 'max-age=3600'
		}
	});
};
