#!/usr/bin/env bash
# The real Docker stack, built and checked end to end (roadmap 0.2.9). CI's docker job runs it; it runs the same on a
# machine with Docker and bash (Git Bash on Windows): ./scripts/ci_docker.sh
# It builds the image, starts db -> migrate -> roles, redis -> api -> proxy as a throwaway compose project, checks
# them through the proxy over HTTPS, and removes the project with its volumes and images, also when a check fails.
# Every secret is made here for this run only (none is a repository secret); the TLS certificate is self-signed.
# Needs docker with compose, curl, openssl and base32. Ports: HTTPS_PORT (default 18443), HTTP_PORT (default 18080).
# Not while another stack from this compose file is up: the proxy's network has a fixed subnet.
set -euo pipefail
cd "$(dirname "$0")/.."
# Git Bash: arguments that name a path inside a container are passed with MSYS_NO_PATHCONV=1, unconverted.

hex() { openssl rand -hex "$1"; }
export COMPOSE_PROJECT_NAME="erp-ci-$(hex 3)"
export POSTGRES_PASSWORD="$(hex 16)" APP_DB_PASSWORD="$(hex 16)" SECRET_KEY="$(hex 32)" MFA_ENCRYPTION_KEY="$(hex 32)"
export REDIS_PASSWORD="$(hex 32)" EMAIL_BACKEND=disabled
export HTTPS_PORT="${HTTPS_PORT:-18443}" HTTP_PORT="${HTTP_PORT:-18080}"
SMOKE_TOTP_SECRET="$(openssl rand 20 | base32 | tr -d '=\n')"   # the smoke admin is created with it below
SMOKE_PASSWORD="$(hex 12)"
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  for v in POSTGRES_PASSWORD APP_DB_PASSWORD SECRET_KEY MFA_ENCRYPTION_KEY REDIS_PASSWORD SMOKE_TOTP_SECRET SMOKE_PASSWORD; do
    echo "::add-mask::${!v}"
  done
fi

work="$(mktemp -d)"
if command -v cygpath > /dev/null 2>&1; then work="$(cygpath -m "$work")"; fi     # C:/... for Windows programs
finish() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "--- the last log lines of every service ---"
    docker compose logs --no-color --tail 60 2>/dev/null | grep -vF "$REDIS_PASSWORD" || true
  fi
  docker compose down -v --remove-orphans --rmi local > /dev/null 2>&1 || true
  rm -rf "$work"
  [ "$status" -eq 0 ] && echo "All checks passed." || echo "FAILED (exit $status)"
}
trap finish EXIT
fail() { echo "FAILED: $*"; [ -f "$work/answer" ] && { echo "answer:"; head -c 600 "$work/answer"; echo; }; exit 1; }
ok() { echo "ok - $*"; }

# A throwaway certificate for localhost and, inside the stack, the proxy's own name.
MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,DNS:proxy,IP:127.0.0.1" \
  -keyout "$work/key.pem" -out "$work/cert.pem" 2> /dev/null
chmod 644 "$work/key.pem"                       # throwaway: the proxy's user (uid 101) reads it through the bind mount
export TLS_CERT_FILE="$work/cert.pem" TLS_KEY_FILE="$work/key.pem"

BASE="https://localhost:$HTTPS_PORT"
c() { curl -sS --max-time 60 --cacert "$work/cert.pem" "$@"; }   # a stalled request fails, never hangs the run (R26)
# The status code; the answer's body and headers are kept in $work/answer and $work/headers.
code() { c -o "$work/answer" -D "$work/headers" -w '%{http_code}' "$@"; }
header() { tr -d '\r' < "$work/headers" | grep -i "^$1:" | cut -d' ' -f2- ; }
# Is the pattern in a service's log? The log is saved to a file first: `grep -q` reading a pipe stops at the first
# match, and the writer's SIGPIPE (141) then fails the pipeline under pipefail, at random (R26). No pipe into
# grep -q, grep -m or head here (tests/db/test_deploy.py checks). Usage: in_log SERVICE [grep options] PATTERN
in_log() { docker compose logs --no-color "$1" > "$work/log" 2> /dev/null; shift; grep -q "$@" "$work/log"; }
wait_healthy() {
  for _ in $(seq 60); do c -fs -o /dev/null "$BASE/health" 2> /dev/null && return 0; sleep 3; done
  fail "no healthy API through the proxy at $BASE"
}
in_api() { docker compose exec -T "$@" | tr -d '\r'; }

