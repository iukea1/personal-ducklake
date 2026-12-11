import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { defineConfig } from 'vite'
import { mockAssistant } from './mock-assistant.ts'

const api = { '/api': { target: 'http://localhost:8600', changeOrigin: true } }

export default defineConfig({
  // MOCK_ASSISTANT=unavailable|available|cap: dev-only stand-in for /api/assistant/* (see mock-assistant.ts)
  plugins: [react(), tailwindcss(), ...(process.env.MOCK_ASSISTANT ? [mockAssistant(process.env.MOCK_ASSISTANT)] : [])],
  build: { outDir: 'dist', emptyOutDir: true, chunkSizeWarningLimit: 1200 },
  server: { port: 5173, strictPort: true, host: true, proxy: api },
  preview: { port: 5173, strictPort: true, host: true, proxy: api },
})
