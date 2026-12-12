#!/usr/bin/env bash
# Install or update the printgui relay on a public server (Debian / Ubuntu).
# Run it from the repository folder:
#
#   sudo ./relay/install-relay.sh --domain relay.example.com [--port 8078]
#
# The relay listens on 127.0.0.1 and needs a TLS reverse proxy in front. If Caddy is
# installed, a site block for the domain is added to /etc/caddy/Caddyfile (a backup is kept).
# Point the domain's DNS A/AAAA record at this server first.
set -euo pipefail

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

DOMAIN="" PORT=8078
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:?}"; shift 2 ;;
    --port)   PORT="${2:?}"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1"; usage 1 ;;
  esac
done
[ "$(id -u)" -eq 0 ] || exec sudo "$0" ${DOMAIN:+--domain "$DOMAIN"} --port "$PORT"

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/printgui-relay
UNIT=/etc/systemd/system/printgui-relay.service
PY=/usr/bin/python3
[ -f "$SRC/relay.py" ] || { echo "run me from the printgui repository folder"; exit 1; }

if ! "$PY" -s -c 'import cryptography' 2>/dev/null; then
  command -v apt-get >/dev/null || { echo "!! install python3-cryptography and run again"; exit 1; }
  echo "== installing python3-cryptography"; apt-get install -y python3-cryptography
fi

echo "== installing relay to $DEST"
mkdir -p "$DEST"
install -m 0644 "$SRC/relay.py" "$DEST/relay.py"
rm -rf "$DEST/static" && cp -r "$SRC/static" "$DEST/static" && chmod -R a+rX "$DEST/static"   # the phone page
"$PY" -m py_compile "$DEST/relay.py" && rm -rf "$DEST/__pycache__"

cat > "$UNIT" <<UNIT
[Unit]
Description=printgui relay: mailbox for printgui friends
After=network-online.target
Wants=network-online.target

[Service]
Environment=RELAY_LISTEN_ADDR=127.0.0.1
Environment=RELAY_PORT=$PORT
ExecStart=$PY $DEST/relay.py
DynamicUser=yes
StateDirectory=printgui-relay
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable printgui-relay >/dev/null 2>&1
systemctl restart printgui-relay
for _ in 1 2 3 4 5 6; do curl -sf "http://127.0.0.1:$PORT/v1/health" >/dev/null && break; sleep 1; done
curl -sf "http://127.0.0.1:$PORT/v1/health" >/dev/null || { echo "!! relay did not start:"; journalctl -u printgui-relay -n 30 --no-pager; exit 1; }
echo "== relay is running on 127.0.0.1:$PORT"

[ -n "$DOMAIN" ] || { echo "   no --domain given: put a TLS reverse proxy in front of 127.0.0.1:$PORT yourself"; exit 0; }

CADDYFILE=/etc/caddy/Caddyfile
if command -v caddy >/dev/null && [ -f "$CADDYFILE" ]; then
  if grep -q "^# printgui-relay $DOMAIN\$" "$CADDYFILE"; then
    echo "== Caddy already serves $DOMAIN"
  else
    BAK="$CADDYFILE.bak.$(date +%Y%m%d-%H%M%S)"
    cp "$CADDYFILE" "$BAK"
    printf '\n# printgui-relay %s\n%s {\n\treverse_proxy 127.0.0.1:%s\n}\n' "$DOMAIN" "$DOMAIN" "$PORT" >> "$CADDYFILE"
    if ! caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null 2>&1; then
      cp "$BAK" "$CADDYFILE"
      echo "!! the Caddyfile did not validate with the new block; restored $BAK"
      caddy validate --config "$CADDYFILE" --adapter caddyfile 2>&1 | tail -5
      exit 1
    fi
    systemctl reload caddy
    echo "== added $DOMAIN to Caddy (backup: $BAK)"
  fi
  echo "== checking https://$DOMAIN (the first certificate can take up to a minute)"
  OK=""
  for _ in $(seq 1 10); do
    curl -sf --max-time 4 "https://$DOMAIN/v1/health" >/dev/null && { OK=1; break; }; sleep 3
  done
  if [ -n "$OK" ]; then
    echo "== https://$DOMAIN works"
  else
    echo "!! https://$DOMAIN does not answer yet: check that its DNS points at this server and ports 80/443 are open"
  fi
else
  echo "   Caddy not found: proxy https://$DOMAIN to http://127.0.0.1:$PORT with your web server"
fi
echo
echo "   On every printgui:  sudo ./install.sh --relay https://$DOMAIN --name 'Your name'"
echo "   Phones join from an invitation link (https://$DOMAIN/#pg1:...) and need nothing installed."
