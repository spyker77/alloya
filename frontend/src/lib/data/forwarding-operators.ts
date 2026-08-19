export interface ForwardingOperator {
	slug: string;
	name: string;
}

export const FORWARDING_OPERATORS: ForwardingOperator[] = [
	{ slug: 'mts', name: 'МТС' },
	{ slug: 'beeline', name: 'Билайн' },
	{ slug: 'megafon', name: 'МегаФон' },
	{ slug: 't2', name: 't2' },
	{ slug: 'yota', name: 'Yota' }
];

export function getOperatorBySlug(slug: string): ForwardingOperator | undefined {
	return FORWARDING_OPERATORS.find((operator) => operator.slug === slug);
}

export interface ForwardingCode {
	mode: string;
	activate: string;
	check: string;
	deactivate: string;
}

export const FORWARDING_CODES: ForwardingCode[] = [
	{ mode: 'По неответу', activate: '**61*<номер>#', check: '*#61#', deactivate: '##61#' },
	{ mode: 'Когда занято', activate: '**67*<номер>#', check: '*#67#', deactivate: '##67#' },
	{ mode: 'Когда недоступен', activate: '**62*<номер>#', check: '*#62#', deactivate: '##62#' }
];

export const FORWARDING_MASTER_OFF = '##002#';
export const FORWARDING_TIMER_EXAMPLE = '**61*<номер>**20#';
