import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// Output is served same-origin by FastAPI under /static/app/ and must satisfy
// the workbench CSP (script-src 'self'; style-src 'self'): one ES module entry,
// one stylesheet, stable file names, no inline scripts or styles.
export default defineConfig({
  plugins: [react()],
  base: '/static/app/',
  build: {
    outDir: '../web/app',
    emptyOutDir: true,
    target: 'es2022',
    modulePreload: false,
    cssCodeSplit: false,
    sourcemap: false,
    rollupOptions: {
      input: 'src/main.tsx',
      output: {
        entryFileNames: 'erp-react.js',
        chunkFileNames: 'erp-react-[name].js',
        assetFileNames: 'erp-react[extname]',
      },
    },
  },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.{ts,tsx}'],
  },
});
