import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

const apiProxy = {
  target: process.env.SUITE_DEV_API_URL || 'http://127.0.0.1:8080',
  changeOrigin: false, // Flask compares the browser's Origin with the forwarded Host.
};

export default defineConfig({
  plugins: [react()],
  build: {
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [{
            name: 'route-shared',
            // Keep shared editor helpers and icons together without grouping routes.
            test: /\/(?:lucide-react\/dist\/esm\/icons\/(?:plus|download|copy|file-text)\.mjs|src\/(?:configDiff|copyText|dnsListeners|downloadText|pagination|useToast|components\/ListPagination)\.tsx?)$/,
            minShareCount: 2,
            includeDependenciesRecursively: false,
          }],
        },
      },
    },
  },
  server: {
    proxy: {
      '/api': apiProxy,
      '/auth': apiProxy,
    },
  },
});
