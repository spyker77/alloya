export const AUDIT_PROFILES = {
	desktop: { viewport: { width: 1440, height: 900 }, hasTouch: false, isMobile: false },
	phone: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true },
	tablet: { viewport: { width: 1024, height: 768 }, hasTouch: true, isMobile: true }
};

export function auditSettings(env) {
	const engine = env.AUDIT_BROWSER ?? 'chromium';
	const profile = env.AUDIT_PROFILE ?? 'all';
	const colorScheme = env.AUDIT_COLOR_SCHEME ?? 'light';
	if (!['chromium', 'webkit'].includes(engine)) throw new Error('AUDIT_BROWSER must be chromium or webkit');
	if (profile !== 'all' && !Object.hasOwn(AUDIT_PROFILES, profile))
		throw new Error('AUDIT_PROFILE must be all, desktop, phone or tablet');
	if (!['light', 'dark'].includes(colorScheme)) throw new Error('AUDIT_COLOR_SCHEME must be light or dark');
	if (env.AUDIT_CHROME && engine !== 'chromium') throw new Error('AUDIT_CHROME requires AUDIT_BROWSER=chromium');
	return {
		engine,
		colorScheme,
		profiles: Object.entries(AUDIT_PROFILES).filter(([name]) => profile === 'all' || profile === name),
		launchOptions: env.AUDIT_CHROME ? { executablePath: env.AUDIT_CHROME } : {}
	};
}

export function readInputMode() {
	return {
		coarse: matchMedia('(pointer: coarse)').matches,
		fine: matchMedia('(pointer: fine)').matches,
		hover: matchMedia('(hover: hover)').matches,
		touchPoints: navigator.maxTouchPoints
	};
}

export function verifyInputMode(actual, profile) {
	if (
		actual.coarse !== profile.hasTouch ||
		actual.fine !== !profile.hasTouch ||
		actual.hover !== !profile.hasTouch ||
		actual.touchPoints > 0 !== profile.hasTouch
	) {
		throw new Error(`Input emulation mismatch: expected hasTouch=${profile.hasTouch}, got ${JSON.stringify(actual)}`);
	}
}

export function verifyViewportWidth(actual, expected) {
	if (!Number.isFinite(actual) || Math.abs(actual - expected) > 1) {
		throw new Error(`Layout viewport mismatch: expected ${expected}px, got ${actual}px`);
	}
}
