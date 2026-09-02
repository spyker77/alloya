interface NavigationTransition {
	complete: Promise<void>;
}

export function transitionNavigation(navigation: NavigationTransition): Promise<void> | undefined {
	if (typeof document === 'undefined' || !document.startViewTransition) return;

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
			await navigation.complete;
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
