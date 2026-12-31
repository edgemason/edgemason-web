import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    colors: {
      paper: "#EEF0EC",
      "paper-2": "#E4E7E1",
      card: "#FBFCFA",
      ink: "#0D0F10",
      "ink-soft": "#343A3B",
      signal: "#35D483",
      "signal-deep": "#1F7A53",
      "signal-ink": "#07160F",
      muted: "#9AA6A0",
      "muted-2": "#5B6460",
      line: "#CBD1CB",
      // aliases kept so older utility names keep working
      rule: "#CBD1CB",
      measure: "#5B6460",
      mark: "#A5341F",
      accent: "#1F7A53",
      surface: "#E4E7E1",
      tint: "#E4E7E1",
    },
    fontFamily: {
      sans: ["var(--font-plex-sans)", "system-ui", "sans-serif"],
      display: ["var(--font-space-grotesk)", "system-ui", "sans-serif"],
      mono: ["var(--font-plex-mono)", "ui-monospace", "monospace"],
    },
    extend: {},
  },
  plugins: [],
};

export default config;
