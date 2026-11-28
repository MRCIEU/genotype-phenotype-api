#!/bin/bash
set -euo pipefail

# Installs the cron jobs in gpmap.cron (copied here by CI along with the other scripts) to /etc/cron.d/gpmap.
# Safe to run on every deploy: it replaces the file with the current version.
# The file name must not contain a dot, or cron ignores it.

CRON_FILE="/home/opc/genotype-phenotype-api/gpmap.cron"

if [[ ! -f "${CRON_FILE}" ]]; then
  echo "${CRON_FILE} not found; not installing cron jobs." >&2
  exit 0
fi

sudo install -m 644 -o root -g root "${CRON_FILE}" /etc/cron.d/gpmap
echo "Installed cron jobs to /etc/cron.d/gpmap"
