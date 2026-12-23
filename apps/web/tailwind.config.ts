import type { Config } from "tailwindcss";

/**
 * Every colour a screen names is a theme colour.
 *
 * The screens were written in dark-theme tones (text-slate-400, border-slate-800,
 * bg-rose-950/20 ...). Each of those names now reads a variable that
 * app/globals.css sets once per theme, so a tone, at any opacity, is right in
 * both. Text, backgrounds and borders have separate variables because the same
 * name means different things in each: `text-slate-900` is ink, `bg-slate-900` a
 * panel.
 */
const token = (name: string) => `rgb(var(--${name}) / <alpha-value>)`;
const scale = (steps: number[], name: (step: number) => string) =>
  Object.fromEntries(steps.map((step) => [step, token(name(step))]));

const HUES = ["emerald", "rose", "amber", "sky", "violet"] as const;
const hueText = Object.fromEntries(
  HUES.map((hue) => [hue, scale([100, 200, 300, 400, 500, 600, 700, 900], (step) => (step === 100 || step === 900 ? `${hue}-strong` : `${hue}-text`))]),
);
const hueFill = Object.fromEntries(
  HUES.map((hue) => [hue, { ...scale([300, 400, 500, 700], () => `${hue}-fill`), 50: token(`${hue}-tint`), ...scale([900, 950], () => `${hue}-tint`) }]),
);
const slateText = scale([100, 200, 300, 400, 500, 600, 700, 800, 900], (step) =>
  step <= 200 ? "ink-1" : step === 300 ? "ink-2" : step === 400 ? "ink-3" : step <= 600 ? "ink-4" : "ink-strong",
);
const slateLine = {
  ...scale([200, 300], () => "line"),
  ...scale([400, 500, 600], () => "line-strong"),
  ...scale([700, 800, 900], () => "line"),
};

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./features/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  // `dark:` follows the app's own theme switch (html[data-theme]), not the
  // operating system. Left as the default ("media"), a screen written as
  // `text-slate-900 dark:text-white` drew dark text on the dark theme whenever
  // Windows itself was set to light, and the reverse.
  darkMode: ["selector", '[data-theme="dark"]'],
  theme: {
    extend: {
      colors: {
        bullish: token("emerald-text"),
        bearish: token("rose-text"),
        watch: token("amber-text"),
      },
      // Softer corners than Tailwind's own steps, for the whole app at once.
      borderRadius: { md: "0.75rem", lg: "0.875rem", xl: "1.25rem" },
      textColor: { white: token("ink-1"), slate: slateText, ...hueText },
      fill: { slate: slateText },
      stroke: { slate: { ...slateLine, 900: token("surface-rgb") } },
      borderColor: { white: token("overlay"), slate: slateLine, ...hueFill },
      divideColor: { slate: slateLine },
      backgroundColor: {
        terminal: { 950: "transparent", 900: "var(--glass-surface)", 800: "var(--glass-muted)" },
        slate: { 500: token("overlay"), ...scale([600, 700], () => "sunk-strong"), ...scale([800, 900, 950], () => "sunk") },
        ...hueFill,
      },
      boxShadowColor: { black: token("shade") },
    },
  },
  plugins: [],
};

export default config;
