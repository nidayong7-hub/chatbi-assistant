import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: ["class"],
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        cb: {
          bg: "#F8FAFC",
          surface: "#FFFFFF",
          "surface-2": "#F1F5F9",
          border: "#E2E8F0",
          "border-strong": "#CBD5E1",
          text: "#0F172A",
          "text-2": "#334155",
          "text-3": "#64748B",
          "text-4": "#94A3B8",
          primary: "#1D4ED8",
          "primary-hover": "#1E40AF",
          "primary-soft": "#EFF6FF",
          "primary-border": "#BFDBFE",
          emerald: "#047857",
          "emerald-bg": "#ECFDF5",
          "emerald-border": "#A7F3D0",
          amber: "#B45309",
          "amber-bg": "#FFFBEB",
          "amber-border": "#FDE68A",
          indigo: "#3730A3",
          "indigo-bg": "#EEF2FF",
          "indigo-border": "#C7D2FE",
          purple: "#6D28D9",
          "purple-bg": "#F5F3FF",
          "purple-border": "#DDD6FE",
          rose: "#BE123C",
          "rose-bg": "#FFF1F2",
          "rose-border": "#FECDD3",
        },
      },
      fontFamily: {
        sans: [
          "-apple-system",
          "BlinkMacSystemFont",
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          '"Noto Sans SC"',
          "Inter",
          "system-ui",
          "sans-serif",
        ],
        mono: [
          '"JetBrains Mono"',
          '"SF Mono"',
          '"Fira Code"',
          "Menlo",
          "Consolas",
          "monospace",
        ],
      },
      boxShadow: {
        "cb-xs": "0 1px 2px rgba(15, 23, 42, 0.04)",
        "cb-sm":
          "0 2px 6px rgba(15, 23, 42, 0.06), 0 1px 2px rgba(15, 23, 42, 0.04)",
        "cb-lg":
          "0 16px 40px rgba(15, 23, 42, 0.16), 0 4px 12px rgba(15, 23, 42, 0.06)",
      },
    },
  },
  plugins: [],
};

export default config;
