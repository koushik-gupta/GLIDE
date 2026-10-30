import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { fileURLToPath } from 'node:url'

/**
 * Vite build for the settings window.
 *
 * The output is a plain static bundle in `dist/`, which is what the Rust
 * daemon ships as its embedded UI assets — there is no server-side step at
 * runtime, so nothing here may depend on a Node process being alive.
 *
 * `base: './'` is load-bearing: the window is served from
 * http://127.0.0.1:8787/, and relative asset paths keep the bundle working
 * from any mount point the daemon chooses.
 */
export default defineConfig({
  base: './',
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // The window is a fixed-size desktop surface on a known runtime, so the
    // browser targets can be modern; no legacy transpilation is needed.
    target: 'chrome110',
  },
})
