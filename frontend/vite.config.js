// Build the React islands locally into static/dist/ before starting Django.
import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const here = (p) => fileURLToPath(new URL(p, import.meta.url));

export default defineConfig({
  plugins: [react()],
  base: "/static/dist/",
  build: {
    outDir: here("../static/dist"),
    emptyOutDir: true,
    manifest: "manifest.json",
    chunkSizeWarningLimit: 1500,
    rollupOptions: { input: { app: here("src/main.jsx") } },
  },
});
