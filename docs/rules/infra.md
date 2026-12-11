# Infra

## Prod (managed services)

- Web: Vercel (`apps/web`, the single Next runtime). Its rewrites in `next.config.ts` route `/v1/*`, `/healthz`, `/readyz` → the worker (`WORKER_URL`) and `/docs/*` → the Cloudflare Pages project (`DOCS_UPSTREAM`).
- Worker: Google Cloud Run, project `bankstract-cloud`, `europe-west1`. One instance max (the job store is in memory), `IN_PROCESS_SCHEDULERS=false`; Cloud Scheduler calls the admin cron routes. Setup scripts in `infra-gcp/`.
- Postgres, one database per app: the worker's (`DATABASE_URL`) and web's Better Auth (`AUTH_DATABASE_URL`). Neon in prod. No SQLite anywhere. Backups are Neon point-in-time restore.
- Docs: Cloudflare Pages.
- Domain: `bankstract.logickoder.dev` (CNAME to Vercel, Cloudflare DNS, not proxied).
- Fixed cost stays indie-cheap. Don't add a paid service without the owner.

## Deploy

- `.github/workflows/cloud-run-deploy.yml`: on push to `main` touching `apps/worker`, builds the worker image and deploys it to Cloud Run (keyless WIF). Vercel deploys `apps/web` from its own Git integration.
- `.github/workflows/docs-deploy.yml`: on push to `main`, builds `apps/docs` and deploys to Cloudflare Pages.
- Worker and web deploy together. A wire change that one side reads needs both in the same deploy.

## Self-host (`infra/`)

The public bundle (worker + thin demo) that backs the AGPL claim. See [license](license.md).
