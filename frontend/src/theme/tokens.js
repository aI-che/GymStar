// The one source of design tokens (docs/15 §4). MUI, antd and the Tailwind @theme block in
// static/src/app.css use these values; tests/frontend checks that Tailwind did not drift.
export const tokens = {
  brand: { 50: "#ebf7ff", 100: "#d4ebff", 600: "#1467c2", 700: "#0053a5", 900: "#092a57" },
  slate: {
    50: "#f8fafc", 100: "#f1f5f9", 200: "#e2e8f0", 300: "#cbd5e1", 400: "#94a3b8",
    500: "#64748b", 600: "#475569", 700: "#334155", 800: "#1e293b", 900: "#0f172a",
  },
  status: {
    success: "#15803d", info: "#0e7490", warning: "#b45309", danger: "#be123c", neutral: "#64748b",
  },
  // Chart series: brand first, then hues that stay apart for colour-blind readers.
  series: ["#1467c2", "#0e9f9a", "#e0a100", "#c2410c", "#7c3aed", "#64748b"],
  radius: { control: 8, card: 12 },
  font: '"Inter Variable", ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
};