echo "== build and start the stack ($COMPOSE_PROJECT_NAME)"
docker compose up -d --build --quiet-pull > "$work/up.log" 2>&1 || { tail -40 "$work/up.log"; fail "docker compose up"; }
wait_healthy
ok "the API answers through the proxy over HTTPS"

echo "== users, roles and ports"
for s in api proxy; do
  image_user=$(docker inspect --format '{{.Config.User}}' "$(docker compose images -q "$s" | sed -n 1p)")
  uid=$(in_api "$s" id -u)
  case "$image_user" in ""|root|0|0:*) fail "the $s image has no USER, or root: '$image_user'";; esac
  [[ "$uid" =~ ^[1-9][0-9]*$ ]] || fail "$s runs as uid '$uid'"
  ok "$s: image USER $image_user, running as uid $uid"
done
ROLE=$(in_api api python -c 'from sqlalchemy import text; from app.core.db import engine; print(engine.connect().execute(text("SELECT current_user")).scalar())')
test "$ROLE" = erp_app || fail "the API connects as $ROLE, not erp_app"
ok "the API connects as erp_app"
published() { docker inspect --format '{{range $p, $b := .NetworkSettings.Ports}}{{if $b}}{{$p}} {{end}}{{end}}' "$(docker compose ps -q "$1")"; }
for s in db redis api; do test -z "$(published "$s")" || fail "$s publishes $(published "$s")"; done
test "$(published proxy)" = "8080/tcp 8443/tcp " || fail "the proxy publishes '$(published proxy)'"
ok "only the proxy is published (8443, 8080); the API, PostgreSQL and Valkey are not"

echo "== TLS, redirect and headers"
test "$(curl -s --max-time 60 -o /dev/null -w '%{http_code} %{redirect_url}' "http://localhost:$HTTP_PORT/app/?x=1")" \
  = "301 https://localhost:$HTTPS_PORT/app/?x=1" || fail "HTTP does not redirect to HTTPS"
ok "HTTP redirects to HTTPS"
tls() { openssl s_client -connect "localhost:$HTTPS_PORT" -servername localhost -CAfile "$work/cert.pem" "$@" < /dev/null > "$work/tls" 2>&1; }
tls -tls1_2 -verify_return_error && tls -tls1_3 -verify_return_error || fail "TLS 1.2 or 1.3 with the certificate"
if tls -tls1_1 -cipher 'DEFAULT:@SECLEVEL=0'; then fail "TLS 1.1 is accepted"; fi
grep -qi "alert protocol version" "$work/tls" || { cat "$work/tls"; fail "TLS 1.1: not the proxy's refusal"; }
ok "TLS 1.2 and 1.3 with the certificate; TLS 1.1 is refused"
test "$(code "$BASE/health")" = 200 || fail "GET /health"
test "$(header strict-transport-security)" = "max-age=31536000" || fail "no HSTS"
test "$(header x-content-type-options)" = nosniff || fail "the API's nosniff header is lost"
test "$(header x-frame-options)" = DENY || fail "the API's X-Frame-Options is lost"
test "$(header x-frame-options | wc -l)" -eq 1 || fail "X-Frame-Options is sent twice"
CSP=$(sed -n 's/.*add_header Content-Security-Policy "\([^"]*\)" always;.*/\1/p' deploy/nginx.conf.template | sort -u)
[[ "$CSP" == "default-src 'self'; "* && "$CSP" != *$'\n'* ]] || fail "the proxy's template has no single policy: $CSP"
test "$(header content-security-policy)" = "$CSP" || fail "the API's Content-Security-Policy is lost"
test "$(header content-security-policy | wc -l)" -eq 1 || fail "Content-Security-Policy is sent twice"
RID=$(header x-request-id)
[[ "$RID" =~ ^[0-9a-f]{32}$ ]] || fail "X-Request-ID is not the proxy's id: $RID"
sleep 1
in_log api "rid=$RID GET /health -> 200" || fail "the API's log has no rid=$RID"
in_log proxy "rid=$RID" || fail "the proxy's log has no rid=$RID"
ok "HSTS added, the API's security headers kept (its Content-Security-Policy too), one request id in both logs"

