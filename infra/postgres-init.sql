-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Jeffery Orazulike
--
-- Runs once, on the first boot of an empty volume. The worker uses the default `bankstract`
-- DB. Local dev adds three more: the web app's Better Auth tables live apart so drizzle-kit
-- push never sees (or offers to drop) worker tables. The worker suite and the web e2e run each
-- wipe their own throwaway DB.
CREATE DATABASE bankstract_auth;
CREATE DATABASE bankstract_test;
CREATE DATABASE bankstract_e2e;
