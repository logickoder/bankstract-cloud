// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Jeffery Orazulike

import { drizzleAdapter } from 'better-auth/adapters/drizzle'
import { eq } from 'drizzle-orm'
import { drizzle } from 'drizzle-orm/node-postgres'
import { Pool } from 'pg'

import * as schema from './schema'

// Auth records (users + sessions) live in their own Postgres DB, apart from the worker's.
// `next build` imports this module to collect page data with no DB configured. The pool only
// connects on first query, so the build passes and a missing URL fails at runtime instead.
const url = process.env.AUTH_DATABASE_URL
if (!url && process.env.NEXT_PHASE !== 'phase-production-build') {
  throw new Error(
    'AUTH_DATABASE_URL is not set. Better Auth stores users and sessions in Postgres. ' +
      'Set it in .env (local: pnpm dev:all starts the db service).',
  )
}

const db = drizzle(new Pool({ connectionString: url }), { schema })

export const authDatabase = drizzleAdapter(db, { provider: 'pg', schema })

// Atomic erasure of all Better Auth rows for a user (NDPR /api/account DELETE).
export async function deleteAuthAccount(userId: string, email: string): Promise<void> {
  await db.transaction(async (tx) => {
    await tx.delete(schema.session).where(eq(schema.session.userId, userId))
    await tx.delete(schema.account).where(eq(schema.account.userId, userId))
    await tx.delete(schema.verification).where(eq(schema.verification.identifier, email))
    await tx.delete(schema.user).where(eq(schema.user.id, userId))
  })
}
