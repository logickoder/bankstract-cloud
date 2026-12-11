// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jeffery Orazulike

import type { NextRequest } from 'next/server'

// Hop-by-hop + identity headers we must not forward upstream. content-length is dropped so a
// streamed (chunked) body isn't described by a stale length.
const STRIP_HEADERS = new Set([
  'content-length',
  'connection',
  'transfer-encoding',
  'keep-alive',
  'host',
  'cookie',
  'accept-encoding',
  // Client-settable identity headers: a visitor must never pick its own rate-limit bucket.
  'x-forwarded-for',
  'x-real-ip',
  'cf-connecting-ip',
  'x-vercel-forwarded-for',
  'x-demo-client-ip',
  'x-first-party-client-ip',
])

export function jsonError(message: string, status: number): Response {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

// The visitor IP as our own edge saw it. Vercel sets x-vercel-forwarded-for (and overwrites
// x-forwarded-for), so a visitor cannot forge either there. Self-host falls back to the left-most
// x-forwarded-for hop. cf-connecting-ip is never read: nothing is Cloudflare-proxied, so it is
// attacker-controlled.
function pickClientIp(request: NextRequest): string {
  const forwarded = request.headers.get('x-vercel-forwarded-for') ?? request.headers.get('x-forwarded-for')
  return forwarded?.split(',')[0]?.trim() ?? ''
}

// WORKER_URL is server-only + runtime-settable (preferred for self-host); falls back to
// NEXT_PUBLIC_API_URL for local dev. The browser never sees either or the key - it posts to the
// same-origin proxy, which attaches DEMO_API_KEY here. Returns null (and logs) when misconfigured.
export function workerConfig(): { base: string; apiKey: string } | null {
  const apiKey = process.env.DEMO_API_KEY
  const base = process.env.WORKER_URL ?? process.env.NEXT_PUBLIC_API_URL
  if (!apiKey || !base) {
    console.error('demo proxy misconfigured: DEMO_API_KEY or WORKER_URL is unset')
    return null
  }
  return { base, apiKey }
}

// Copy the client headers (minus hop-by-hop and identity), attach the demo bearer, and pin the
// visitor IP in x-demo-client-ip. The worker reads it only for demo-key requests, so its per-IP
// rate limit sees the visitor, not this proxy's shared egress IP.
export function proxyHeaders(request: NextRequest, apiKey: string): Headers {
  const headers = new Headers()
  for (const [key, value] of request.headers) {
    if (!STRIP_HEADERS.has(key.toLowerCase())) headers.set(key, value)
  }
  headers.set('authorization', `Bearer ${apiKey}`)
  const clientIp = pickClientIp(request)
  if (clientIp) headers.set('x-demo-client-ip', clientIp)
  return headers
}

// Stream the multipart upload straight through (duplex). Do NOT call request.formData(): it drains
// the single-consumption body and loses the 50MB stream + the multipart boundary.
export function uploadInit(request: NextRequest, apiKey: string): RequestInit & { duplex: 'half' } {
  return {
    method: 'POST',
    body: request.body,
    headers: proxyHeaders(request, apiKey),
    signal: request.signal,
    duplex: 'half',
  }
}

// fetch that never throws: returns null on a network error so callers map one 502.
export async function tryFetch(url: URL, init?: RequestInit): Promise<Response | null> {
  try {
    return await fetch(url, init)
  } catch {
    return null
  }
}
