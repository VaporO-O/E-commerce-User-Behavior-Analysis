import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue()],
  build: {
    outDir: '../agent/static',
    emptyOutDir: false,
    license: { fileName: 'assets/licenses.txt' },
    rollupOptions: {
      output: {
        entryFileNames: 'chat.js',
        manualChunks(id) {
          if (id.includes('/node_modules/zrender/')) return 'renderer'
          if (id.includes('/node_modules/echarts/')) return 'charts'
        },
        chunkFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name][extname]',
      },
    },
  },
})
