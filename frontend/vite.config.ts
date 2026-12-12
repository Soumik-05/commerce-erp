/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const API = process.env.API_URL ?? "http://127.0.0.1:8000";
const paths = ["/auth", "/me", "/items", "/partners", "/warehouses", "/purchase-orders", "/sales-orders",
  "/production-orders", "/reports", "/users", "/health"];

// Served by the backend at /app (same origin as the API), so there is no CORS in production.
export default defineConfig({
  base: "/app/",
  plugins: [react()],
  server: { port: 5173, proxy: Object.fromEntries(paths.map((p) => [p, API])) },
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test/setup.ts"], css: false },
});
