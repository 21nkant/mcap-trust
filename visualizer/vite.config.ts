import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Relative base, so dist/ can be served from any path (GitHub Pages, a CI artifact host).
export default defineConfig({ base: './', plugins: [react(), tailwindcss()], build: { chunkSizeWarningLimit: 800 } /* three.js, loaded after the panels */ });
