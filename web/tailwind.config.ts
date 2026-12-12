import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    colors: {
      paper: "#F3F0E8",
      ink: "#15181D",
      rule: "#D5CFBE",
      measure: "#767168",
      mark: "#D43F2E",
    },
    fontFamily: {
      sans: ["var(--font-plex-mono)", "monospace"],
      mono: ["var(--font-plex-mono)", "monospace"],
    },
    extend: {},
  },
  plugins: [],
};

export default config;
