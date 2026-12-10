import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
// Tailwind is used by exactly one page — the ported ADS-B app under
// src/pages/AdsBData. The plugin has to be registered globally because that is
// the only place Vite accepts it, but what it actually emits is fenced: source
// scanning is pinned to that subtree and preflight is not imported at all.
// See src/pages/AdsBData/adsb.css for the whole arrangement.
import tailwindcss from '@tailwindcss/vite'
import path from 'path'
import fs from 'fs'


/**
 * The RAG chat pipelines (`/api/query`, `/api/chat`) can legitimately run
 * several minutes -- several chained LLM agent calls per request, confirmed
 * from the backend's own logs (one `/api/chat` run took 293s). nginx.conf
 * already accounts for this in production (`proxy_send_timeout 1d;
 * proxy_read_timeout 1d;`), but Vite's dev proxy had no equivalent override,
 * so it inherited Node's http.Server defaults: `requestTimeout` 5 minutes,
 * `headersTimeout` 60s. A slow-but-successful pipeline run (confirmed 200 OK
 * in the backend's own access log) still had its socket cut from under it
 * here, which is what a generic "Connection Error" in the chat UI actually
 * was -- not a crash, a client-side timeout on an answer the backend had
 * already produced or was about to.
 */
function longRunningApiTimeouts() {
  return {
    name: 'long-running-api-timeouts',
    configureServer(server) {
      if (server.httpServer) {
        server.httpServer.requestTimeout = 0
        server.httpServer.headersTimeout = 0
      }
    },
  }
}

// Answers 502 with a readable message when a proxied service cannot be reached, instead of an unhandled proxy error.
function reportUnreachable(name) {
  return (proxy) => {
    proxy.on('error', (err, _req, res) => {
      console.warn(`[proxy] ${name} unreachable: ${err.code || err.message}`)
      if (res && typeof res.writeHead === 'function' && !res.headersSent) {
        res.writeHead(502, { 'Content-Type': 'application/json' })
        res.end(JSON.stringify({ detail: `${name} service is unreachable` }))
      }
    })
  }
}

function serveSocialApp() {
  const mimeTypes = {
    '.js': 'application/javascript',
    '.mjs': 'application/javascript',
    '.css': 'text/css',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.json': 'application/json',
    '.woff': 'font/woff',
    '.woff2': 'font/woff2',
    '.html': 'text/html; charset=utf-8',
  }

  const handler = (req, res, next) => {
    if (!req.url || !req.url.startsWith('/social-app')) {
      return next()
    }

    const pathname = req.url.split('?')[0]

    // 1. If requesting a static file with an extension (.js, .css, .woff2, .svg, etc.)
    if (pathname.includes('.') && !pathname.endsWith('.html')) {
      let filePath = path.join(process.cwd(), 'dist', pathname)
      if (!fs.existsSync(filePath)) {
        filePath = path.join(process.cwd(), 'public', pathname)
      }
      if (fs.existsSync(filePath)) {
        try {
          const stat = fs.statSync(filePath)
          if (stat.isFile()) {
            const ext = path.extname(filePath).toLowerCase()
            res.setHeader('Content-Type', mimeTypes[ext] || 'application/octet-stream')
            res.setHeader('Content-Length', stat.size)
            res.setHeader('Cache-Control', 'no-cache')
            fs.createReadStream(filePath).pipe(res)
            return
          }
        } catch (err) {
          console.error('Error serving static social-app file:', err)
        }
      }
    }

    // 2. SPA routes under /social-app (e.g. /social-app, /social-app/, /social-app/social-analytics, etc.)
    let htmlPath = path.join(process.cwd(), 'dist', 'social-app', 'index.html')
    if (!fs.existsSync(htmlPath)) {
      htmlPath = path.join(process.cwd(), 'public', 'social-app', 'index.html')
    }
    if (fs.existsSync(htmlPath)) {
      try {
        const html = fs.readFileSync(htmlPath, 'utf8')
        res.setHeader('Content-Type', 'text/html; charset=utf-8')
        res.setHeader('Cache-Control', 'no-cache')
        res.end(html)
        return
      } catch (err) {
        console.error('Error serving social-app index.html:', err)
      }
    }

    next()
  }

  return {
    name: 'serve-social-app',
    configureServer(server) {
      server.middlewares.use(handler)
    },
    configurePreviewServer(server) {
      server.middlewares.use(handler)
    },
  }
}

