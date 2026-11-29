import {defineConfig} from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'
import {fileURLToPath} from 'node:url'

const root = path.dirname(fileURLToPath(import.meta.url))
const output = path.resolve(root, '../reader')
// Same PurposeBridge entry and native Markdown/Markmap stack as the existing build.
// No environment/config discovery outside this source collection and no public/ copy.
export default defineConfig({
  root,
  base: './',
  publicDir: false,
  envDir: root,
  plugins: [react(), tailwindcss()],
  resolve: {alias: {'@': path.join(root, 'src')}},
  define: {
    __APP_VERSION__: JSON.stringify('0.1.0'),
    'import.meta.env.VITE_API_BASE_URL': JSON.stringify('/api'),
  },
  build: {
    outDir: output,
    emptyOutDir: true,
    rollupOptions: {
      input: path.join(root, 'index.html'),
      output: {manualChunks: {
        markdown: ['react-markdown', 'react-syntax-highlighter', 'remark-gfm', 'remark-math', 'rehype-katex'],
        markmap: ['markmap-lib', 'markmap-view', 'markmap-toolbar', 'markmap-common'],
        vendor: ['react', 'react-dom'],
      }},
    },
  },
})
