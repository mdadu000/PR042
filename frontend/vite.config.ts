import { defineConfig } from 'vitest/config'
import { loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  return {
    plugins: [react(), tailwindcss()],
    server: { host: '127.0.0.1', proxy: { '/api': env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8000' } },
    test: { environment: 'jsdom', setupFiles: './src/testSetup.ts', restoreMocks: true },
  }
})