echo "== the UI under its Content-Security-Policy (R14)"
test "$(code "$BASE/app/")" = 200 || fail "GET /app/"
test "$(header content-security-policy)" = "$CSP" || fail "the UI page lacks the Content-Security-Policy"
grep -q '<div id="root"></div>' "$work/answer" || fail "/app/ is not the UI"
grep -o '<script[^>]*>' "$work/answer" > "$work/scripts" || true
if [ ! -s "$work/scripts" ] || grep -qv ' src="/app/assets/' "$work/scripts"; then
  fail "the UI's scripts are not all its own files: $(cat "$work/scripts")"
fi
if grep -qiE '<style|[[:space:]](style|on[a-z]+)=' "$work/answer"; then fail "the UI page has inline style or a handler"; fi
js=$(grep -o 'src="/app/assets/[^"]*\.js"' "$work/answer" | sed -n 1p | cut -d'"' -f2)
test "$(code "$BASE$js")" = 200 && test "$(header content-security-policy)" = "$CSP" || fail "the UI's script $js"
ok "the UI page and its script carry the policy; the page has no inline script, style or handler"

echo "== request bodies over the app's limits are refused by the proxy, before the API"
head -c 2097152 /dev/zero | code -H 'Content-Type: application/json' --data-binary @- "$BASE/auth/login" > "$work/status"
test "$(cat "$work/status")" = 413 || fail "2 MiB to /auth/login: $(cat "$work/status")"
test "$(cat "$work/answer")" = '{"detail":"Request body is too large"}' || fail "the 413 answer is not the app's"
test "$(header strict-transport-security)" = "max-age=31536000" && test "$(header x-content-type-options)" = nosniff \
  && test "$(header content-security-policy)" = "$CSP" || fail "the proxy's 413 lacks the security headers"
RID413=$(header x-request-id)
[[ "$RID413" =~ ^[0-9a-f]{32}$ ]] || fail "the proxy's 413 has no request id"
# Chunked: 64 KiB over the limit, so the client has sent it all when the 413 comes (R26: with 1 MiB still unsent,
# Docker Desktop's port forwarding lost the proxy's answer and the request stalled; the proxy had logged its 413).
head -c 1114112 /dev/zero | code --http1.1 -H 'Content-Type: application/json' -H 'Transfer-Encoding: chunked' \
  --data-binary @- "$BASE/auth/login" > "$work/status"
test "$(cat "$work/status")" = 413 || fail "a 1 MiB + 64 KiB chunked body: $(cat "$work/status")"
head -c 7340032 /dev/zero | code -H 'Content-Type: application/octet-stream' --data-binary @- "$BASE/imports/preview" > "$work/status"
test "$(cat "$work/status")" = 413 || fail "7 MiB to /imports/preview: $(cat "$work/status")"
head -c 3145728 /dev/zero | code -H 'Content-Type: application/octet-stream' --data-binary @- "$BASE/imports/preview" > "$work/status"
test "$(cat "$work/status")" = 401 || fail "3 MiB to /imports/preview should reach the API (401 without a token): $(cat "$work/status")"
sleep 1
in_log api "POST /imports/preview -> 401" || fail "the API did not see the 3 MiB import"
if in_log api -- "-> 413\|rid=$RID413"; then fail "an oversized body reached the API"; fi
ok "1 MiB limit (declared and chunked), 6 MiB under /imports/; the API saw none of the refused bodies"

echo "== the first admin; production settings"
in_api api python -m app.bootstrap "CI Co" ci@example.com 'long-password-123' 27AAPFU0939F1ZV > /dev/null
test "$(code -d 'username=ci@example.com&password=long-password-123' "$BASE/auth/login")" = 200 || fail "admin sign-in"
grep -q '"mfa":"enrol"' "$work/answer" || fail "the admin is not asked to set up two-factor first"
test "$(code "$BASE/docs")" = 404 || fail "the API docs are on in production"
test "$(code -H 'Content-Type: application/json' -d '{"email":"ci@example.com"}' "$BASE/auth/password-reset/request")" = 503 \
  || fail "password reset by email should answer 503 with EMAIL_BACKEND=disabled"
