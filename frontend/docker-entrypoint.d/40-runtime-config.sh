#!/bin/sh
set -eu

: "${VITE_API_BASE_URL:=http://localhost:8000}"
: "${VITE_WS_BASE_URL:=$(printf '%s' "$VITE_API_BASE_URL" | sed -e 's#^https://#wss://#' -e 's#^http://#ws://#')}"
export VITE_API_BASE_URL VITE_WS_BASE_URL

envsubst '${VITE_API_BASE_URL} ${VITE_WS_BASE_URL}' \
  < /usr/share/nginx/html/config.js.template \
  > /usr/share/nginx/html/config.js
