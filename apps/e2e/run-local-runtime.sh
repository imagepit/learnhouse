#!/usr/bin/env bash
set -euo pipefail

image_ref=${1:?Usage: bash run-local-runtime.sh LOCAL_LEARNHOUSE_IMAGE}
shift
cd "$(dirname "$0")"

network="lh-local-runtime-$(openssl rand -hex 6)"
app="$network-app"
db="$network-db"
redis="$network-redis"
port=${E2E_PORT:-18043}
origin="http://localhost:$port"
db_password=$(openssl rand -hex 24)
export E2E_BASE_URL="$origin"
export E2E_ADMIN_EMAIL=admin@school.dev
E2E_ADMIN_PASSWORD=$(openssl rand -hex 24)
export E2E_ADMIN_PASSWORD
if [[ ${GITHUB_ACTIONS:-} == true ]]; then
  echo "::add-mask::$E2E_ADMIN_PASSWORD"
fi

cleanup() {
  docker rm -fv "$app" "$db" "$redis" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$network" >/dev/null
docker run -d --name "$db" --network "$network" --network-alias db \
  -e POSTGRES_USER=learnhouse -e POSTGRES_DB=learnhouse -e "POSTGRES_PASSWORD=$db_password" \
  pgvector/pgvector:pg16 >/dev/null
docker run -d --name "$redis" --network "$network" --network-alias redis redis:7-alpine >/dev/null

for _ in {1..30}; do
  if docker exec "$db" pg_isready -h 127.0.0.1 -U learnhouse -d learnhouse >/dev/null; then
    break
  fi
  sleep 1
done
docker exec "$db" pg_isready -h 127.0.0.1 -U learnhouse -d learnhouse >/dev/null

docker run -d --name "$app" --network "$network" -p "127.0.0.1:$port:80" \
  -e "LEARNHOUSE_SQL_CONNECTION_STRING=postgresql://learnhouse:$db_password@db:5432/learnhouse" \
  -e LEARNHOUSE_REDIS_CONNECTION_STRING=redis://redis:6379/0 -e LEARNHOUSE_REDIS_URL=redis://redis:6379/0 \
  -e "LEARNHOUSE_DOMAIN=localhost:$port" -e LEARNHOUSE_COOKIE_DOMAIN=localhost \
  -e LEARNHOUSE_API_URL=http://127.0.0.1:9000 -e LEARNHOUSE_INTERNAL_API_URL=http://127.0.0.1:9000 \
  -e "NEXT_PUBLIC_COLLAB_URL=ws://localhost:$port/collab" \
  -e "NEXT_PUBLIC_LEARNHOUSE_API_URL=$origin/api/v1/" -e "NEXT_PUBLIC_LEARNHOUSE_BACKEND_URL=$origin/" \
  -e "NEXT_PUBLIC_LEARNHOUSE_DOMAIN=localhost:$port" -e NEXT_PUBLIC_LEARNHOUSE_TOP_DOMAIN=localhost \
  -e NEXT_PUBLIC_LEARNHOUSE_MULTI_ORG=False -e NEXT_PUBLIC_LEARNHOUSE_HTTPS=False \
  -e NEXT_PUBLIC_LEARNHOUSE_DEFAULT_ORG=default -e LEARNHOUSE_INITIAL_ORG_SLUG=default \
  -e "NEXTAUTH_URL=$origin" -e "NEXTAUTH_SECRET=$(openssl rand -hex 32)" \
  -e "LEARNHOUSE_AUTH_JWT_SECRET_KEY=$(openssl rand -hex 32)" -e "COLLAB_INTERNAL_KEY=$(openssl rand -hex 32)" \
  -e "LEARNHOUSE_JUDGE0_API_URL=${E2E_CODE_BLANKS_JUDGE0_URL:-}" \
  -e "LEARNHOUSE_INITIAL_ADMIN_EMAIL=$E2E_ADMIN_EMAIL" \
  -e "LEARNHOUSE_INITIAL_ADMIN_PASSWORD=$E2E_ADMIN_PASSWORD" "$image_ref" >/dev/null

if [[ -n ${E2E_CODE_BLANKS_JUDGE0_NETWORK:-} ]]; then
  docker network connect "$E2E_CODE_BLANKS_JUDGE0_NETWORK" "$app"
fi

if (( $# == 0 )); then
  set -- local-runtime.spec.ts
fi
bun run test "$@"
