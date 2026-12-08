#!/usr/bin/env bash
# Richt Incidentrapport in binnen de container. Wordt door create-incidentrapport-lxc.sh gedraaid.
set -uo pipefail

REPO="${REPO:-Theberas04/incidentrapport}"
TAK="${TAK:-main}"
APP="/opt/incidentrapport"
DATA_DIR="/var/lib/incidentrapport"
POORT="${INCIDENT_POORT:-8240}"

log()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[fout]\033[0m %s\n' "$*" >&2; exit 1; }

# Het kale Debian-sjabloon heeft geen curl; eerst zorgen dat die er is.
if ! command -v curl >/dev/null 2>&1; then
  apt-get update -qq 2>/dev/null || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ca-certificates curl >/dev/null 2>&1 || true
fi

log "Pakketten installeren"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq 2>/dev/null || true
apt-get install -y -qq python3 git ca-certificates curl >/dev/null 2>&1 || true
command -v python3 >/dev/null 2>&1 || die "python3 ontbreekt en kon niet geinstalleerd worden (geen internet in de container?)."
command -v git >/dev/null 2>&1 || die "git ontbreekt en kon niet geinstalleerd worden."

log "Gebruiker en mappen"
id incidentrapport >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin incidentrapport || true
mkdir -p "$DATA_DIR"

log "De app ophalen van GitHub ($REPO)"
if [ -d "$APP/.git" ]; then
  git -C "$APP" fetch --prune --tags >/dev/null 2>&1 && git -C "$APP" reset --hard "origin/$TAK" >/dev/null 2>&1 || true
elif [ -f "$APP/engine/server.py" ]; then
  log "De app staat er al (geen git); ik laat hem staan."
else
  rm -rf "$APP"
  git clone --depth 1 --branch "$TAK" "https://github.com/$REPO.git" "$APP" \
    || die "Kon de app niet ophalen van github.com/$REPO. Is de repo openbaar?"
fi
[ -f "$APP/engine/server.py" ] || die "De app is onvolledig: engine/server.py ontbreekt."

# Zonder deze regel kan de beheerder in de webpagina niet bijwerken: dan mist de
# map zijn herkomst en weigert git.
if [ -d "$APP/.git" ]; then
  git -C "$APP" config --global --add safe.directory "$APP" 2>/dev/null || true
  chown -R incidentrapport:incidentrapport "$APP/.git" 2>/dev/null || true
fi
chown -R incidentrapport:incidentrapport "$DATA_DIR" "$APP" 2>/dev/null || true

log "De dienst opzetten (poort $POORT)"
cat > /etc/systemd/system/incidentrapport.service <<UNIT
[Unit]
Description=Incidentrapport
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=incidentrapport
WorkingDirectory=$APP
Environment=INCIDENT_DATA=$DATA_DIR
Environment=INCIDENT_POORT=$POORT
ExecStart=/usr/bin/python3 $APP/engine/server.py --poort $POORT
Restart=always
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now incidentrapport >/dev/null 2>&1 || true
sleep 2

if systemctl is-active --quiet incidentrapport; then
  VERSIE="$(curl -fsS "http://127.0.0.1:$POORT/health" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["versie"])' 2>/dev/null || echo "?")"
  log "Incidentrapport draait op poort $POORT (versie $VERSIE)."
  log "Maak het beheerdersaccount aan op de pagina en zet daarna de AI-sleutel bij Instellingen."
else
  systemctl status incidentrapport --no-pager -l 2>&1 | tail -20 | sed 's/^/    /'
  die "De dienst startte niet. Kijk met: journalctl -u incidentrapport -n 40"
fi
