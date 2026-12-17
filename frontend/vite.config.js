import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// The React app always calls /api/... on its own origin.
// - Development: Vite forwards /api to the FastAPI server (API_PROXY_TARGET in the project's .env).
// - Production: Caddy serves the built files and forwards /api to the backend container.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '..', '')
  const target = env.API_PROXY_TARGET || 'http://127.0.0.1:8000'
  return {
    plugins: [react()],
    server: {
      port: 5173,
      strictPort: true,
      proxy: { '/api': { target, changeOrigin: true } },
    },
  }
})
