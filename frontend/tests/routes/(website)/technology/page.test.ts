import { afterEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import Technology from '../../../../src/routes/(website)/technology/+page.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('https://alloya.ru/technology') } }));

let component: ReturnType<typeof mount>;

afterEach(async () => {
	if (component) await unmount(component);
	document.body.replaceChildren();
});

it('keeps current results visible and full measurement details disclosed, without historical counts', () => {
	component = mount(Technology, { target: document.body });
	flushSync();
	const benchmark = [...document.querySelectorAll('section')].find((section) => section.textContent?.includes('380'));
	expect(benchmark).toBeDefined();
	for (const expected of [
		'18 октября 2026',
		'299 из 360',
		'295 из 380',
		'Не получили зачёт: 85 звонков',
		'378 из 440',
		'21 без оценки, 41 без зачтённого ответа',
		'только по полным и достоверным ответам',
		'12 из 20',
		'Локальный SIP',
		'Оценка автоматическая',
		'Все 380 звонков проведены один раз, без замены неудачных попыток',
		'В 20 звонках оценка ответов неполная'
	]) {
		expect(benchmark!.textContent).toContain(expected);
	}
	expect(document.body.textContent).not.toMatch(
		/546|Почему раньше|7 условий ×|19 условий ×|раньше на|Встроенное определение/
	);
	const toggle = benchmark!.querySelector<HTMLButtonElement>('button[aria-controls="benchmark-conditions"]')!;
	const conditions = document.getElementById('benchmark-conditions')!;
	const methodToggle = benchmark!.querySelector<HTMLButtonElement>('button[aria-controls="benchmark-method"]')!;
	const method = document.getElementById('benchmark-method')!;
	const collapsed = benchmark!.cloneNode(true) as HTMLElement;
	for (const hidden of collapsed.querySelectorAll('[hidden]')) hidden.remove();
	for (const expected of [
		'Автоматическая оценка: 295 из 380 звонков зачтены',
		'долгие паузы',
		'Даже в зачтённых звонках встречались повторы',
		'Тестовый стенд · 18 октября 2026',
		'299 из 360',
		'все ответы прошли проверку',
		'3,7 с',
		'Медиана для полных и достоверных ответов',
		'12 из 20',
		'с нежелательным ответом, когда сам звонящий молчал'
	]) {
		expect(collapsed.textContent).toContain(expected);
	}
	expect(collapsed.textContent).not.toMatch(/От конца вопроса|378 из 440|21 без оценки, 41 без зачтённого ответа|p90/);
	const metricValues = [...collapsed.querySelectorAll('dl > div')].map((metric) =>
		[...metric.querySelectorAll('dd')].map((value) => value.textContent?.trim())
	);
	expect(metricValues).toEqual([
		['299 из 360', 'Звонков, где все ответы прошли проверку'],
		['3,7 с', 'Медиана для полных и достоверных ответов'],
		['12 из 20', 'Звонков с нежелательным ответом, когда сам звонящий молчал']
	]);
	expect(document.body.textContent).toContain('без речевых сервисов');
	expect(document.body.textContent).toContain('в число звонков выше не входят');
	expect(methodToggle.getAttribute('aria-expanded')).toBe('false');
	expect(methodToggle.textContent).toContain('Как проверяли');
	expect(toggle.textContent).toContain('Результаты по условиям');
	expect(toggle.getAttribute('aria-expanded')).toBe('false');
	expect(conditions.hidden).toBe(true);
	expect(method.hidden).toBe(true);
	flushSync(() => toggle.click());
	expect(conditions.hidden).toBe(false);
	expect(method.hidden).toBe(true);
	expect(conditions.textContent).toContain('Время — медиана для полных и достоверных ответов с замером');
	expect(conditions.textContent).toContain('Прочерк — нет измерения');
	flushSync(() => toggle.click());
	flushSync(() => methodToggle.click());
	expect(methodToggle.getAttribute('aria-expanded')).toBe('true');
	expect(method.hidden).toBe(false);
	for (const expected of [
		'Начало содержательного ответа',
		'Медиана 3,7 с · p90 5,2 с',
		'Завершение ответной фразы',
		'Медиана 6,5 с · p90 8,1 с',
		'378 из 440 вопросов',
		'21 без оценки, 41 без зачтённого ответа',
		'только по полным и достоверным ответам',
		'От конца вопроса до приёма аудио на стенде, по распознанным словам',
		'Не до первого звука',
		'не до воспроизведения на телефоне',
		'Завершение — конец необходимой ответной фразы, а не всей реплики',
		'p90: 90% измерений укладываются в это время',
		'8 кГц',
		'шесть синтезированных голосов',
		'Все вопросы записаны',
		'В таблице учитываем полноту и достоверность ответов, в общем итоге — ещё задержку и ход разговора',
		'Когда звонящий молчит, ожидаем тишину',
		'Полнота ответа не означает отсутствие повторов',
		'Качество перебиваний этим замером не подтверждено'
	]) {
		expect(method.textContent).toContain(expected);
	}
	expect(toggle.getAttribute('aria-expanded')).toBe('false');
	expect(conditions.hidden).toBe(true);
	flushSync(() => toggle.click());
	expect(toggle.getAttribute('aria-expanded')).toBe('true');
	expect(conditions.hidden).toBe(false);
	expect(
		[...conditions.querySelectorAll('tbody tr')].map((row) =>
			[...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim())
		)
	).toEqual([
		['Тишина', '20 из 20', '3,6 с', '20 из 20'],
		['Улица, шум на 10 дБ тише голоса', '20 из 20', '3,9 с', '20 из 20'],
		['Улица, шум на 5 дБ тише голоса', '16 из 20', '3,9 с', '16 из 20'],
		['Улица, шум громкостью с голос', '14 из 20', '3,7 с', '14 из 20'],
		['Метро, шум на 10 дБ тише голоса', '20 из 20', '3,8 с', '20 из 20'],
		['Метро, шум на 5 дБ тише голоса', '17 из 20', '3,7 с', '17 из 20'],
		['Метро, шум громкостью с голос', '19 из 20', '4 с', '19 из 20'],
		['Кафе, шум на 10 дБ тише голоса', '16 из 20', '3,8 с', '16 из 20'],
		['Кафе, шум на 5 дБ тише голоса', '13 из 20', '4,2 с', '13 из 20'],
		['Кафе, шум громкостью с голос', '4 из 20', '4 с', '4 из 20'],
		['Кафе: шум и разговор за соседним столиком', '10 из 20', '4 с', '10 из 20'],
		['Кафе: звонящий молчит, рядом громко говорят', '8 из 20', '—', '—'],
		['Эхо ответа в линии', '19 из 20', '3,6 с', '19 из 20'],
		['Вопрос во время приветствия', '20 из 20', '3,6 с', '20 из 20'],
		['Второй вопрос и прощание', '18 из 20', '3,7 с', '38 из 40'],
		['Поправка после ответа', '17 из 20', '3,7 с', '37 из 40'],
		['Поправка на улице, шум на 5 дБ тише', '18 из 20', '3,9 с', '38 из 40'],
		['Поправка, голос ослаблен на 12 дБ', '18 из 20', '3,8 с', '37 из 40'],
		['Просьба подождать и вопрос через 10 секунд', '20 из 20', '3,5 с', '20 из 20']
	]);
	expect(conditions.querySelectorAll('tbody td p')).toHaveLength(0);
	expect([...conditions.querySelectorAll('.md\\:hidden p')].map((label) => label.textContent?.trim())).toEqual(
		[...conditions.querySelectorAll('tbody tr td:first-child')].map((cell) => cell.textContent?.trim())
	);
	expect(conditions.textContent).not.toMatch(/лишние реплики|Зачёт — нет ответа|17–54 мс/);
	const silent = [...conditions.querySelectorAll('tbody tr')].find((row) =>
		row.textContent?.includes('звонящий молчит')
	)!;
	expect([...silent.querySelectorAll('td')].map((cell) => cell.textContent?.trim()).slice(1)).toEqual([
		'8 из 20',
		'—',
		'—'
	]);
	const onsetHeader = [...conditions.querySelectorAll('th')].find((header) =>
		header.textContent?.includes('До ответа')
	)!;
	const onsetSort = onsetHeader.querySelector('button')!;
	flushSync(() => onsetSort.click());
	expect(onsetHeader.getAttribute('aria-sort')).toBe('ascending');
	expect(conditions.querySelector('tbody tr:last-child')).toBe(silent);
	flushSync(() => onsetSort.click());
	expect(onsetHeader.getAttribute('aria-sort')).toBe('descending');
	expect(conditions.querySelector('tbody tr:last-child')).toBe(silent);
	flushSync(() => toggle.click());
	expect(conditions.hidden).toBe(true);
	expect(method.hidden).toBe(false);
	flushSync(() => methodToggle.click());
	expect(method.hidden).toBe(true);
	for (const selector of [
		'meta[name="description"]',
		'meta[property="og:description"]',
		'meta[name="twitter:description"]'
	]) {
		const description = document.head.querySelector(selector)?.getAttribute('content');
		expect(description).toBeTruthy();
		expect(description).not.toMatch(/546|86|реже отвечает|раньше/);
	}
});
