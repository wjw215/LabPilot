import {defineConfig} from 'vite'
export default defineConfig({publicDir:false,build:{outDir:'local-dist',rollupOptions:{input:'local.html'}}})
