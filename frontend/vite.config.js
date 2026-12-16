import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Both `npm run dev` and `npm run preview` proxy /api to the local FastAPI backend,
// so the app always calls same-origin /api/... (as it does on Vercel).
// BACKEND_URL overrides the target, e.g. when port 8000 is taken by another service:
//   uvicorn backend.main:app --port 8010   and   BACKEND_URL=http://127.0.0.1:8010 npm run dev
const apiProxy = {
  '/api': {
    target: process.env.BACKEND_URL || 'http://127.0.0.1:8000',
    changeOrigin: true,
  },
};

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: apiProxy,
  },
  preview: {
    proxy: apiProxy,
  },
});
