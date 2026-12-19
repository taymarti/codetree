import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { syncApi } from './sync-api';

// `npm run dev` serves on :4011 and proxies Deephaven's JS API, gRPC-web and websockets to the
// Deephaven server (deephaven/run_server.py, 127.0.0.1:10001 by default), so the app talks to a single origin.
const target = process.env.DH_URL ?? 'http://127.0.0.1:10001';
const proxy = Object.fromEntries(
  ['/jsapi', '/js-plugins', '^/arrow\..*', '^/io\.deephaven\..*'].map(p => [p, { target, changeOrigin: true, ws: true }]),
);

// Bound to 127.0.0.1 only (IPv4: tailscale serve forwards there). allowedHosts lets `tailscale serve` (which proxies from the
// tailnet to localhost) through with its *.ts.net Host header, so the iPhone can reach the app.
const allowedHosts = ['.ts.net'];

export default defineConfig({
  plugins: [react(), syncApi()],
  // strictPort: fail rather than drift to 4012, which tailscale serve and the supervisor wouldn't know about.
  server: { host: '127.0.0.1', port: 4011, strictPort: true, proxy, allowedHosts },
  preview: { host: '127.0.0.1', port: 4011, strictPort: true, proxy, allowedHosts },
  build: { target: 'es2022' },
});
