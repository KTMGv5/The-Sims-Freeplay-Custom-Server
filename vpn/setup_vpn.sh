#!/usr/bin/env bash
# One-command L2TP/IPSec VPN installer & config sync for Sims FreePlay v5.26.1 Private Server.
# Supports native iOS 6.1.6 (iPhone 3GS), iOS 8.4.1 (iPad 2/4), macOS, and Windows.
#
# Usage:
#   sudo ./vpn/setup_vpn.sh              # Full install + configure + start services
#   sudo ./vpn/setup_vpn.sh --apply-only # Re-apply data/vpn/config.json & restart daemons
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: Please run with sudo: sudo $0 $*" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CFG_JSON="$PROJECT_ROOT/data/vpn/config.json"
APPLY_ONLY=0
if [ "${1:-}" = "--apply-only" ]; then
  APPLY_ONLY=1
fi

# 1. Install strongSwan + xl2tpd + ppp + extra legacy crypto plugins (for iOS 6/8 IKEv1)
if [ "$APPLY_ONLY" -eq 0 ]; then
  echo "[1/5] Installing strongSwan, xl2tpd, and PPP packages..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq \
    strongswan \
    strongswan-starter \
    strongswan-charon \
    libstrongswan-standard-plugins \
    libstrongswan-extra-plugins \
    xl2tpd \
    ppp \
    iptables
else
  if ! command -v ipsec >/dev/null 2>&1 || ! command -v xl2tpd >/dev/null 2>&1; then
    echo "ERROR: strongSwan/xl2tpd are not installed yet. Run 'sudo ./vpn/setup_vpn.sh' first." >&2
    exit 1
  fi
fi

# 2. Ensure data/vpn/config.json exists (generates secure defaults via the server storage if missing)
if [ ! -f "$CFG_JSON" ]; then
  echo "[2/5] Initializing default VPN configuration in the server database & $CFG_JSON..."
  "$PROJECT_ROOT/.venv/bin/python" - <<PY
from sfp_server.config import ServerSettings
from sfp_server.storage import ServerStorage
from sfp_server.vpn.routes import load_vpn_config
cfg = ServerSettings()
cfg.ensure_dirs()
st = ServerStorage(cfg.db_path, database_url=cfg.database_url)
load_vpn_config(cfg, st)
st.close()
PY
fi

# Keep data/vpn owned by the invoking non-root user if available
if [ -n "${SUDO_USER:-}" ] && id "$SUDO_USER" >/dev/null 2>&1; then
  chown -R "$SUDO_USER:$SUDO_USER" "$PROJECT_ROOT/data/vpn" || true
fi

# 3. Ensure IKEv2 server certificate signed by SFP Private CA exists for Android .sswan profiles
echo "[3/5] Writing strongSwan (L2TP + IKEv2) & xl2tpd configs from $CFG_JSON..."
"$PROJECT_ROOT/.venv/bin/python" - "$PROJECT_ROOT" "$CFG_JSON" <<'PY'
import datetime
import ipaddress
import json
import os
import sys
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from sfp_server.tls.ca import CertificateAuthority

project_root = Path(sys.argv[1])
cfg = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
public_host = str(cfg.get("public_host") or "").strip().split(":")[0]
lan_ip = str(cfg.get("lan_ip") or "192.168.1.100").strip()
vpn_id = public_host or lan_ip

ca = CertificateAuthority(project_root / "certs")
ca_cert_path, ca_key_path = ca.ensure_ca()
ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
san_entries = []
seen_san = set()
for host in (vpn_id, public_host, lan_ip):
    h = (host or "").strip()
    if not h or h in seen_san:
        continue
    seen_san.add(h)
    try:
        ip_obj = ipaddress.ip_address(h)
        san_entries.append(x509.IPAddress(ip_obj))
        # Android strongSwan also matches raw IPv4 string as DNS/FQDN id in some versions
        san_entries.append(x509.DNSName(h))
    except ValueError:
        san_entries.append(x509.DNSName(h))

