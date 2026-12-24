import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const apiProxyTarget = process.env.VITE_API_PROXY_TARGET?.trim() || "http://127.0.0.1:8000";
const webRoot = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  // Resolve index.html and every relative asset from apps/web even when the
  // npm command is launched through a repository-root task runner.
  root: webRoot,
  build: {
    outDir: "dist",
  },
  optimizeDeps: {
    include: ["react", "react-dom/client"],
  },
  server: {
    host: "127.0.0.1",
    allowedHosts: ["paperdex.localhost"],
    strictPort: true,
    fs: {
      // Vite can be launched from the repository root or apps/web. Keep the
      // allow-list anchored to this config so @fontsource assets resolve in
      // both cases without disabling Vite's filesystem protection.
      allow: [webRoot],
    },
    proxy: {
      "/api": {
        target: apiProxyTarget,
        changeOrigin: true,
      },
      "/health": {
        target: apiProxyTarget,
        changeOrigin: true,
      },
    },
    warmup: {
      clientFiles: ["./src/main.jsx"],
    },
  },
  plugins: [react()],
});