export default defineConfig(({ mode }) => {
  // Vite does NOT populate process.env from .env for this file: the config is
  // bundled and evaluated before client env loading happens, and there is no
  // dotenv in this repo. So a bare `process.env.VITE_*` read at module scope
  // here would always be undefined unless someone exported it in the shell
  // first. loadEnv reads .env properly.
  //
  // The '' prefix loads unprefixed vars too, not just VITE_*. process.env still
  // takes precedence over .env, so a shell export remains an override.
  //
  // NEVER spread `env` into `define` -- with an empty prefix it holds every
  // secret in the file, and define would inline them into the client bundle.
  const env = loadEnv(mode, process.cwd(), '')

  return {
  plugins: [react(), tailwindcss(), longRunningApiTimeouts(), serveSocialApp()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('leaflet')) return 'vendor-leaflet'
        },
      },
    },
  },
  server: {
    port: 3000,
    watch: {
      // This monorepo contains independent backends and generated/git data;
      // none is frontend source and watching them exhausted host inotify quota.
      ignored: ['**/backend/**', '**/social_media/**', '**/.pair/**', '**/.git/**', '**/node_modules/**', '**/.venv/**', '**/dist/**'],
    },
    // The frontend talks to the unified backend through /api. ADS-B is an
    // in-tree page and its API is dispatched by that backend.
    proxy: {
      // Fake News & Propaganda: the Evidence Desk service, which is not part of the unified backend. Its own routes start at /api, so the
      // /api/factcheck prefix is removed on the way (nginx.conf does the same). This entry must stay ABOVE '/api': the first match wins.
      // The service refuses a POST whose Origin is not its own host (a cross-site guard for when it is opened directly); behind this
      // proxy the browser's Origin is the platform's, so the header is dropped here. Requests are still authenticated by the bearer token.
      // Unlike nginx.conf, this development proxy does not run the module-access check (/api/auth/module-access/propaganda-detection).
      '/api/factcheck': {
        target: env.VITE_FACTCHECK_UPSTREAM || 'http://192.168.200.23:8767',
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/api\/factcheck/, '/api'),
        timeout: 0,
        proxyTimeout: 0,
        configure: (proxy) => {
          reportUnreachable('Fake News & Propaganda')(proxy)
          proxy.on('proxyReq', (proxyReq) => proxyReq.removeHeader('origin'))
        },
      },
      '/api': {
        target: env.VITE_API_TARGET || 'http://localhost:8300',
        changeOrigin: true,
        // http-proxy's own timeouts, separate from the Node server-level ones
        // longRunningApiTimeouts() disables above -- 0 means no timeout, same
        // reasoning as that plugin.
        timeout: 0,
        proxyTimeout: 0,
      },
      // ADS-B basemap tiles: LAN tile server re-published same-origin (plain HTTP
      // upstream would be mixed content). nginx.conf carries the same mapping.
      '/adsb-tiles': {
        target: env.VITE_ADSB_TILE_UPSTREAM || 'http://10.10.180.241:8091',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/adsb-tiles/, ''),
      },
      // Social Monitoring is now self-hosted as static files under
      // public/social-app/ (see scripts/build-social-app.mjs) -- Vite serves
      // that directly, no proxy entry needed. Its /api/* calls go out as
      // /api/socialmon/* (baked in at build time via VITE_API_BASE_URL) and
      // are handled by the /api proxy above, same as every other module.
    },
  },
  preview: {
    port: 3001,
    proxy: {
      '/api': {
        target: env.VITE_API_TARGET || 'http://localhost:8302',
        changeOrigin: true,
      },
    },
  },
  }
})
