/** @type {import('next').NextConfig} */

// Where the browser should send /api/* calls.
//
// In production the dashboard and the control plane sit behind the same nginx
// (infra/nginx/nginx.conf), so relative URLs resolve correctly and no origin
// needs to be baked into the bundle. `npm run dev` has no nginx in front of it,
// so the rewrite below forwards /api/* to the API container instead. Keeping the
// browser on relative URLs is what lets the dashboard work unchanged behind a
// reverse proxy, a preview host, or a custom domain.
const API_PROXY_TARGET = process.env.API_PROXY_TARGET ?? 'http://127.0.0.1:8000';

// Clickjacking defence. X-Frame-Options has no allow-list, so an embedded
// deployment (preview environment, partner portal) needs the CSP form. Default
// stays deny-everything; FRAME_ANCESTORS opts a named parent in deliberately.
const frameAncestors = process.env.FRAME_ANCESTORS;

const securityHeaders = [
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
  frameAncestors
    ? { key: 'Content-Security-Policy', value: `frame-ancestors ${frameAncestors}` }
    : { key: 'X-Frame-Options', value: 'DENY' },
];

const nextConfig = {
  reactStrictMode: true,
  output: 'standalone',
  poweredByHeader: false,
  async headers() {
    return [{ source: '/:path*', headers: securityHeaders }];
  },
  async rewrites() {
    return [
      { source: '/api/:path*', destination: `${API_PROXY_TARGET}/api/:path*` },
      { source: '/health', destination: `${API_PROXY_TARGET}/health` },
    ];
  },
};

module.exports = nextConfig;
