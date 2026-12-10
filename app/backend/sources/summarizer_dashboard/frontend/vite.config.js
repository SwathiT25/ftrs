import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

export default defineConfig(({ mode }) => {
  // Vite does not auto-populate process.env from .env for the config file
  // itself (only for client code, via import.meta.env) -- loadEnv() is the
  // explicit call needed to actually read .env/.env.local here. Third arg
  // '' loads every var, not just VITE_-prefixed ones, since this runs in
  // Node config context, not the client bundle.
  const env = loadEnv(mode, process.cwd(), '')

  return {
    plugins: [react()],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
      },
    },
    server: {
      port: 3010,
      // Only matters when VITE_API_BASE_URL is empty (client code then uses
      // relative /api/* paths -- see src/apiConfig.js). When it's set, the
      // client calls that absolute URL directly and this proxy is unused.
      proxy: {
        '/api': {
          target: env.VITE_API_BASE_URL || 'http://localhost:8400',
          changeOrigin: true,
        }
      }
    }
  }
})