now = datetime.datetime.now(datetime.timezone.utc)
srv_cert = (
    x509.CertificateBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, vpn_id)]))
    .issuer_name(ca_cert.subject)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(days=1))
    .not_valid_after(now + datetime.timedelta(days=3650))
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
    .sign(ca_key, hashes.SHA256())
)

for d in ("/etc/ipsec.d/cacerts", "/etc/ipsec.d/certs", "/etc/ipsec.d/private"):
    Path(d).mkdir(parents=True, exist_ok=True)
Path("/etc/ipsec.d/cacerts/sfp-ca.crt").write_bytes(ca_cert_path.read_bytes())
Path("/etc/ipsec.d/certs/sfp-vpn-server.crt").write_bytes(
    srv_cert.public_bytes(serialization.Encoding.PEM)
)
key_dest = Path("/etc/ipsec.d/private/sfp-vpn-server.key")
key_dest.write_bytes(
    key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
)
os.chmod(key_dest, 0o600)
print(f"Refreshed IKEv2 server cert for SANs: {sorted(seen_san)}")
PY

python3 - "$CFG_JSON" <<'PY'
import json, os, sys
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
psk = str(cfg["psk"])
public_host = str(cfg.get("public_host") or "").strip().split(":")[0]
lan_ip = str(cfg.get("lan_ip") or "192.168.1.100").strip()
vpn_id = public_host or lan_ip
local_ip = str(cfg.get("vpn_local_ip") or "10.10.20.1")
pool_start = str(cfg.get("vpn_pool_start") or "10.10.20.10")
pool_end = str(cfg.get("vpn_pool_end") or "10.10.20.200")
dns1 = str(cfg.get("dns_primary") or lan_ip or "192.168.1.100")
dns2 = str(cfg.get("dns_secondary") or "1.1.1.1")
users = cfg.get("users") or []

# /etc/ipsec.conf — L2TP/IPSec PSK (iOS 6/8, legacy Android) + IKEv2 PSK (Android 12+) + IKEv2 EAP (strongSwan .sswan)
ipsec_conf = f"""# Managed by Sims FreePlay Private Server (vpn/setup_vpn.sh)
config setup
  uniqueids=no
  charondebug="ike 1, knl 1, cfg 0"

conn sfp-l2tp
  auto=add
  keyexchange=ikev1
  authby=secret
  type=transport
  left=%defaultroute
  leftprotoport=17/1701
  right=%any
  rightprotoport=17/%any
  dpddelay=60
  dpdtimeout=300
  dpdaction=clear
  rekey=no
  ikelifetime=24h
  keylife=12h
  ike=aes256-sha256-modp2048,aes256-sha1-modp2048,aes256-sha1-modp1024,aes128-sha1-modp1024,3des-sha1-modp1024
  esp=aes256-sha256,aes256-sha1,aes128-sha1,3des-sha1

conn sfp-ikev2-psk
  auto=add
  keyexchange=ikev2
  authby=secret
  left=%defaultroute
  leftid={vpn_id}
  leftsubnet=0.0.0.0/0
  right=%any
  rightid=%any
  rightsourceip=10.10.20.201-10.10.20.240
  rightdns={dns1},{dns2}
  dpddelay=60
  dpdtimeout=300
  dpdaction=clear
  ikelifetime=24h
  keylife=12h
  ike=aes256-sha256-modp2048,aes128-sha256-modp2048,aes256gcm16-prfsha256-ecp256,aes128gcm16-prfsha256-ecp256,aes256-sha1-modp2048!
  esp=aes256-sha256,aes128-sha256,aes256gcm16,aes128gcm16,aes256-sha1!

conn sfp-ikev2-eap
  auto=add
  keyexchange=ikev2
  left=%defaultroute
  leftid={vpn_id}
  leftauth=pubkey
  leftcert=sfp-vpn-server.crt
  leftsendcert=always
  leftsubnet=0.0.0.0/0
  right=%any
  rightid=%any
  rightauth=eap-mschapv2
  eap_identity=%identity
  rightsourceip=10.10.20.201-10.10.20.240
  rightdns={dns1},{dns2}
  dpddelay=60
  dpdtimeout=300
  dpdaction=clear
  ikelifetime=24h
  keylife=12h
  ike=aes256-sha256-modp2048,aes128-sha256-modp2048,aes256gcm16-prfsha256-ecp256,aes128gcm16-prfsha256-ecp256,aes256-sha1-modp2048!
  esp=aes256-sha256,aes128-sha256,aes256gcm16,aes128gcm16,aes256-sha1!
"""
Path("/etc/ipsec.conf").write_text(ipsec_conf, encoding="utf-8")

