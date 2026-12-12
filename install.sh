#!/usr/bin/env bash
# Install or update printgui as a systemd service (Debian / Ubuntu).
# Run it from the repository folder:
#
#   sudo ./install.sh --printer 192.168.1.50 [--port 8077] [--speed 0] [--token SECRET]
#                     [--relay https://relay.example.com --name "Your name"] [--tz Europe/Berlin]
#
# Files: /opt/printgui (code), /etc/printgui/printgui.env (settings, kept on update),
#        /var/lib/printgui/jobs.jsonl (job history). Service: printgui.service
set -euo pipefail

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

PRINTER="" PORT="" SPEED="" TOKEN="" RELAY="" NAME="" TZONE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --printer) PRINTER="${2:?}"; shift 2 ;;
    --port)    PORT="${2:?}"; shift 2 ;;
    --speed)   SPEED="${2:?}"; shift 2 ;;
    --token)   TOKEN="${2:?}"; shift 2 ;;
    --relay)   RELAY="${2:?}"; shift 2 ;;
    --name)    NAME="${2:?}"; shift 2 ;;
    --tz)      TZONE="${2:?}"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1"; usage 1 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || exec sudo "$0" ${PRINTER:+--printer "$PRINTER"} ${PORT:+--port "$PORT"} \
  ${SPEED:+--speed "$SPEED"} ${TOKEN:+--token "$TOKEN"} ${RELAY:+--relay "$RELAY"} ${NAME:+--name "$NAME"} \
  ${TZONE:+--tz "$TZONE"}

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/printgui
ENVDIR=/etc/printgui
ENVF=$ENVDIR/printgui.env
UNIT=/etc/systemd/system/printgui.service
PY=/usr/bin/python3

[ -f "$SRC/printgui/server.py" ] || { echo "run me from the printgui repository folder"; exit 1; }

# ---- dependencies (system packages: the service runs without access to anyone's home folder)
need=()
"$PY" -s -c 'import PIL, sys; sys.exit(int(PIL.__version__.split(".")[0]) < 8)' 2>/dev/null || need+=(python3-pil)
"$PY" -s -c 'import qrcode' 2>/dev/null || need+=(python3-qrcode)
"$PY" -s -c 'import cryptography' 2>/dev/null || need+=(python3-cryptography)
[ -f /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ] || need+=(fonts-dejavu-core)
if [ ${#need[@]} -gt 0 ]; then
  if command -v apt-get >/dev/null; then
    echo "== installing ${need[*]}"
    apt-get install -y "${need[@]}"
  else
    echo "!! missing: ${need[*]} (Python 3 with Pillow >= 8, qrcode, DejaVu fonts). Install them and run again."
    exit 1
  fi
fi

# ---- code
echo "== installing code to $DEST"
rm -rf "$DEST.new" && mkdir -p "$DEST.new"
cp -r "$SRC/printgui" "$DEST.new/"
find "$DEST.new" -name '__pycache__' -prune -exec rm -rf {} +
"$PY" -m py_compile "$DEST.new/printgui/server.py" && find "$DEST.new" -name '__pycache__' -prune -exec rm -rf {} +
rm -rf "$DEST" && mv "$DEST.new" "$DEST"
chmod -R a+rX "$DEST"

# ---- settings: created once, then only the values given as options are changed
mkdir -p "$ENVDIR"
if [ ! -f "$ENVF" ]; then
  [ -n "$PRINTER" ] || { echo "!! first install: tell me the printer address: --printer 192.168.1.50"; exit 1; }
  cp "$SRC/printgui.env.example" "$ENVF"
  echo "== created $ENVF"
fi
setvar() {  # setvar KEY VALUE: replace or append KEY=VALUE in the env file
  if grep -q "^$1=" "$ENVF"; then sed -i "s|^$1=.*|$1=$2|" "$ENVF"; else echo "$1=$2" >> "$ENVF"; fi
}
[ -n "$PRINTER" ] && setvar PRINTER_HOST "$PRINTER"
[ -n "$PORT" ]    && setvar LISTEN_PORT "$PORT"
[ -n "$SPEED" ]   && setvar PRINT_SPEED "$SPEED"
[ -n "$TOKEN" ]   && setvar API_TOKEN "$TOKEN"
[ -n "$RELAY" ]   && setvar RELAY_URL "$RELAY"
[ -n "$NAME" ]    && setvar FRIEND_NAME "$NAME"
[ -n "$TZONE" ]   && setvar TZ "$TZONE"
chmod 640 "$ENVF"   # may hold the API token
# shellcheck disable=SC1090
. "$ENVF"
LPORT="${LISTEN_PORT:-8077}"

if command -v ss >/dev/null && ss -ltnH "sport = :$LPORT" | grep -q . && ! systemctl is-active --quiet printgui; then
  echo "!! port $LPORT is taken by something else:"; ss -ltnp "sport = :$LPORT"
  echo "   choose another one: sudo ./install.sh --port 8099"; exit 1
fi

# ---- service
cat > "$UNIT" <<UNIT
[Unit]
Description=printgui: web GUI, API and MCP server for a thermal printer
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=$ENVF
ExecStart=$PY $DEST/printgui/server.py
DynamicUser=yes
StateDirectory=printgui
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
systemctl enable printgui >/dev/null 2>&1
systemctl restart printgui

# ---- check
ST=""
for _ in 1 2 3 4 5 6 7 8; do
  ST="$(curl -s --max-time 4 "http://127.0.0.1:$LPORT/api/v1/status" || true)"
  [ -n "$ST" ] && break; sleep 1
done
if [ -z "$ST" ]; then
  echo "!! printgui did not start:"; journalctl -u printgui -n 30 --no-pager; exit 1
fi
case "$ST" in
  *'"online": true'*) echo "== printgui is running, the printer answers on ${PRINTER_HOST}:${PRINTER_PORT:-9100}" ;;
  *) echo "!! printgui is running, but the printer does not answer on ${PRINTER_HOST}:${PRINTER_PORT:-9100}" ;;
esac
if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "   ufw is active: open the port for your LAN, e.g.  sudo ufw allow from 192.168.1.0/24 to any port $LPORT proto tcp"
fi
echo
for ip in $(hostname -I 2>/dev/null); do
  case "$ip" in *:*) continue ;; esac
  echo "   GUI  http://$ip:$LPORT/     API  http://$ip:$LPORT/api/v1/guide     MCP  http://$ip:$LPORT/mcp"
done
