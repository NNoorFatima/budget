import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],

  // The React app lives under /app so the existing Jinja app keeps /.
  // Built asset URLs are absolute, so this prefix has to match the route
  // FastAPI serves index.html from.
  base: '/app/',

  resolve: {
    // `@/features/queue` instead of `../../../features/queue`. Moving a file
    // then stops breaking every import inside it.
    alias: { '@': path.resolve(import.meta.dirname, 'src') },
  },

  build: {
    // Straight into the directory FastAPI already mounts, so `npm run build`
    // is the whole deploy step - no copying, no second static mount.
    outDir: path.resolve(import.meta.dirname, '../budget/web/static/dist'),
    emptyOutDir: true,
  },

  server: {
    // Bind 0.0.0.0 so the dev server is reachable from the phone, same as
    // `python -m budget serve` does.
    host: true,
    proxy: {
      // Dev only. In production React and the API share an origin, so this
      // never runs and no CORS handling is needed anywhere.
      '/api': 'http://localhost:8000',
      // The icon and manifest still come from the Jinja app.
      '/static': 'http://localhost:8000',
    },
  },
})