# /etc/ipsec.secrets
sec_lines = [
    "# Managed by SFP VPN",
    f': PSK "{psk}"',
    ": RSA sfp-vpn-server.key",
]
for u in users:
    uname = str(u.get("username", "")).strip()
    pw = str(u.get("password", "")).strip()
    if uname and pw:
        sec_lines.append(f'"{uname}" : EAP "{pw}"')
secrets_path = Path("/etc/ipsec.secrets")
secrets_path.write_text("\n".join(sec_lines) + "\n", encoding="utf-8")
os.chmod(secrets_path, 0o600)

# /etc/xl2tpd/xl2tpd.conf (note: xl2tpd uses ';' for comments, not '#')
Path("/etc/xl2tpd").mkdir(parents=True, exist_ok=True)
xl2tpd_conf = f"""; Managed by Sims FreePlay Private Server (vpn/setup_vpn.sh)
[global]
port = 1701
ipsec saref = no
listen-addr = 0.0.0.0

[lns default]
ip range = {pool_start}-{pool_end}
local ip = {local_ip}
require chap = yes
refuse pap = yes
require authentication = yes
name = sfp-l2tp-vpn
pppoptfile = /etc/ppp/options.xl2tpd
length bit = yes
"""
Path("/etc/xl2tpd/xl2tpd.conf").write_text(xl2tpd_conf, encoding="utf-8")

# /etc/ppp/options.xl2tpd — pushes private game DNS automatically!
Path("/etc/ppp").mkdir(parents=True, exist_ok=True)
ppp_opts = f"""# Managed by Sims FreePlay Private Server (vpn/setup_vpn.sh)
ipcp-accept-local
ipcp-accept-remote
ms-dns {dns1}
ms-dns {dns2}
noccp
auth
mtu 1280
mru 1280
proxyarp
idle 0
lcp-echo-failure 6
lcp-echo-interval 60
connect-delay 5000
"""
Path("/etc/ppp/options.xl2tpd").write_text(ppp_opts, encoding="utf-8")

# /etc/ppp/chap-secrets
chap_lines = ["# Managed by Sims FreePlay Private Server (vpn/setup_vpn.sh)", "# client  server  secret  IP addresses"]
for u in users:
    uname = str(u.get("username", "")).strip()
    pw = str(u.get("password", "")).strip()
    if uname and pw:
        chap_lines.append(f'"{uname}" * "{pw}" *')
chap_path = Path("/etc/ppp/chap-secrets")
chap_path.write_text("\n".join(chap_lines) + "\n", encoding="utf-8")
os.chmod(chap_path, 0o600)
print(f"Configured {len(users)} VPN user(s), DNS={dns1}, pool={pool_start}-{pool_end}")
PY

# 4. Enable IPv4 forwarding, disable ICMP redirects, and configure NAT masquerade (persisted via systemd)
echo "[4/5] Enabling IPv4 forwarding, NAT masquerade, and firewall rules..."
WAN_IFACE="$(ip -4 route show default | awk '/default/ {for(i=1;i<=NF;i++) if($i=="dev") {print $(i+1); exit}}')"
WAN_IFACE="${WAN_IFACE:-eth0}"
VPN_SUBNET="$(python3 -c "import json; print(json.load(open('$CFG_JSON')).get('vpn_subnet', '10.10.20.0/24'))")"

