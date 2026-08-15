export interface ScrollHints {
	left: boolean;
	right: boolean;
}

export function scrollHints(scrollLeft: number, clientWidth: number, scrollWidth: number): ScrollHints {
	return {
		left: scrollLeft > 1,
		right: scrollLeft + clientWidth < scrollWidth - 1
	};
}
