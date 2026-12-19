import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // Vite's dev preview stays at /; GitHub Pages serves this repository under its project path.
  base: process.env.GITHUB_ACTIONS ? '/Edit-OCR-PDF/' : '/',
  server: {
    allowedHosts: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true } },
  },
});
