#!/usr/bin/env bash
# Runs a specific GP map version on your own machine: the API, the website and Redis, against that map
# version's databases, downloaded from the public gp_map_public bucket.
#
# Needs Docker (with the compose plugin) and curl.
#
# Notes:
#   * The databases are several GB, and each database connection can use up to 4GB of memory.
#   * GWAS uploads don't work in a local copy: they need the upload worker and its data.
#   * Images are tagged with the API version only from the builds after version tags were added. For older
#     API versions use --api-version latest, or the git SHA of the build.
#   * The images are built for linux/amd64, so on Apple Silicon they run under emulation, which is slower.
#   * The website and its trait/variant images still load the SVGs from gpmap.opengwas.io.

set -euo pipefail

BUCKET_URL="https://objectstorage.uk-london-1.oraclecloud.com/n/ieup4/b/gp_map_public/o"
DB_FILES=(studies.db coloc_pairs.db associations.db associations_full.db ld.db)

usage() {
  cat <<'USAGE'
Usage:
  bash gpmap_local.sh --list
  bash gpmap_local.sh --map-version <version> [options]
  bash gpmap_local.sh --map-version <version> --down

Options:
  --map-version V   The GP map version to run (see --list)
  --api-version T   The API and website image tag to run (default: latest). Use the API version
                    reported with your results (/v1/info/version, gpmapr::gpmap_version())
  --dir D           Working directory (default: ./gpmap_local)
  --data-dir P      Use database files already on disk (studies.db, coloc_pairs.db, associations.db,
                    associations_full.db, ld.db) instead of downloading them
  --api-port N      Port for the API (default: 8000)
  --web-port N      Port for the website (default: 8080)
  --no-frontend     Only run the API and Redis
  --list            List the map versions available to download
  --down            Stop and remove the containers of a map version
  -h, --help        Show this help
USAGE
}

error() {
  echo "ERROR: $*" >&2
  exit 1
}

map_version=""
api_version="latest"
work_dir="./gpmap_local"
data_dir=""
api_port=8000
web_port=8080
frontend=true
action="up"

while [ $# -gt 0 ]; do
  case "$1" in
    --map-version) map_version="${2:-}"; shift 2 ;;
    --api-version) api_version="${2:-}"; shift 2 ;;
    --dir) work_dir="${2:-}"; shift 2 ;;
    --data-dir) data_dir="${2:-}"; shift 2 ;;
    --api-port) api_port="${2:-}"; shift 2 ;;
    --web-port) web_port="${2:-}"; shift 2 ;;
    --no-frontend) frontend=false; shift ;;
    --list) action="list"; shift ;;
    --down) action="down"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; error "Unknown option: $1" ;;
  esac
done

command -v curl > /dev/null 2>&1 || error "curl is required"

if [ "$action" = "list" ]; then
  versions=$(curl -fsS "${BUCKET_URL}?prefix=db/&delimiter=/" | grep -o '"db/[^"/]*/"' | sed -E 's#"db/([^/]*)/"#\1#' || true)
  if [ -z "$versions" ]; then
    echo "No map versions found in the gp_map_public bucket"
  else
    echo "$versions"
  fi
  exit 0
fi

[ -n "$map_version" ] || { usage; error "--map-version is required"; }
command -v docker > /dev/null 2>&1 || error "docker is required"
docker compose version > /dev/null 2>&1 || error "the docker compose plugin is required"

version_dir="${work_dir}/${map_version}"
compose_file="${version_dir}/docker-compose.yml"
project="gpmap_$(echo "$map_version" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '_')"

if [ "$action" = "down" ]; then
  [ -f "$compose_file" ] || error "No local copy of map version ${map_version} in ${version_dir}"
  docker compose -p "$project" -f "$compose_file" down
  exit 0
fi

mkdir -p "${version_dir}/local/logs" "${version_dir}/local/gwas"
version_dir="$(cd "$version_dir" && pwd)"