cat > /etc/sysctl.d/99-sfp-vpn.conf <<'EOF'
net.ipv4.ip_forward = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv4.conf.default.send_redirects = 0
EOF
sysctl --system >/dev/null 2>&1 || sysctl -p /etc/sysctl.d/99-sfp-vpn.conf >/dev/null

# Helper script for NAT rules + systemd persistence across reboots
cat > /usr/local/sbin/sfp-vpn-nat.sh <<EOF
#!/usr/bin/env bash
set -e
iptables -t nat -C POSTROUTING -s "$VPN_SUBNET" -o "$WAN_IFACE" -j MASQUERADE 2>/dev/null || \
  iptables -t nat -A POSTROUTING -s "$VPN_SUBNET" -o "$WAN_IFACE" -j MASQUERADE
iptables -C FORWARD -s "$VPN_SUBNET" -j ACCEPT 2>/dev/null || \
  iptables -A FORWARD -s "$VPN_SUBNET" -j ACCEPT
iptables -C FORWARD -d "$VPN_SUBNET" -m state --state RELATED,ESTABLISHED -j ACCEPT 2>/dev/null || \
  iptables -A FORWARD -d "$VPN_SUBNET" -m state --state RELATED,ESTABLISHED -j ACCEPT
EOF
chmod 0755 /usr/local/sbin/sfp-vpn-nat.sh
/usr/local/sbin/sfp-vpn-nat.sh

cat > /etc/systemd/system/sfp-vpn-nat.service <<'EOF'
[Unit]
Description=Sims FreePlay Private VPN NAT & Forwarding Rules
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/sfp-vpn-nat.sh
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

# If UFW is active, open ONLY UDP 500 & 4500 publicly and allow VPN subnet internally
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  echo "  UFW is active -> allowing UDP 500, UDP 4500, and internal VPN subnet $VPN_SUBNET..."
  ufw allow 500/udp comment "SFP IPSec IKE" >/dev/null || true
  ufw allow 4500/udp comment "SFP IPSec NAT-T" >/dev/null || true
  ufw allow from "$VPN_SUBNET" to any comment "SFP VPN clients -> local server" >/dev/null || true
  ufw route allow in on ppp+ out on "$WAN_IFACE" comment "SFP VPN internet NAT" >/dev/null || true
  ufw route allow from "$VPN_SUBNET" out on "$WAN_IFACE" comment "SFP IKEv2 VPN internet NAT" >/dev/null || true
fi

# 5. Start & enable strongSwan + xl2tpd cleanly
echo "[5/5] Starting strongSwan (IPSec) and xl2tpd (L2TP)..."
systemctl daemon-reload
systemctl enable --now sfp-vpn-nat.service >/dev/null 2>&1 || true
# Avoid swanctl conflict with ipsec.conf starter
systemctl disable --now strongswan-swanctl 2>/dev/null || true
systemctl enable strongswan-starter xl2tpd >/dev/null 2>&1 || true
systemctl restart strongswan-starter
systemctl restart xl2tpd

sleep 1
echo "================================================================"
echo "  SFP L2TP/IPSec VPN Status"
echo "================================================================"
echo "  strongswan-starter : $(systemctl is-active strongswan-starter || true)"
echo "  xl2tpd             : $(systemctl is-active xl2tpd || true)"
echo "  WAN interface      : $WAN_IFACE (NAT for $VPN_SUBNET)"
echo "  Router ports needed: UDP 500 & UDP 4500 -> $(hostname -I | awk '{print $1}')"
echo "  Local VPN Portal   : http://$(hostname -I | awk '{print $1}')/vpn"
echo "================================================================"
