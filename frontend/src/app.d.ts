declare global {
	namespace App {
		// eslint-disable-next-line @typescript-eslint/no-empty-object-type
		interface PageData {}
		interface PageState {
			callsListOrigin?: { href: string; callId: string };
		}
	}
}

export {};
