#!/usr/bin/env bash
# Haalt de nieuwste stand van GitHub en herstart de dienst. Draai dit binnen de
# container. De beheerder kan hetzelfde ook met de knop in het beheerpaneel doen.
set -uo pipefail

APP="${APP:-/opt/incidentrapport}"
TAK="${TAK:-main}"

log() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[fout]\033[0m %s\n' "$*" >&2; exit 1; }

[ -d "$APP/.git" ] || die "$APP is geen git-map; bijwerken gaat niet. Haal de app opnieuw met de installatie."
[ "$(id -u)" -eq 0 ] || die "Draai dit als root: sudo bash $0"

log "Oude versie: $(cat $APP/version.txt 2>/dev/null || echo '?')"
git -C "$APP" fetch --prune --tags || die "Kon niet bij GitHub komen."
git -C "$APP" reset --hard "origin/$TAK" || die "Kon de nieuwste stand niet ophalen."
chown -R incidentrapport:incidentrapport "$APP" 2>/dev/null || true
log "Nieuwe versie: $(cat $APP/version.txt 2>/dev/null || echo '?')"

systemctl restart incidentrapport
sleep 2
systemctl is-active --quiet incidentrapport && log "De Incidentrapport draait weer." || die "De dienst startte niet; kijk met: journalctl -u incidentrapport -n 40"