ok "two-factor set up first, docs off, reset by email off"

echo "== end-to-end smoke test through the proxy, from inside the API image (standard library only)"
in_api -e BOOTSTRAP_TOTP_SECRET="$SMOKE_TOTP_SECRET" api python -m app.bootstrap "Smoke Co" smoke@example.com "$SMOKE_PASSWORD" 27AAPFU0939F1ZV > /dev/null
MSYS_NO_PATHCONV=1 docker compose exec -T api sh -c 'cat > /tmp/proxy-ca.pem' < "$work/cert.pem"   # the API image trusts the proxy's certificate
MSYS_NO_PATHCONV=1 docker compose exec -T -e API_URL=https://proxy:8443 -e SSL_CERT_FILE=/tmp/proxy-ca.pem \
  -e SMOKE_EMAIL=smoke@example.com -e SMOKE_PASSWORD="$SMOKE_PASSWORD" -e SMOKE_TOTP_SECRET="$SMOKE_TOTP_SECRET" \
  api python scripts/smoke_e2e.py > "$work/smoke" 2>&1 || { cat "$work/smoke"; fail "the smoke test"; }
tail -2 "$work/smoke"
ok "smoke test passed"

echo "== rate limits: per real client IP (a client's X-Forwarded-For is ignored), kept in Redis, 503 while it is down"
login() { code -H "X-Forwarded-For: $3" -d "username=$1&password=$2" "$BASE/auth/login"; }
in_log api "Rate limits are kept in Redis (maxmemory 134217728 bytes, policy allkeys-lru)" || fail "Redis is not the limiter"
for i in 1 2 3 4 5; do test "$(login nobody@example.com "wrong-password-$i" "203.0.113.$i")" = 401 || fail "failed login $i"; done
test "$(login nobody@example.com wrong-password-6 198.51.100.7)" = 429 || fail "a spoofed X-Forwarded-For dodged the lockout"
ok "the lockout holds whatever X-Forwarded-For the client sends"
docker compose restart api > /dev/null 2>&1
wait_healthy
test "$(login nobody@example.com wrong-password-7 198.51.100.8)" = 429 || fail "the lockout did not survive an API restart"
ok "the counts are in Redis: the lockout survives an API restart"
docker compose stop redis > /dev/null 2>&1
test "$(login ci@example.com long-password-123 198.51.100.9)" = 503 || fail "sign-in with Redis down"
grep -q "Temporarily unavailable; try again shortly" "$work/answer" || fail "the 503 answer"
sleep 1
in_log api "POST /auth/login -> 503" || fail "the 503 did not come from the API"
c -fsS -o /dev/null "$BASE/health" || fail "the API went down with Redis"
docker compose start redis > /dev/null 2>&1
for _ in $(seq 60); do test "$(in_api redis valkey-cli ping 2> /dev/null)" = PONG && break; sleep 2; done
test "$(login ci@example.com long-password-123 198.51.100.10)" = 200 || fail "sign-in after Redis came back"
in_log api "Rate limiter unavailable (Redis: " || fail "no log line for Redis being down"
if in_log api -F "$REDIS_PASSWORD"; then fail "REDIS_PASSWORD is in the API log"; fi
ok "sign-in answers 503 while Redis is down (never unlimited), the API stays up, the password stays out of the log"

echo "== the API down: the proxy answers 503 in the app's shape"
docker compose stop api > /dev/null 2>&1
t0=$SECONDS
test "$(code "$BASE/health")" = 503 || fail "with the API stopped"
[ $((SECONDS - t0)) -le 15 ] || fail "the proxy took $((SECONDS - t0)) s to give up on the stopped API (connect timeout 5 s)"
test "$(cat "$work/answer")" = '{"detail":"Temporarily unavailable; try again shortly"}' || fail "the proxy's 503 answer"
test "$(header strict-transport-security)" = "max-age=31536000" || fail "the proxy's 503 lacks HSTS"
test "$(header content-security-policy)" = "$CSP" || fail "the proxy's 503 lacks the Content-Security-Policy"
docker compose start api > /dev/null 2>&1
wait_healthy
ok "503 with the app's message within seconds while the API is down; back once it is up"
