#!/bin/bash
#
# Delete the files and results of GWAS uploads that failed a while ago (the gwas_upload row is kept, marked deleted).
# Uploads that are in the dead letter queue, the queue, or in progress are skipped.
# Runs monthly from scripts/gpmap.cron; run with --dry-run first to see what would be deleted.
#
# Usage:
#   ./cleanup_failed_gwas_uploads.sh [--dry-run] [--older-than-days N]
#
# Options:
#   --dry-run              Only list what would be deleted
#   --older-than-days N    Only clean up uploads that failed more than N days ago (default: 30)
#   --api-url URL          API base URL (default: http://127.0.0.1:8000 or GPMAP_API_URL)
#
set -euo pipefail

API_URL="${GPMAP_API_URL:-http://127.0.0.1:8000}"
OLDER_THAN_DAYS=30
DRY_RUN=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true; shift ;;
        --older-than-days) OLDER_THAN_DAYS="${2:?Error: number of days required}"; shift 2 ;;
        --api-url) API_URL="${2:?Error: URL required}"; shift 2 ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "Error: unknown option '$1'" >&2; exit 1 ;;
    esac
done

API_URL="${API_URL%/}"
echo "$(date -u +%FT%TZ) Cleaning up GWAS uploads that failed more than ${OLDER_THAN_DAYS} days ago (dry run: ${DRY_RUN})"
curl -sS --fail-with-body -X POST \
    "${API_URL}/v1/internal/gwas/cleanup-failed?older_than_days=${OLDER_THAN_DAYS}&dry_run=${DRY_RUN}"
echo
