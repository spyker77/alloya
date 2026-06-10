// Mirrors backend src/security/destination_filter.py — keep in sync. The backend is authoritative;
// this copy exists only for instant inline form feedback before a request is made.
const ALLOWED_COUNTRIES: { prefix: string; premiumPrefixes: string[] }[] = [
	{ prefix: '+7', premiumPrefixes: ['+7803', '+7804', '+7809'] },
	{ prefix: '+375', premiumPrefixes: [] }
];

export const ALLOWED_CALL_PREFIXES = ALLOWED_COUNTRIES.map((c) => c.prefix);

export function blockedDestinationReason(phone: string): 'country' | 'premium' | null {
	const matched = ALLOWED_COUNTRIES.find((c) => phone.startsWith(c.prefix));
	if (!matched) return 'country';
	if (matched.premiumPrefixes.some((p) => phone.startsWith(p))) return 'premium';
	return null;
}
