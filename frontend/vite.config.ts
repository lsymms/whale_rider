import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const publicHost = process.env.PUBLIC_HTTPS_HOST || "whaleriding.duckdns.org";

export default defineConfig({
  plugins: [react()],
  server: {
    allowedHosts: [publicHost],
    proxy: {
      "/api": process.env.VITE_API_PROXY_TARGET || "http://127.0.0.1:8787",
    },
  },
});
