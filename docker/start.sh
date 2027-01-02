#!/bin/sh

# IMAGEPIT: 転送先の名前は起動時に解決しない。未設定なら通常の画面に戻す。
configure_learning_ops() {
    conf=/etc/nginx/learning-ops.conf
    : > "$conf" || return 1
    upstream=$LEARNHOUSE_LEARNING_OPS_UPSTREAM
    unset NEXT_PUBLIC_LEARNING_OPS_ENABLED
    [ -n "$upstream" ] || return 0
    case "$upstream" in
        *[!a-zA-Z0-9.:-]*) return 1 ;;
    esac
    printf '%s\n' "$upstream" | grep -Eq '^[a-zA-Z0-9][a-zA-Z0-9.-]*:[1-9][0-9]{0,4}$' || return 1
    [ "${upstream##*:}" -le 65535 ] || return 1
    export NEXT_PUBLIC_LEARNING_OPS_ENABLED=true
    resolver=$(awk '$1 == "nameserver" && $2 ~ /^[0-9.]+$/ {print $2; exit}
                    $1 == "nameserver" && $2 ~ /^[a-fA-F0-9:]+$/ {print "[" $2 "]"; exit}' /etc/resolv.conf)
    cat > "$conf" <<EOF
location = /learning-ops {
    absolute_redirect off;
    return 308 /learning-ops/\$is_args\$args;
}
location ^~ /learning-ops/ {
    resolver ${resolver:-127.0.0.1} valid=10s;
    resolver_timeout 2s;
    set \$learning_ops $upstream;
    proxy_pass http://\$learning_ops;
    proxy_set_header Host \$http_host;
    proxy_set_header X-Forwarded-Host \$lh_forwarded_host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$lh_forwarded_proto;
    proxy_set_header X-Learning-Ops-Key "";
    client_max_body_size 1m;
    proxy_read_timeout 60s;
}
EOF
}

configure_learning_ops || { echo "Invalid learning-ops configuration" >&2; exit 1; }
[ "$1" != "--configure-nginx" ] || exit 0

# Set environment variables for proper Python logging
export PYTHONUNBUFFERED=1
export PYTHONIOENCODING=utf-8

# Wait for database and redis if connection strings point to external services
# (In docker-compose, depends_on handles this, but useful for standalone)
if [ -n "$LEARNHOUSE_SQL_CONNECTION_STRING" ]; then
    DB_HOST=$(echo "$LEARNHOUSE_SQL_CONNECTION_STRING" | sed -n 's/.*@\([^:/]*\).*/\1/p')
    DB_PORT=$(echo "$LEARNHOUSE_SQL_CONNECTION_STRING" | sed -n 's/.*@[^:/]*:\([0-9]*\).*/\1/p')
    DB_PORT=${DB_PORT:-5432}
    if [ -n "$DB_HOST" ] && [ "$DB_HOST" != "localhost" ] && [ "$DB_HOST" != "127.0.0.1" ] && [ "$DB_HOST" != "db" ]; then
        echo "Waiting for external database at $DB_HOST:$DB_PORT..."
        timeout 30 sh -c 'until nc -z '"$DB_HOST"' '"$DB_PORT"'; do sleep 1; done' || true
    fi
fi

# Start the services
# Use server-wrapper.js for runtime environment variable injection
pm2 start server-wrapper.js --cwd /app/web --name learnhouse-web > /dev/null 2>&1
pm2 start uv --cwd /app/api --name learnhouse-api -- run app.py
pm2 start node --cwd /app/collab --name learnhouse-collab -- dist/index.js

# Check if the services are running and log the status
pm2 status

# Start Nginx in the background
nginx -g 'daemon off;' &

# Tail PM2 logs with proper formatting
pm2 logs --raw
