import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // Fail if 5173 is taken: the backend's CORS settings expect this exact port.
  server: { port: 5173, strictPort: true },
});
