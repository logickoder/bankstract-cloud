// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jeffery Orazulike

import { NextRequest } from 'next/server'
import { describe, expect, it } from 'vitest'

import { proxyHeaders } from './_shared'

function req(headers: Record<string, string>): NextRequest {
  return new NextRequest('https://bankstract.logickoder.dev/api/parse', { headers })
}

describe('proxyHeaders client IP', () => {
  it('pins the Vercel-observed visitor IP in x-demo-client-ip', () => {
    const h = proxyHeaders(req({ 'x-vercel-forwarded-for': '203.0.113.5', 'x-forwarded-for': '203.0.113.5' }), 'k')
    expect(h.get('x-demo-client-ip')).toBe('203.0.113.5')
  })

  it('never trusts a client-set cf-connecting-ip', () => {
    const h = proxyHeaders(req({ 'cf-connecting-ip': '6.6.6.6', 'x-forwarded-for': '203.0.113.5' }), 'k')
    expect(h.get('x-demo-client-ip')).toBe('203.0.113.5')
    expect(h.get('cf-connecting-ip')).toBeNull()
  })

  it('drops a client-supplied x-demo-client-ip when no IP is known', () => {
    const h = proxyHeaders(req({ 'x-demo-client-ip': '6.6.6.6' }), 'k')
    expect(h.get('x-demo-client-ip')).toBeNull()
  })

  it('does not forward identity headers upstream', () => {
    const h = proxyHeaders(req({ 'x-forwarded-for': '203.0.113.5', 'x-first-party-client-ip': '6.6.6.6' }), 'k')
    expect(h.get('x-forwarded-for')).toBeNull()
    expect(h.get('x-first-party-client-ip')).toBeNull()
    expect(h.get('authorization')).toBe('Bearer k')
  })
})