if [ -z "$data_dir" ]; then
  db_dir="${version_dir}/db"
  mkdir -p "$db_dir"
  for db_file in "${DB_FILES[@]}"; do
    if [ -f "${db_dir}/${db_file}" ]; then
      echo "Already downloaded: ${db_file}"
      continue
    fi
    echo "Downloading ${db_file} for map version ${map_version}"
    # Downloads to a .part file first, so an interrupted download resumes and is never mistaken for a whole one
    curl -fL --retry 3 -C - -o "${db_dir}/${db_file}.part" "${BUCKET_URL}/db/${map_version}/${db_file}" \
      || error "Could not download ${db_file} for map version ${map_version} (see --list for the available versions)"
    mv "${db_dir}/${db_file}.part" "${db_dir}/${db_file}"
  done
else
  [ -d "$data_dir" ] || error "--data-dir ${data_dir} is not a directory"
  db_dir="$(cd "$data_dir" && pwd)"
  for db_file in "${DB_FILES[@]}"; do
    [ -f "${db_dir}/${db_file}" ] || error "${db_file} is missing from ${db_dir}"
  done
fi

cat > "${version_dir}/.env" <<ENV
STUDIES_DB_PATH=/db/studies.db
ASSOCIATIONS_DB_PATH=/db/associations.db
ASSOCIATIONS_FULL_DB_PATH=/db/associations_full.db
COLOC_PAIRS_DB_PATH=/db/coloc_pairs.db
LD_DB_PATH=/db/ld.db
GWAS_UPLOAD_DB_PATH=/local/gwas_upload.db
LOGS_DIR=/local/logs
GWAS_DIR=/local/gwas
REDIS_HOST=redis
REDIS_PORT=6379
DEBUG=true
SENTRY_DSN=
EMAIL_USERNAME=local
EMAIL_PASSWORD=local
GA4_MEASUREMENT_ID=
GA4_API_SECRET=
ENV

cat > "${version_dir}/nginx.conf" <<'NGINX'
server {
    listen 80;
    server_name localhost;
    root /usr/share/nginx/html;
    index index.html;

    client_max_body_size 1536M;
    proxy_read_timeout 3000;

    location /api/v1/internal/ {
        return 404;
    }

    location /api/ {
        proxy_pass http://api:8000/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }

    location / {
        try_files $uri $uri/ =404;
    }
}
NGINX

frontend_service=""
if [ "$frontend" = true ]; then
  frontend_service="
  frontend:
    image: mrcieu/genotype-phenotype-frontend:${api_version}
    platform: linux/amd64
    volumes:
      - ./nginx.conf:/etc/nginx/conf.d/default.conf:ro
    ports:
      - \"${web_port}:80\"
    depends_on:
      - api
    restart: unless-stopped"
fi

cat > "$compose_file" <<COMPOSE
# Written by gpmap_local.sh for map version ${map_version}
services:
  redis:
    image: redis:7-alpine
    restart: unless-stopped

  api:
    image: mrcieu/genotype-phenotype-api:${api_version}
    platform: linux/amd64
    user: "$(id -u):$(id -g)"
    working_dir: /workspace
    command: uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
    env_file:
      - .env
    environment:
      - PYTHONPATH=/workspace
    volumes:
      - ${db_dir}:/db
      - ./local:/local
    ports:
      - "${api_port}:8000"
    depends_on:
      - redis
    restart: unless-stopped
${frontend_service}
COMPOSE

echo "Starting map version ${map_version} with API version ${api_version}"
docker compose -p "$project" -f "$compose_file" up -d

echo "Waiting for the API to start"
for attempt in $(seq 1 60); do
  if curl -fsS "http://localhost:${api_port}/health" > /dev/null 2>&1; then
    break
  fi
  if [ "$attempt" -eq 60 ]; then
    error "The API did not start, see: docker compose -p ${project} -f ${compose_file} logs api"
  fi
  sleep 3
done

echo
echo "GP map version ${map_version} is running:"
curl -fsS "http://localhost:${api_port}/v1/info/version" && echo
if [ "$frontend" = true ]; then
  echo "  Website:  http://localhost:${web_port}"
fi
echo "  API docs: http://localhost:${api_port}/docs"
echo "  gpmapr:   options(gpmap_url = \"http://localhost:${api_port}\")"
echo "  gpmappy:  GpmapClient(GpmapConfig(base_url=\"http://localhost:${api_port}\"))"
echo "  Stop it:  bash $0 --map-version ${map_version} --dir ${work_dir} --down"
