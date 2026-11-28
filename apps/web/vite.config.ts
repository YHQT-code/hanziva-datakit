import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    // The API compares the browser Origin with Host for mutating requests.
    proxy: { '/api': { target: 'http://127.0.0.1:18765', changeOrigin: false } },
  },
  build: { outDir: '../../src/datakit/web', emptyOutDir: true },
})
