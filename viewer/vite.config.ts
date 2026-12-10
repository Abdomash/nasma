import { createReadStream, existsSync, readdirSync, statSync } from 'node:fs'
import path from 'node:path'
import babel from '@rolldown/plugin-babel'
import tailwindcss from '@tailwindcss/vite'
import react, { reactCompilerPreset } from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

/**
 * Dev only: serve the repository's `runs/` folder read-only under `/__runs/`, so
 * `npm run dev` opens with local results already loaded. The built site never
 * contains this; there, users open a folder from their own disk.
 */
function localRuns(): Plugin {
  const root = path.resolve(import.meta.dirname, process.env.NASMA_RUNS ?? '../runs')
  return {
    name: 'nasma-local-runs',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use('/__runs', (req, res) => {
        const rel = decodeURIComponent((req.url ?? '/').split('?')[0]).replace(/^\/+/, '')
        const target = path.resolve(root, rel)
        if ((target !== root && !target.startsWith(root + path.sep)) || !existsSync(target)) {
          res.statusCode = 404
          res.end()
          return
        }
        res.setHeader('x-runs-root', root)
        if (statSync(target).isDirectory()) {
          const entries = readdirSync(target, { withFileTypes: true })
            .filter((e) => !e.name.startsWith('.'))
            .map((e) => ({ name: e.name, kind: e.isDirectory() ? 'directory' : 'file' }))
          res.setHeader('content-type', 'application/json')
          res.end(JSON.stringify(entries))
          return
        }
        res.setHeader('content-type', 'text/plain; charset=utf-8')
        // `Source.head` asks for the first bytes of a file; serve just those.
        const range = /^bytes=0-(\d+)$/.exec(req.headers.range ?? '')
        const size = statSync(target).size
        const end = range ? Math.min(Number(range[1]), size - 1) : -1
        if (range && end >= 0) {
          res.statusCode = 206
          res.setHeader('content-range', `bytes 0-${end}/${size}`)
        }
        // A file it can't read (one a container wrote as root) fails this request, not the server.
        createReadStream(target, end >= 0 ? { end } : {})
          .on('error', () => {
            if (!res.headersSent) res.statusCode = 403
            res.end()
          })
          .pipe(res)
      })
    },
  }
}

export default defineConfig({
  base: './',
  // React Compiler memoizes components and hooks, so the code needs few manual useMemo/useCallback.
  plugins: [react(), babel({ presets: [reactCompilerPreset()] }), tailwindcss(), localRuns()],
  // The docs pages and their order are bundled from the repository's docs/, one level up: serve
  // that, not the whole repository.
  server: { fs: { allow: ['.', '../docs'] } },
  resolve: { alias: { '@': path.resolve(import.meta.dirname, 'src') } },
})
