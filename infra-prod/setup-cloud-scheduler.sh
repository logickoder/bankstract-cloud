#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike
#
# Creates or updates the two daily Cloud Scheduler jobs for the Cloud Run worker
# (replaces in-process asyncio loops when IN_PROCESS_SCHEDULERS=false).
# Free tier: 3 jobs/month per billing account (this uses 2).
#
# Usage:
#   WORKER_URL="https://bankstract-worker-xxxx.a.run.app" \
#   ADMIN_API_TOKEN="..." \
#   ./infra-prod/setup-cloud-scheduler.sh
set -euo pipefail

PROJECT="${GCP_PROJECT:-bankstract-cloud}"
REGION="${GCP_REGION:-europe-west1}"
WORKER_URL="${WORKER_URL:?set WORKER_URL (Cloud Run service URL, no trailing slash)}"
ADMIN_API_TOKEN="${ADMIN_API_TOKEN:?set ADMIN_API_TOKEN}"
WORKER_URL="${WORKER_URL%/}"

gcloud services enable cloudscheduler.googleapis.com --project "${PROJECT}"

upsert_job() {
  local name="$1"
  local schedule="$2"
  local path="$3"
  local uri="${WORKER_URL}${path}"

  if gcloud scheduler jobs describe "${name}" --project "${PROJECT}" --location "${REGION}" >/dev/null 2>&1; then
    gcloud scheduler jobs update http "${name}" \
      --project "${PROJECT}" \
      --location "${REGION}" \
      --schedule "${schedule}" \
      --time-zone "UTC" \
      --uri "${uri}" \
      --http-method POST \
      --update-headers "Authorization=Bearer ${ADMIN_API_TOKEN}"
  else
    gcloud scheduler jobs create http "${name}" \
      --project "${PROJECT}" \
      --location "${REGION}" \
      --schedule "${schedule}" \
      --time-zone "UTC" \
      --uri "${uri}" \
      --http-method POST \
      --headers "Authorization=Bearer ${ADMIN_API_TOKEN}"
  fi
}

upsert_job "bankstract-overage-billing" "0 2 * * *" "/v1/admin/cron/overage-billing"
upsert_job "bankstract-audit-retention" "0 3 * * *" "/v1/admin/cron/audit-retention"

echo "Cloud Scheduler jobs configured in ${PROJECT}/${REGION}."
