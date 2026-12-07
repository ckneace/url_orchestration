import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api/urls': {
        target: process.env.SHORTENER_API_ORIGIN || 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
});
