import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'

// Served by the FastAPI app under /next/ (webapp/next_api.py). Dev: Vite on :5174, /api proxied to a local server.
const target = process.env.OPTLAB_API ?? 'http://localhost:8611'
const api = { '/api': { target, changeOrigin: true } }

export default defineConfig({
  base: '/next/',
  plugins: [react(), tailwindcss()],
  build: { outDir: 'dist', emptyOutDir: true, chunkSizeWarningLimit: 1400 },
  server: { port: 5174, strictPort: true, proxy: api },
  preview: { port: 5174, strictPort: true, proxy: api },
})
