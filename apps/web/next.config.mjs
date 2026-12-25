/** @type {import('next').NextConfig} */
const nextConfig = {
  experimental: { cpus: 1, agentUpgrade: "security", proxyTimeout: 300000 },
  async rewrites() {
    const api = process.env.AEROPKMECH_API_ORIGIN || 'http://127.0.0.1:8000';
    return [
      { source: '/api/:path*', destination: `${api}/api/:path*` },
      { source: '/vendor/:path*', destination: `${api}/vendor/:path*` },
      { source: '/app.js', destination: `${api}/app.js` },
      { source: '/api-client.js', destination: `${api}/api-client.js` },
      { source: '/mesh-loader.js', destination: `${api}/mesh-loader.js` },
      { source: '/camera-fit.js', destination: `${api}/camera-fit.js` },
      { source: '/style.css', destination: `${api}/style.css` },
    ];
  },
};
export default nextConfig;
