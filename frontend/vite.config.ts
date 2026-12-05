import { defineConfig, loadEnv, type ProxyOptions } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'RELIAI_')
  const apiProxy: ProxyOptions = {
    target: env.RELIAI_API_TARGET || 'http://localhost:8001',
    configure(proxy) {
      proxy.on('error', (error, request) => {
        const path = request.url?.split('?', 1)[0]
        const code = 'code' in error ? error.code : error.name
        console.error(`API proxy ${request.method} ${path}: ${code}`)
      })
    },
  }
  const proxy = { '/api': apiProxy }
  return { plugins: [react(), tailwindcss()], server: { proxy }, preview: { proxy } }
})
