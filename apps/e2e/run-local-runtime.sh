#!/usr/bin/env bash
set -euo pipefail

image_ref=${1:?Usage: bash run-local-runtime.sh LOCAL_LEARNHOUSE_IMAGE}
shift
cd "$(dirname "$0")"

run=$(openssl rand -hex 16)
network="lh-local-runtime-$run"
grading="$network-grading"
proxy="$network-tcp"
runtime=
live=${E2E_CODE_BLANKS_LIVE:-0}
if [[ -n ${E2E_CODE_BLANKS_JUDGE0_URL:-} || -n ${E2E_CODE_BLANKS_JUDGE0_NETWORK:-} ||
      -n ${E2E_CODE_BLANKS_LANGUAGE_ID:-} ]]; then
  echo 'The shared Judge0 target is no longer supported for grading. Use the isolated mTLS runtime.' >&2
  exit 1
fi
if [[ $live != 0 && $live != 1 ]] || [[ $live != 1 && ( ${1:-} == --load || -n ${E2E_CODE_BLANKS_BUNDLE:-} || -n ${E2E_CODE_BLANKS_TUNNEL_PORT:-} ) ]]; then
  echo 'Dedicated grading tests require E2E_CODE_BLANKS_LIVE=1' >&2
  exit 1
fi
app="$network-app"
db="$network-db"
redis="$network-redis"
port=${E2E_PORT:-18043}
[[ $port =~ ^[1-9][0-9]{3,4}$ && $port -ge 1024 && $port -le 65535 ]] || exit 1
origin="http://localhost:$port"
db_password=$(openssl rand -hex 24)
export E2E_BASE_URL="$origin"
export E2E_API_URL="$origin/api/v1"
export E2E_ADMIN_EMAIL=admin@school.dev
E2E_ADMIN_PASSWORD=$(openssl rand -hex 24)
export E2E_ADMIN_PASSWORD
if [[ ${GITHUB_ACTIONS:-} == true ]]; then
  echo "::add-mask::$E2E_ADMIN_PASSWORD"
fi

cleanup() {
  if [[ -n $runtime ]]; then
    local timeouts
    timeouts=$(docker exec "$proxy" cat /tmp/connect-timeouts 2>/dev/null || true)
    if [[ $timeouts =~ ^[0-9]+$ ]]; then
      echo "TCP setup timeouts before TLS: $timeouts" >&2
    fi
  fi
  docker rm -fv "$app" "$db" "$redis" "$proxy" >/dev/null 2>&1 || true
  if [[ -n $runtime ]]; then
    docker network rm "$grading" >/dev/null 2>&1 || true
    rm -rf -- "$runtime"
  fi
  docker network rm "$network" >/dev/null 2>&1 || true
}
options=(--label "imagepit.blanks.run=$run")
if [[ $live == 1 ]]; then
  [[ -z ${DOCKER_HOST:-} && $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix:///* ]] || exit 1
  bundle=${E2E_CODE_BLANKS_BUNDLE:?Missing test bundle}
  tunnel=${E2E_CODE_BLANKS_TUNNEL_PORT:?Missing local test tunnel}
  [[ $tunnel =~ ^[1-9][0-9]{3,4}$ && $tunnel -ge 1024 && $tunnel -le 65535 ]] || exit 1
  for file in ca.crt client.crt client.key server.sha256; do
    [[ -s "$bundle/$file" && -f "$bundle/$file" && ! -L "$bundle/$file" ]] || exit 1
  done
fi
trap cleanup EXIT

if [[ $live == 1 ]]; then
  runtime=$(mktemp -d)
  mkdir -m 700 "$runtime/secret" "$runtime/secret/test"
  ln -s test "$runtime/secret/..data"
  install -m 600 "$bundle/server.sha256" "$runtime/server.sha256"
  for file in ca.crt client.crt client.key; do
    install -m 600 "$bundle/$file" "$runtime/secret/test/$file"
  done
  export E2E_CODE_BLANKS_RUNTIME="$runtime/identity.json"
  options+=(-e LEARNHOUSE_MEASURE_DB_ACQUIRE=1
    --mount "type=bind,src=$runtime/secret,dst=/run/secrets/learnhouse-code-blanks,readonly")

  # Only the proxy joins both networks. Its DNS alias exists exclusively on
  # the grading network. TLS, including the client certificate, stays end to end.
  docker network create --internal "$grading" >/dev/null
  docker run -d --name "$proxy" --network bridge --entrypoint python3 \
    --log-driver none --add-host host.docker.internal:host-gateway "$image_ref" -IB -c '
import asyncio, pathlib, sys
counter = pathlib.Path("/tmp/connections")
counter.write_text("0")
timeouts = pathlib.Path("/tmp/connect-timeouts")
timeouts.write_text("0")
async def connect():
    # Docker Desktop may stall while connecting to the loopback tunnel.
    # Only retry TCP setup before forwarding any TLS bytes. Keep the total
    # setup budget at three seconds and never reopen an established stream.
    async with asyncio.timeout(3):
        while True:
            try:
                return await asyncio.wait_for(
                    asyncio.open_connection("host.docker.internal", int(sys.argv[1])), 0.75)
            except TimeoutError:
                timeouts.write_text(str(int(timeouts.read_text()) + 1))
async def pipe(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.close()
async def forward(reader, writer):
    counter.write_text(str(int(counter.read_text()) + 1))
    try:
        remote, upstream = await connect()
        try:
            await asyncio.gather(pipe(reader, upstream), pipe(remote, writer))
        finally:
            upstream.close()
    finally:
        writer.close()
async def serve():
    server = await asyncio.start_server(forward, "0.0.0.0", 9444)
    await server.serve_forever()
asyncio.run(serve())' "$tunnel" >/dev/null
  docker network connect --alias judge0-e2e.invalid "$grading" "$proxy"
fi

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

id=$(docker run -d --name "$app" --network "$network" -p "127.0.0.1:$port:80" \
  "${options[@]}" \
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
  -e "LEARNHOUSE_INITIAL_ADMIN_EMAIL=$E2E_ADMIN_EMAIL" \
  -e "LEARNHOUSE_INITIAL_ADMIN_PASSWORD=$E2E_ADMIN_PASSWORD" "$image_ref")

if [[ $live == 1 ]]; then
  docker network connect "$grading" "$id"
  (umask 077; printf '{"id":"%s","run":"%s","port":%s}\n' "$id" "$run" "$port" >"$E2E_CODE_BLANKS_RUNTIME")
  bun -e "import { allowCourses } from './features/assignments/code-blanks-runtime'; allowCourses([])"
  curl --retry 65 --retry-delay 2 --retry-all-errors --max-time 3 -fs -o /dev/null "$origin/api/v1/health"
  if [[ ${1:-} == --load ]]; then
    shift
    bun features/assignments/load/code-blanks-load.ts "$@"
    exit
  fi
  umask 077
  bun run test --config features/assignments/code-blanks.config.ts "$@"
  exit
fi

if (( $# == 0 )); then
  set -- local-runtime.spec.ts
fi
bun run test "$@"
