<!--
  Cursor-reactive ambient orbs. Brand colour via `bg-foo/N` Tailwind
  utilities; soft falloff via `mask-image: url('/ambience/orb-mask.svg')`.
  Parent must populate `--mx` / `--my` (0–1) — see HeroAmbience.
-->
<div
	class="absolute inset-0 -top-16 [mask-image:linear-gradient(to_bottom,black_60%,transparent)] lg:-top-20"
	aria-hidden="true"
>
	<div
		class="motion-safe:animate-pulse-glow bg-primary/20 dark:bg-primary/30 absolute top-1/4 left-1/4 h-[500px] w-[500px] -translate-x-1/2 -translate-y-1/2 [mask-image:url('/ambience/orb-mask.svg')] [mask-size:100%_100%] [mask-repeat:no-repeat] will-change-transform motion-safe:transition-transform motion-safe:duration-[800ms] motion-safe:ease-out max-lg:will-change-auto"
		style:transform="translate(calc((var(--mx) - 0.5) * 40px), calc((var(--my) - 0.5) * 25px))"
	></div>
	<div
		class="motion-safe:animate-pulse-glow bg-accent/15 dark:bg-accent/20 absolute right-1/4 bottom-1/4 h-[400px] w-[400px] translate-x-1/2 translate-y-1/2 [mask-image:url('/ambience/orb-mask.svg')] [mask-size:100%_100%] [mask-repeat:no-repeat] will-change-transform [animation-direction:reverse] [animation-duration:5s] motion-safe:transition-transform motion-safe:duration-[800ms] motion-safe:ease-out max-lg:will-change-auto"
		style:transform="translate(calc((var(--mx) - 0.5) * -30px), calc((var(--my) - 0.5) * -20px))"
	></div>
	<div
		class="bg-primary/10 dark:bg-primary/15 absolute top-1/2 left-1/2 h-[300px] w-[600px] -translate-x-1/2 -translate-y-1/2 [mask-image:url('/ambience/orb-mask.svg')] [mask-size:100%_100%] [mask-repeat:no-repeat] will-change-transform motion-safe:transition-transform motion-safe:duration-[1000ms] motion-safe:ease-out max-lg:will-change-auto"
		style:transform="translate(calc((var(--mx) - 0.5) * 15px), calc((var(--my) - 0.5) * 10px))"
	></div>
</div>
