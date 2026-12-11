// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jeffery Orazulike

import { PGlite } from '@electric-sql/pglite'
import { betterAuth } from 'better-auth'
import { drizzleAdapter } from 'better-auth/adapters/drizzle'
import { eq } from 'drizzle-orm'
import { drizzle, type PgliteDatabase } from 'drizzle-orm/pglite'
import { beforeAll, describe, expect, it } from 'vitest'

import * as schema from './schema'

// Smoke test for the better-auth x drizzle-orm pairing. The overage-audit security pass bumped
// drizzle-orm 0.39 -> 0.45 (GHSA-gpj5-g38j-94v9, SQL identifier escaping). 0.45.2 is exactly
// better-auth's declared peer, but the route/component tests mock the session, so nothing here
// actually drove the adapter's generated SQL. This boots a real better-auth over the SAME drizzle
// pg adapter the app uses (in-process PGlite Postgres, no Next/Resend coupling) and runs sign-up +
// sign-in, so create + the findOne WHERE path (the escaping the advisory touched) execute against 0.45.

// Mirrors src/lib/db/schema.ts.
const DDL = `
  CREATE TABLE "user" (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    email_verified BOOLEAN NOT NULL DEFAULT false,
    image TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    paystack_customer_id TEXT,
    subscription_tier TEXT,
    subscription_status TEXT,
    api_keys_issued_at TEXT
  );
  CREATE TABLE session (
    id TEXT PRIMARY KEY,
    expires_at TIMESTAMPTZ NOT NULL,
    token TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL,
    ip_address TEXT,
    user_agent TEXT,
    user_id TEXT NOT NULL REFERENCES "user"(id) ON DELETE CASCADE
  );
  CREATE TABLE account (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    access_token TEXT,
    refresh_token TEXT,
    id_token TEXT,
    access_token_expires_at TIMESTAMPTZ,
    refresh_token_expires_at TIMESTAMPTZ,
    scope TEXT,
    password TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL
  );
  CREATE TABLE verification (
    id TEXT PRIMARY KEY,
    identifier TEXT NOT NULL,
    value TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
  );
`

const EMAIL = 'dev@acme.test'
const PASSWORD = 'correct-horse-battery-staple'

// A factory so `auth`'s type is the concrete instance (ReturnType<typeof betterAuth> collapses
// to the generic Auth<BetterAuthOptions>, which the specific config is not assignable to).
function buildAuth(database: PgliteDatabase<typeof schema>) {
  return betterAuth({
    baseURL: 'http://localhost:3000',
    secret: 'smoke-test-secret-not-a-real-key',
    database: drizzleAdapter(database, { provider: 'pg', schema }),
    // Password is enabled only here to drive create + findOne without the magic-link round-trip;
    // the app itself keeps emailAndPassword disabled. This test targets the DB adapter, not policy.
    emailAndPassword: { enabled: true },
    user: {
      additionalFields: {
        paystackCustomerId: { type: 'string', required: false },
        subscriptionTier: { type: 'string', required: false },
        subscriptionStatus: { type: 'string', required: false },
        apiKeysIssuedAt: { type: 'string', required: false },
      },
    },
  })
}

let db: PgliteDatabase<typeof schema>
let auth: ReturnType<typeof buildAuth>

beforeAll(async () => {
  const client = new PGlite()
  await client.exec(DDL)
  db = drizzle({ client, schema })
  auth = buildAuth(db)
})

describe('better-auth x drizzle-orm adapter (in-process PGlite)', () => {
  it('creates a user row through the adapter on sign-up', async () => {
    await auth.api.signUpEmail({ body: { email: EMAIL, password: PASSWORD, name: 'ACME Dev' } })

    const rows = await db.select().from(schema.user).where(eq(schema.user.email, EMAIL))
    expect(rows).toHaveLength(1)
    expect(rows[0]!.email).toBe(EMAIL)
  })

  it('signs in (adapter findOne + session create) and persists a session', async () => {
    const res = await auth.api.signInEmail({ body: { email: EMAIL, password: PASSWORD } })
    expect(res.token).toBeTruthy()

    const sessions = await db.select().from(schema.session)
    expect(sessions.length).toBeGreaterThan(0)
    expect(sessions[0]!.userId).toBeTruthy()
  })

  it('rejects a wrong password (findOne resolves, credential check fails)', async () => {
    await expect(
      auth.api.signInEmail({ body: { email: EMAIL, password: 'wrong-password' } }),
    ).rejects.toThrow()
  })
})
