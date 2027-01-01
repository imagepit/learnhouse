#!/usr/bin/env bash
set -euo pipefail

image_ref=${1:?Usage: bash run-local-runtime.sh LOCAL_LEARNHOUSE_IMAGE}
shift
cd "$(dirname "$0")"

run=$(openssl rand -hex 16)
network="lh-local-runtime-$run"
grading="$network-grading"
grader="$network-grader"
redis_host=redis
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
    timeouts=$(docker exec "$app" cat /tmp/connect-timeouts 2>/dev/null || true)
    if [[ $timeouts =~ ^[0-9]+$ ]]; then
      echo "TCP setup timeouts before TLS: $timeouts" >&2
    fi
  fi
  docker rm -fv "$app" "$db" "$redis" "$grader" >/dev/null 2>&1 || true
  if [[ -n $runtime ]]; then
    docker network rm "$grading" >/dev/null 2>&1 || true
    rm -rf -- "$runtime"
  fi
  docker network rm "$network" >/dev/null 2>&1 || true
}
options=(--label "imagepit.blanks.run=$run")
if [[ $live == 1 ]]; then
  [[ -z ${DOCKER_HOST:-} && $(docker context inspect --format '{{.Endpoints.docker.Host}}') == unix:///* ]] || exit 1
  grading_image=${E2E_EXERCISE_GRADING_IMAGE:?Missing local grading image}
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
  mkdir -m 700 "$runtime/client" "$runtime/secret" "$runtime/secret/test"
  (umask 077; openssl rand -hex 32 >"$runtime/client/api-keys")
  ln -s test "$runtime/secret/..data"
  install -m 600 "$bundle/server.sha256" "$runtime/server.sha256"
  for file in ca.crt client.crt client.key; do
    install -m 600 "$bundle/$file" "$runtime/secret/test/$file"
  done
  export E2E_CODE_BLANKS_RUNTIME="$runtime/identity.json"
  client_mount="type=bind,src=$runtime/client,dst=/run/secrets/exercise-grading-client,readonly"
  options+=(-e LEARNHOUSE_MEASURE_DB_ACQUIRE=1
    -e LEARNHOUSE_EXERCISE_GRADING_URL=http://exercise-grading:8080
    --mount "$client_mount" --add-host host.docker.internal:host-gateway)

  # 採点試験は3コンテナに収める。Redisは同じAlpineのアプリ内で起動する。
  docker create --name "$redis" redis:7-alpine >/dev/null
  docker cp "$redis:/usr/local/bin/redis-server" "$runtime/redis-server"
  docker rm -v "$redis" >/dev/null
  options+=(--mount "type=bind,src=$runtime/redis-server,dst=/usr/local/bin/redis-server,readonly")
  redis_host=127.0.0.1
  docker network create --internal "$grading" >/dev/null
fi

docker network create "$network" >/dev/null
docker run -d --name "$db" --network "$network" --network-alias db \
  -e POSTGRES_USER=learnhouse -e POSTGRES_DB=learnhouse -e "POSTGRES_PASSWORD=$db_password" \
  pgvector/pgvector:pg16 >/dev/null
if [[ $live == 1 ]]; then
  grader_id=$(docker run -d --pull=never --name "$grader" --network "$network" --network-alias exercise-grading \
    --label "imagepit.blanks.run=$run" --user "$(id -u):$(id -g)" --mount "$client_mount" \
    --mount "type=bind,src=$runtime/secret,dst=/run/secrets/judge0-relay,readonly" "$grading_image")
  docker network connect "$grading" "$grader_id"
else
  docker run -d --name "$redis" --network "$network" --network-alias redis redis:7-alpine >/dev/null
fi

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
  -e LEARNHOUSE_REDIS_CONNECTION_STRING=redis://$redis_host:6379/0 -e LEARNHOUSE_REDIS_URL=redis://$redis_host:6379/0 \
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
  docker exec "$id" redis-server --bind 127.0.0.1 --daemonize yes
  # 中継は採点用ネットワークだけで待ち受け、TLSは終端しない。
  docker network connect --alias judge0-e2e.invalid "$grading" "$id"
  docker exec -d "$id" python3 -IB -c '
import asyncio, pathlib, socket, sys
counter = pathlib.Path("/tmp/connections")
counter.write_text("0")
timeouts = pathlib.Path("/tmp/connect-timeouts")
timeouts.write_text("0")
async def connect():
    # TLSデータの転送前に限り、接続を合計3秒まで試す。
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
    server = await asyncio.start_server(forward, socket.gethostbyname("judge0-e2e.invalid"), 9444)
    await server.serve_forever()
asyncio.run(serve())' "$tunnel" >/dev/null
  (umask 077; printf '{"id":"%s","grader":"%s","run":"%s","port":%s}\n' "$id" "$grader_id" "$run" "$port" >"$E2E_CODE_BLANKS_RUNTIME")
  bun -e "import { allowCourses } from './features/assignments/code-blanks-runtime'; allowCourses([])"
  docker exec "$id" curl --retry 10 --retry-delay 1 --retry-all-errors -fs -o /dev/null http://exercise-grading:8080/readyz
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
