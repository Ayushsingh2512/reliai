import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'RELIAI_')
  const proxy = { '/api': env.RELIAI_API_TARGET || 'http://localhost:8001' }
  return { plugins: [react()], server: { proxy }, preview: { proxy } }
})
