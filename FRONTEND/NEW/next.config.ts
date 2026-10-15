import type {NextConfig} from 'next';
import path from 'node:path';

const nextConfig:NextConfig={
  distDir:process.env.NEXT_DIST_DIR||'.next',
  ...(process.env.LENS_PORTABLE_BUILD==='1'?{output:'standalone' as const,outputFileTracingRoot:path.resolve(__dirname)}:{}),
  reactStrictMode:true,
  poweredByHeader:false
};
export default nextConfig;
