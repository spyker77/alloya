import type { OnNavigate } from '$app/navigation';

export function transitionNavigation(
	navigation: Pick<OnNavigate, 'complete' | 'shallow' | 'type'>
): Promise<void> | undefined {
	if (
		(navigation.shallow && navigation.type === 'goto') ||
		typeof document === 'undefined' ||
		!document.startViewTransition
	)
		return;

	let releaseNavigation!: () => void;
	const navigationStarted = new Promise<void>((resolve) => (releaseNavigation = resolve));
	let reported = false;
	const observe = (error: unknown) => {
		if (error instanceof DOMException && ['AbortError', 'InvalidStateError'].includes(error.name)) return;
		if (!reported) {
			reported = true;
			console.error('View transition failed', error);
		}
	};

	try {
		const transition = document.startViewTransition(async () => {
			releaseNavigation();
			try {
				await navigation.complete;
			} catch {
				transition.skipTransition();
			}
		});
		void transition.ready.catch(observe);
		void transition.updateCallbackDone.catch(observe);
		void transition.finished.catch(observe);
	} catch (error) {
		observe(error);
		return;
	}

	return navigationStarted;
}
