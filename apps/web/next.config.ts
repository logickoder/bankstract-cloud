// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jeffery Orazulike

import path from 'node:path'
import { fileURLToPath } from 'node:url'

import type { NextConfig } from 'next'

const monorepoRoot = path.join(path.dirname(fileURLToPath(import.meta.url)), '../..')

// Env origins may arrive bare (host only) or with a trailing slash. Normalize both the same way.
function origin(raw: string | undefined): string | undefined {
  const trimmed = raw?.replace(/\/+$/, '')
  if (!trimmed) return undefined
  return /^https?:\/\//.test(trimmed) ? trimmed : `https://${trimmed}`
}

// The single prod web app: / marketing, /demo, /app dashboard. One Next runtime, one /_next,
// no basePath (each surface is a real route segment). Docs lives on Cloudflare Pages at /docs.
const config: NextConfig = {
  output: 'standalone',
  devIndicators: false,
  outputFileTracingRoot: monorepoRoot,
  transpilePackages: [
    '@bankstract/demo',
    '@bankstract/marketing',
    '@bankstract/seo',
    '@bankstract/types',
    '@bankstract/ui',
  ],
  // Keep the Node DB driver external so Next doesn't try to bundle it.
  serverExternalPackages: ['pg'],
  turbopack: {},
  // Local dev: proxy /docs from the docs dev server (port 3200) to keep one origin.
  // PaaS prod (Vercel, no Caddy in front): proxy /v1/*, /healthz, /readyz -> WORKER_URL and
  // /docs/* -> DOCS_UPSTREAM so bankstract.logickoder.dev keeps the same single-origin paths.
  rewrites() {
    if (process.env.NODE_ENV !== 'production') {
      const docs = process.env.DOCS_DEV_ORIGIN ?? 'http://localhost:3200'
      return Promise.resolve([{ source: '/docs/:path*', destination: `${docs}/docs/:path*` }])
    }
    if (!process.env.VERCEL && process.env.NEXT_ENABLE_PROXY_REWRITES !== '1') {
      return Promise.resolve([])
    }
    const rules: Array<{ source: string; destination: string }> = []
    const worker = origin(process.env.WORKER_URL)
    if (worker) {
      rules.push(
        { source: '/v1/:path*', destination: `${worker}/v1/:path*` },
        { source: '/healthz', destination: `${worker}/healthz` },
        { source: '/readyz', destination: `${worker}/readyz` },
      )
    }
    const docs = origin(process.env.DOCS_UPSTREAM)
    if (docs) {
      rules.push(
        // Pages 308s /docs to /docs/ and Next strips the slash, so a bare /docs would loop.
        { source: '/docs', destination: `${docs}/docs/` },
        { source: '/docs/:path*', destination: `${docs}/docs/:path*` },
      )
    }
    return Promise.resolve(rules)
  },
}

export default config
