/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: "var(--bg)",
        panel: "var(--panel)",
        raised: "var(--raised)",
        soft: "var(--soft)",
        line: "var(--line)",
        strong: "var(--line-strong)",
        ink: "var(--ink)",
        dim: "var(--dim)",
        faint: "var(--faint)",
        accent: "var(--accent)",
        accentSoft: "var(--accent-soft)",
        accentInk: "var(--accent-ink)",
        danger: "var(--danger)",
        success: "var(--success)",
        warn: "var(--warn)",
      },
      borderRadius: {
        xl: "14px",
        "2xl": "18px",
        "3xl": "22px",
      },
      fontFamily: {
        sans: ["var(--font-ui)"],
        mono: ["var(--font-mono)"],
      },
      boxShadow: {
        glass: "0 18px 48px -24px rgba(0, 0, 0, 0.75), inset 0 1px 0 rgba(255, 255, 255, 0.04)",
        glow: "0 0 0 1px var(--line-strong), 0 0 34px -10px var(--glow)",
        lift: "0 12px 32px -18px rgba(0, 0, 0, 0.8)",
      },
    },
  },
  plugins: [],
};
