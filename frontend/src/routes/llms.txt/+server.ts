import type { RequestHandler } from './$types';
import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';

const DOMAIN = 'https://alloya.ru';

// llmstxt.org — markdown sitemap for AI agents.
export const GET: RequestHandler = async () => {
	const verticalLinks = INDUSTRY_VERTICALS.map((v) => `- [${v.slug}](${DOMAIN}/solutions/${v.slug})`).join('\n');
	const roleLinks = ASSISTANT_ROLES.map((r) => `- [${r.slug}](${DOMAIN}/assistants/${r.slug})`).join('\n');

	const body = `# аллоя

> Платформа голосового ИИ для малого и среднего бизнеса в России и СНГ.
> Готовый цифровой сотрудник, который отвечает на звонки за <800 мс,
> интегрируется с YCLIENTS, AmoCRM, Bnovo, iiko, RetailCRM и работает
> по российскому законодательству (152-ФЗ, 572-ФЗ).

## Ключевые страницы

- [Главная](${DOMAIN}/)
- [Платформа](${DOMAIN}/platform) — техническая архитектура и интеграции
- [Цены](${DOMAIN}/pricing) — тарифы и калькулятор окупаемости
- [Партнёрам](${DOMAIN}/partners) — партнёрская программа с прямым контактом основателей
- [Условия использования](${DOMAIN}/terms) — публичная оферта о предоставлении доступа к сервису
- [Партнёрский договор](${DOMAIN}/partner-agreement) — публичная оферта о заключении партнёрского договора
- [Политика конфиденциальности](${DOMAIN}/privacy)
- [О нас](${DOMAIN}/about)
- [Контакты](${DOMAIN}/contacts)

## Решения по отраслям

${verticalLinks}

## Голосовые ассистенты

${roleLinks}

## Юридическое лицо

ООО «Аллоя» — российская компания, хостинг в Yandex Cloud, полное соответствие
152-ФЗ (защита персональных данных) и 572-ФЗ (биометрия не используется).

## Канонический sitemap

${DOMAIN}/sitemap.xml
`;

	return new Response(body, {
		headers: {
			'Content-Type': 'text/plain; charset=utf-8',
			'Cache-Control': 'max-age=3600'
		}
	});
};
