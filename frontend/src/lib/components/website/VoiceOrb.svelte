<!--
  Voice orb: WebGL fragment shader (FBM noise + domain warping) painting a
  primary↔accent blob with a soft outer aura. Used as the brand-ambient
  layer behind immersive heroes (home, vertical landings, auth).

  Pure ambient: a slow-breathing field of FBM noise that evolves over time.
  No pointer tracking — the orb is mood lighting, not interactive UI. Falls
  back to a CSS gradient blob if WebGL init fails. Honours
  `prefers-reduced-motion` by freezing the noise displacement.

  `amplitude` (0..1) is reserved for future audio coupling — pass a real
  envelope from `LiveDemoCall` and the blob will pulse with the voice.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import type { Renderer, Vec3 } from 'ogl';
	import { cn } from '$lib/utils';
	import { prefersReducedMotion } from '$lib/motion';

	interface Props {
		class?: string;
		amplitude?: number;
	}

	let { class: className, amplitude = 0 }: Props = $props();

	let canvas: HTMLCanvasElement | undefined = $state();
	let wrapper: HTMLDivElement | undefined = $state();
	let webglOk = $state(true);

	const VERT = /* glsl */ `
		attribute vec2 position;
		attribute vec2 uv;
		varying vec2 vUv;
		void main() {
			vUv = uv;
			gl_Position = vec4(position, 0.0, 1.0);
		}
	`;

	// FBM-noise blob with domain warping. Outer alpha falls off radially so
	// the canvas can sit above any background without a hard rectangle edge.
	const FRAG = /* glsl */ `
		precision highp float;

		uniform float uTime;
		uniform vec2  uResolution;
		uniform vec3  uPrimary;
		uniform vec3  uAccent;
		uniform float uAmplitude;
		uniform float uReduced;

		varying vec2 vUv;

		// Ashima simplex 2D
		vec3 permute(vec3 x){return mod(((x*34.0)+1.0)*x,289.0);}
		float snoise(vec2 v){
			const vec4 C = vec4(0.211324865405187, 0.366025403784439,
			                   -0.577350269189626, 0.024390243902439);
			vec2 i  = floor(v + dot(v, C.yy));
			vec2 x0 = v -   i + dot(i, C.xx);
			vec2 i1 = (x0.x > x0.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
			vec4 x12 = x0.xyxy + C.xxzz;
			x12.xy -= i1;
			i = mod(i, 289.0);
			vec3 p = permute(permute(i.y + vec3(0.0, i1.y, 1.0))
			                + i.x + vec3(0.0, i1.x, 1.0));
			vec3 m = max(0.5 - vec3(dot(x0,x0), dot(x12.xy,x12.xy),
			                        dot(x12.zw,x12.zw)), 0.0);
			m = m*m; m = m*m;
			vec3 x = 2.0 * fract(p * C.www) - 1.0;
			vec3 h = abs(x) - 0.5;
			vec3 ox = floor(x + 0.5);
			vec3 a0 = x - ox;
			m *= 1.79284291400159 - 0.85373472095314 * (a0*a0 + h*h);
			vec3 g;
			g.x  = a0.x  * x0.x  + h.x  * x0.y;
			g.yz = a0.yz * x12.xz + h.yz * x12.yw;
			return 130.0 * dot(m, g);
		}

		float fbm(vec2 p) {
			float v = 0.0;
			float a = 0.5;
			for (int i = 0; i < 4; i++) {
				v += a * snoise(p);
				p *= 2.0;
				a *= 0.5;
			}
			return v;
		}

		void main() {
			// Centre + aspect-correct so the blob stays circular when stretched.
			vec2 uv = vUv * 2.0 - 1.0;
			float aspect = uResolution.x / uResolution.y;
			uv.x *= aspect;

			// Freeze time when the user prefers reduced motion.
			float t = mix(uTime, 0.0, uReduced);

			// Domain warping for organic, evolving motion.
			vec2 warp = vec2(
				fbm(uv * 1.1 + t * 0.14),
				fbm(uv * 1.1 + t * 0.14 + 5.7)
			);
			vec2 q = uv + warp * 0.55;

			// Noise field — drives colour mix and subtle radius modulation.
			float n = fbm(q * 1.0 + t * 0.10);

			// Blob mask — much larger now so it reads as ambient atmosphere
			// filling the hero, not a discrete ball with shading.
			float r = length(uv);
			float blobR = 1.05
			            + 0.03 * sin(t * 1.4)
			            + uAmplitude * 0.32
			            + n * 0.10;
			float blob = smoothstep(blobR, blobR - 0.55, r);

			// Colour: noise-driven mix biased toward primary so the orb reads
			// warm magenta-dominant rather than averaging into cold grey-violet
			// (cap accent contribution at 65%).
			float mixT = smoothstep(-0.5, 0.5, n) * 0.65;
			vec3 col = mix(uPrimary, uAccent, mixT);
			// Lift brightest noise zones toward white for a luminous "glow"
			// feel — fights the desaturation that low-alpha blending causes
			// over dark backgrounds.
			col = mix(col, vec3(1.0), 0.18);

			// Outer aura — soft halo beyond the core, also primary-leaning.
			float aura = smoothstep(blobR + 0.5, blobR + 0.02, r);
			vec3 auraCol = mix(uPrimary, uAccent, 0.35) * 0.65;
			auraCol = mix(auraCol, vec3(1.0), 0.10);

			vec3 finalCol = col * blob + auraCol * aura * (1.0 - blob);
			// Peak 0.55 brings back enough brand chroma to read as magenta
			// glow over dark backgrounds without dominating headline text.
			float alpha = clamp(blob * 0.55 + aura * 0.3, 0.0, 1.0);

			gl_FragColor = vec4(finalCol, alpha);
		}
	`;

	// Canvas-based color resolver — handles any CSS colour format (rgb,
	// oklch, hex, named) by letting the browser paint a 1×1 pixel and reading
	// it back as sRGB. Critical for Tailwind 4 + oklch tokens which modern
	// Chrome returns from `getComputedStyle` in `oklch(...)` form, not rgb.
	function cssColorToRgb(cssColor: string): [number, number, number] {
		const c = document.createElement('canvas');
		c.width = 1;
		c.height = 1;
		const ctx = c.getContext('2d');
		if (!ctx) return [0.5, 0.5, 0.5];
		ctx.fillStyle = cssColor;
		ctx.fillRect(0, 0, 1, 1);
		const d = ctx.getImageData(0, 0, 1, 1).data;
		return [d[0] / 255, d[1] / 255, d[2] / 255];
	}

	function readBrandColors() {
		const probe = document.createElement('div');
		probe.style.position = 'absolute';
		probe.style.visibility = 'hidden';
		document.body.appendChild(probe);
		probe.style.color = 'var(--color-primary)';
		const primary = cssColorToRgb(getComputedStyle(probe).color);
		probe.style.color = 'var(--color-accent)';
		const accent = cssColorToRgb(getComputedStyle(probe).color);
		document.body.removeChild(probe);
		return { primary, accent };
	}

	onMount(() => {
		if (!canvas || !wrapper) return;
		let cleanup: (() => void) | undefined;
		let disposed = false;
		// Lazy-load the WebGL lib so OGL (~50-100KB) is a deferred chunk, not in every page's initial bundle.
		void import('ogl').then((ogl) => {
			if (disposed || !canvas || !wrapper) return;
			cleanup = startWebGL(ogl);
		});
		return () => {
			disposed = true;
			cleanup?.();
		};
	});

	function startWebGL(ogl: typeof import('ogl')): (() => void) | undefined {
		const { Renderer, Program, Mesh, Triangle, Vec2, Vec3 } = ogl;
		if (!canvas || !wrapper) return;
		const reduceMotion = prefersReducedMotion.current;

		let renderer: Renderer;
		try {
			renderer = new Renderer({
				canvas,
				dpr: Math.min(window.devicePixelRatio || 1, 2),
				alpha: true,
				antialias: false
			});
		} catch {
			webglOk = false;
			return;
		}

		const gl = renderer.gl;
		gl.clearColor(0, 0, 0, 0);

		let colors = readBrandColors();

		const geometry = new Triangle(gl);
		const program = new Program(gl, {
			vertex: VERT,
			fragment: FRAG,
			uniforms: {
				uTime: { value: 0 },
				uResolution: { value: new Vec2() },
				uPrimary: { value: new Vec3(colors.primary[0], colors.primary[1], colors.primary[2]) },
				uAccent: { value: new Vec3(colors.accent[0], colors.accent[1], colors.accent[2]) },
				uAmplitude: { value: 0 },
				uReduced: { value: reduceMotion ? 1 : 0 }
			},
			transparent: true
		});

		const mesh = new Mesh(gl, { geometry, program });

		const resize = () => {
			if (!wrapper) return;
			const { width, height } = wrapper.getBoundingClientRect();
			renderer.setSize(width, height);
			program.uniforms.uResolution.value.set(width, height);
		};
		resize();

		const ro = new ResizeObserver(resize);
		ro.observe(wrapper);

		// Theme flip — re-read brand colours.
		const themeObserver = new MutationObserver(() => {
			colors = readBrandColors();
			const p = program.uniforms.uPrimary.value as Vec3;
			const a = program.uniforms.uAccent.value as Vec3;
			p.set(colors.primary[0], colors.primary[1], colors.primary[2]);
			a.set(colors.accent[0], colors.accent[1], colors.accent[2]);
		});
		themeObserver.observe(document.documentElement, {
			attributes: true,
			attributeFilter: ['class']
		});

		let raf = 0;
		const start = performance.now();
		let amp = 0;
		let inView = true;
		let tabVisible = !document.hidden;

		const loop = (now: number) => {
			raf = requestAnimationFrame(loop);
			const t = (now - start) / 1000;
			// Speech-like envelope built from three layers for an alive feel:
			//   1. baseline — continuous pulse fast enough to register on a
			//      first glance (no frozen moments)
			//   2. gate — frequent bursts of "speaking" at incommensurate
			//      frequencies so the rhythm never repeats predictably
			//   3. syllables — fast amplitude variation inside each burst
			// External `amplitude` overrides when louder (future audio coupling).
			const baseline = reduceMotion ? 0 : 0.1 + 0.1 * Math.sin(t * 2.5);
			const gate = reduceMotion ? 0 : Math.max(0, Math.sin(t * 0.9) * Math.sin(t * 1.3) * 2.0);
			const syllables = (Math.sin(t * 4.5) * 0.5 + 0.5) * (Math.sin(t * 7.0) * 0.5 + 0.5);
			const speech = baseline + gate * (0.3 + 0.4 * syllables);
			const target = Math.max(speech, amplitude);
			amp += (target - amp) * 0.35;
			program.uniforms.uTime.value = t;
			program.uniforms.uAmplitude.value = amp;
			renderer.render({ scene: mesh });
		};

		const start_ = () => {
			if (tabVisible && inView && !raf) raf = requestAnimationFrame(loop);
		};
		const stop_ = () => {
			if (raf) {
				cancelAnimationFrame(raf);
				raf = 0;
			}
		};

		raf = requestAnimationFrame(loop);

		const onVis = () => {
			tabVisible = !document.hidden;
			if (tabVisible) start_();
			else stop_();
		};
		document.addEventListener('visibilitychange', onVis);

		const io = new IntersectionObserver(
			([entry]) => {
				inView = entry.isIntersecting;
				if (inView) start_();
				else stop_();
			},
			{ rootMargin: '100px' }
		);
		io.observe(wrapper);

		return () => {
			stop_();
			document.removeEventListener('visibilitychange', onVis);
			io.disconnect();
			ro.disconnect();
			themeObserver.disconnect();
		};
	}
</script>

<div bind:this={wrapper} class={cn('pointer-events-none relative', className)} aria-hidden="true">
	{#if webglOk}
		<canvas bind:this={canvas} class="block h-full w-full"></canvas>
	{:else}
		<!-- CSS fallback: same brand-gradient blob, no animation. -->
		<div
			class="from-primary/40 via-accent/30 to-primary/20 absolute inset-1/4 rounded-full bg-gradient-to-br blur-3xl"
		></div>
	{/if}
</div>
