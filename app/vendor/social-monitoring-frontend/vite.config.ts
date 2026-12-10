import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // Self-hosted inside Fotress_SNSF under /social-app/ (see that repo's
  // vite.config.js / nginx.conf) -- base makes every built asset URL already
  // carry the right prefix, instead of byte-rewriting the bundle at proxy time.
  base: '/social-app/',
})
