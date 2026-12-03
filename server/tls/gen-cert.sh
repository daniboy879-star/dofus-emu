#!/usr/bin/env bash
# Self-signed localhost cert + local CA for the loopback testbed.
# Client must trust server/tls/ca.crt in its WebKit trust store, OR use the
# app's TLS-bypass if it has one (record which; see server/README.md).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
# local CA
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$DIR/ca.key" -out "$DIR/ca.crt" \
  -days 3650 -subj "/CN=DofusTouch Local Test CA" 2>/dev/null
# server cert CN=localhost signed by local CA, SAN localhost + 127.0.0.1
openssl req -newkey rsa:2048 -nodes -keyout "$DIR/server.key" -out "$DIR/server.csr" \
  -subj "/CN=localhost" 2>/dev/null
cat > "$DIR/server.ext" <<EOF
subjectAltName=DNS:localhost,IP:127.0.0.1
extendedKeyUsage=serverAuth
EOF
openssl x509 -req -in "$DIR/server.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" -CAcreateserial \
  -out "$DIR/server.crt" -days 825 -extfile "$DIR/server.ext" 2>/dev/null
echo "wrote $DIR/ca.crt $DIR/server.crt $DIR/server.key"
openssl x509 -in "$DIR/server.crt" -noout -subject -issuer -ext subjectAltName
