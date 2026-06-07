export const SPECULATION_RULES = { prerender: [{ where: { href_matches: '/*' }, eagerness: 'moderate' }] };
export const SPECULATION_RULES_JSON = JSON.stringify(SPECULATION_RULES);
