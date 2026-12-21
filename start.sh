#!/usr/bin/env bash
# One-command launcher for The Sims FreePlay v5.26.1 Private Server
# Usage: sudo ./start.sh [LAN_IP] [extra run.py serve args...]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [ ! -x ".venv/bin/python" ]; then
  echo "ERROR: Python virtual environment not found at .venv/bin/python" >&2
  echo "Run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

detect_lan_ip() {
  local ip=""
  ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  if [[ -n "$ip" && "$ip" != 127.* && "$ip" != 169.254.* && "$ip" != 192.168.122.* ]]; then
    echo "$ip"
    return 0
  fi
  local candidate=""
  for candidate in $(hostname -I 2>/dev/null || true); do
    if [[ "$candidate" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] && \
       [[ "$candidate" != 127.* ]] && \
       [[ "$candidate" != 169.254.* ]] && \
       [[ "$candidate" != 192.168.122.* ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

# Detect LAN IP automatically unless passed as first positional argument (non-flag)
LAN_IP="${SFP_DNS_IP:-}"
if [ $# -ge 1 ] && [[ "$1" != -* ]]; then
  LAN_IP="$1"
  shift
fi
if [ -z "$LAN_IP" ]; then
  # After a cold boot the router can take about a minute to hand out an address, and the DNS
  # listener cannot start without it.
  for _attempt in $(seq 1 180); do
    LAN_IP="$(detect_lan_ip || true)"
    if [ -n "$LAN_IP" ]; then
      break
    fi
    if [ "$_attempt" = 1 ]; then
      echo "[init] Waiting for the network (up to 3 minutes)..."
    fi
    sleep 1
  done
fi
if [ -z "$LAN_IP" ] && [ -f "data/vpn/config.json" ]; then
  LAN_IP="$(.venv/bin/python -c 'import json; d=json.load(open("data/vpn/config.json")); print(d.get("lan_ip",""))' 2>/dev/null || true)"
  if [[ "$LAN_IP" == 127.* ]]; then
    LAN_IP=""
  fi
fi
if [ -z "$LAN_IP" ]; then
  LAN_IP="127.0.0.1"
fi

# Auto-initialize Root CA if missing
if [ ! -f "certs/ca.crt" ] || [ ! -f "certs/ca.key" ]; then
  echo "[init] Generating private server Root CA..."
  .venv/bin/python run.py init-ca --pre-mint
fi

HTTP_PORT="${SFP_HTTP_PORT:-80}"
HTTPS_PORT="${SFP_HTTPS_PORT:-443}"
HTTP_HOST="$LAN_IP"
if [ "$HTTP_PORT" != "80" ]; then
  HTTP_HOST="$LAN_IP:$HTTP_PORT"
fi

echo "================================================================"
echo "  The Sims FreePlay v5.26.1 Private Server"
echo "================================================================"
echo "  LAN / Wi-Fi DNS IP : $LAN_IP"
echo "  HTTP Port          : $HTTP_PORT  |  HTTPS Port : $HTTPS_PORT"
echo "  Admin Dashboard    : http://$HTTP_HOST/admin"
echo "  Local VPN Portal   : http://$HTTP_HOST/vpn"
echo "  iOS Setup & Tweak  : http://$HTTP_HOST/tweak"
echo "  Direct Tweak .deb  : http://$HTTP_HOST/tweak/sfp-private.deb"
echo "  Root CA Profile    : http://$HTTP_HOST/profile.mobileconfig"
echo "================================================================"
if [ "$HTTPS_PORT" != "443" ]; then
  echo "  WARNING: HTTPS port is $HTTPS_PORT. Game clients reach the server via DNS"
  echo "  redirection and always connect on 443, so forward 443 -> $HTTPS_PORT"
  echo "  (e.g. a router/iptables rule) or they will fail to sign in."
  echo "================================================================"
fi

exec .venv/bin/python run.py serve \
  --mode multi_domain \
  --port "$HTTP_PORT" \
  --https-port "$HTTPS_PORT" \
  --no-proxy \
  --with-dns \
  --dns-ip "$LAN_IP" \
  "$@"
