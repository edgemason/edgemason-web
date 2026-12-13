import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    colors: {
      paper: "#FFFFFF",
      ink: "#1F1F1F",
      rule: "#E1E3E1",
      measure: "#444746",
      mark: "#B3261E",
      accent: "#0B57D0",
      surface: "#F8FAFD",
      tint: "#F0F4F9",
    },
    fontFamily: {
      sans: ["var(--font-roboto)", "system-ui", "sans-serif"],
      mono: ["ui-monospace", "Consolas", "monospace"],
    },
    extend: {},
  },
  plugins: [],
};

export default config;
