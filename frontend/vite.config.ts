import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // Backend (uvicorn) binds 127.0.0.1:8000; explicit IPv4 avoids Windows ::1 lookup delay
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  test: { environment: "node" },
});
