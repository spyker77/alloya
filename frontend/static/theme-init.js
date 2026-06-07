(function () {
	const stored = localStorage.getItem('theme');
	const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
	const isDark = stored === 'dark' || (prefersDark && (!stored || stored === 'system'));
	if (isDark) {
		document.documentElement.classList.add('dark');
		document.querySelector('meta[name="theme-color"]')?.setAttribute('content', 'oklch(13% 0.005 325)');
	}
})();
