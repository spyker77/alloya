import { describe, expect, it } from 'vitest';

import { parseSnippet } from '#lib/utils/snippet.js';

describe('parseSnippet', () => {
	it('splits a ts_headline result into plain and highlighted segments', () => {
		expect(parseSnippet('Клиент запросил <em>возврат</em> за заказ')).toEqual([
			{ highlighted: false, text: 'Клиент запросил ' },
			{ highlighted: true, text: 'возврат' },
			{ highlighted: false, text: ' за заказ' }
		]);
	});

	it('handles multiple highlights', () => {
		const segs = parseSnippet('<em>возврат</em> и сроки <em>возврата</em>');
		expect(segs.filter((s) => s.highlighted).map((s) => s.text)).toEqual(['возврат', 'возврата']);
	});

	it('treats any non-<em> markup as literal text, never as elements (XSS contract)', () => {
		const segs = parseSnippet('Возврат <img src=x onerror=alert(1)> по <em>заказу</em>');
		expect(segs).toEqual([
			{ highlighted: false, text: 'Возврат <img src=x onerror=alert(1)> по ' },
			{ highlighted: true, text: 'заказу' }
		]);
	});

	it('keeps a stray unmatched <em> literal', () => {
		expect(parseSnippet('сломанный <em>тег')).toEqual([{ highlighted: false, text: 'сломанный <em>тег' }]);
	});

	it('handles a script tag inside the highlight as plain text content', () => {
		const segs = parseSnippet('<em><script>alert(1)</script></em>');
		expect(segs).toEqual([{ highlighted: true, text: '<script>alert(1)</script>' }]);
	});

	it('returns a single plain segment when nothing is highlighted', () => {
		expect(parseSnippet('просто текст')).toEqual([{ highlighted: false, text: 'просто текст' }]);
	});
});
