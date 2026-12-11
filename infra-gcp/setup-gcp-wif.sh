#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Jeffery Orazulike
#
# One-shot least-privilege setup for Google Cloud Run deploys from GitHub Actions (keyless WIF).
# Run in Google Cloud Shell (https://shell.cloud.google.com/?project=bankstract-cloud)
# or locally with an authenticated gcloud CLI.
set -euo pipefail

PROJECT="${GCP_PROJECT:-bankstract-cloud}"
REGION="${GCP_REGION:-europe-west1}"
AR_REPO="${AR_REPO:-bankstract}"
SERVICE_NAME="${SERVICE_NAME:-bankstract-worker}"
DEPLOY_SA_NAME="${DEPLOY_SA_NAME:-github-deploy}"
RUNTIME_SA_NAME="${RUNTIME_SA_NAME:-bankstract-worker}"
POOL_NAME="${POOL_NAME:-github}"
PROVIDER_NAME="${PROVIDER_NAME:-github-actions}"
GITHUB_REPO="${GITHUB_REPO:-logickoder/bankstract-cloud}"
DEPLOY_REF="${DEPLOY_REF:-refs/heads/main}"

DEPLOY_SA_EMAIL="${DEPLOY_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
RUNTIME_SA_EMAIL="${RUNTIME_SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT}" --format='value(projectNumber)')"

echo "1/5 Enabling IAM Credentials API..."
gcloud services enable iamcredentials.googleapis.com --project "${PROJECT}"

echo "2/5 Creating Artifact Registry repo (${AR_REPO} in ${REGION})..."
if ! gcloud artifacts repositories describe "${AR_REPO}" --project "${PROJECT}" --location "${REGION}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --project "${PROJECT}" \
    --location "${REGION}" \
    --repository-format docker \
    --description "bankstract-cloud worker images"
fi

echo "3/5 Creating dedicated runtime SA (${RUNTIME_SA_EMAIL}) and deploy SA (${DEPLOY_SA_EMAIL})..."
if ! gcloud iam service-accounts describe "${RUNTIME_SA_EMAIL}" --project "${PROJECT}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${RUNTIME_SA_NAME}" \
    --project "${PROJECT}" \
    --display-name "bankstract-cloud worker runtime"
fi

if ! gcloud iam service-accounts describe "${DEPLOY_SA_EMAIL}" --project "${PROJECT}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${DEPLOY_SA_NAME}" \
    --project "${PROJECT}" \
    --display-name "GitHub Actions Cloud Run deploy"
fi

echo "4/5 Granting least-privilege IAM roles..."
# Artifact Registry writer scoped to the single repo only.
gcloud artifacts repositories add-iam-policy-binding "${AR_REPO}" \
  --project "${PROJECT}" \
  --location "${REGION}" \
  --member "serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role "roles/artifactregistry.writer" >/dev/null

# ServiceAccountUser scoped ONLY to the dedicated worker runtime SA (never project-wide).
gcloud iam service-accounts add-iam-policy-binding "${RUNTIME_SA_EMAIL}" \
  --project "${PROJECT}" \
  --member "serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role "roles/iam.serviceAccountUser" >/dev/null

# Cloud Run developer (not run.admin); scoped to the service if it exists (and removes any
# earlier project-wide binding from the first-deploy bootstrap), else project-level for first deploy.
if gcloud run services describe "${SERVICE_NAME}" --project "${PROJECT}" --region "${REGION}" >/dev/null 2>&1; then
  gcloud run services add-iam-policy-binding "${SERVICE_NAME}" \
    --project "${PROJECT}" \
    --region "${REGION}" \
    --member "serviceAccount:${DEPLOY_SA_EMAIL}" \
    --role "roles/run.developer" >/dev/null
  gcloud projects remove-iam-policy-binding "${PROJECT}" \
    --member "serviceAccount:${DEPLOY_SA_EMAIL}" \
    --role "roles/run.developer" >/dev/null 2>&1 || true
else
  gcloud projects add-iam-policy-binding "${PROJECT}" \
    --member "serviceAccount:${DEPLOY_SA_EMAIL}" \
    --role "roles/run.developer" \
    --condition=None >/dev/null
fi

echo "5/5 Configuring Workload Identity Federation locked to ${GITHUB_REPO} (${DEPLOY_REF})..."
if ! gcloud iam workload-identity-pools describe "${POOL_NAME}" --project "${PROJECT}" --location global >/dev/null 2>&1; then
  gcloud iam workload-identity-pools create "${POOL_NAME}" \
    --project "${PROJECT}" \
    --location global \
    --display-name "GitHub Actions"
fi

if ! gcloud iam workload-identity-pools providers describe "${PROVIDER_NAME}" \
  --project "${PROJECT}" --location global --workload-identity-pool "${POOL_NAME}" >/dev/null 2>&1; then
  gcloud iam workload-identity-pools providers create-oidc "${PROVIDER_NAME}" \
    --project "${PROJECT}" \
    --location global \
    --workload-identity-pool "${POOL_NAME}" \
    --display-name "GitHub Actions OIDC" \
    --issuer-uri "https://token.actions.githubusercontent.com" \
    --attribute-mapping "google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition "assertion.repository == '${GITHUB_REPO}' && assertion.ref == '${DEPLOY_REF}'"
else
  gcloud iam workload-identity-pools providers update-oidc "${PROVIDER_NAME}" \
    --project "${PROJECT}" \
    --location global \
    --workload-identity-pool "${POOL_NAME}" \
    --attribute-mapping "google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
    --attribute-condition "assertion.repository == '${GITHUB_REPO}' && assertion.ref == '${DEPLOY_REF}'"
fi

gcloud iam service-accounts add-iam-policy-binding "${DEPLOY_SA_EMAIL}" \
  --project "${PROJECT}" \
  --role "roles/iam.workloadIdentityUser" \
  --member "principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_NAME}/attribute.repository/${GITHUB_REPO}" \
  >/dev/null

WIF_PROVIDER="projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_NAME}/providers/${PROVIDER_NAME}"

echo ""
echo "Done. Add these two values to GitHub repo Settings -> Secrets and variables -> Actions:"
echo "  GCP_WORKLOAD_IDENTITY_PROVIDER = ${WIF_PROVIDER}"
echo "  GCP_SERVICE_ACCOUNT            = ${DEPLOY_SA_EMAIL}"
