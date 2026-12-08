#!/usr/bin/env bash
# Incidentrapport op een Proxmox-host zetten. Draai dit als root op de host:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/Theberas04/incidentrapport/main/deploy/proxmox/install.sh)"
#
# Wil je alleen kijken wat er zou gebeuren: zet DROOG=1 ervoor.
# Alleen de kit ophalen en niets aanmaken: FETCH_ONLY=1.
set -uo pipefail

REPO="${REPO:-Theberas04/incidentrapport}"
TAK="${TAK:-main}"
KIT="${KIT_DIR:-/opt/incidentrapport-kit}"
URL="https://github.com/$REPO"

log()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[fout]\033[0m %s\n' "$*" >&2; exit 1; }

haal_kit() {
  local tarball kop
  tarball="$(mktemp -t incidentrapport-kit.XXXXXXXX.tar.gz)"
  TARBALL="$tarball"
  if [ -n "${TOKEN:-${GH_TOKEN:-${GITHUB_TOKEN:-}}}" ]; then
    kop="Authorization: Bearer $TOKEN"
  else
    kop="Accept: application/vnd.github+json"
  fi
  curl -fsSL --retry 3 -H "$kop" \
    "https://codeload.github.com/$REPO/tar.gz/refs/heads/$TAK" -o "$tarball" \
    || die "Kon de kit niet ophalen van $URL (bestaat de repo en is de tak '$TAK' er?)."
  rm -rf "$KIT"
  mkdir -p "$KIT"
  tar xzf "$tarball" -C "$KIT" --strip-components=1 || die "De kit kon niet uitgepakt worden."
  rm -f "$tarball"
}

[ -e "$KIT" ] && {
  [ -f "$KIT/deploy/proxmox/create-incidentrapport-lxc.sh" ] || die "$KIT bestaat al en is niet de Incidentrapport-kit. Verplaats die map of zet KIT_DIR."
  rm -rf "$KIT"
}

log "De kit ophalen van $URL"
haal_kit

for bestand in engine/server.py web/index.html web/favicon.svg deploy/proxmox/create-incidentrapport-lxc.sh deploy/proxmox/provision-incidentrapport.sh; do
  [ -f "$KIT/$bestand" ] || die "De kit is onvolledig: $bestand ontbreekt."
done
log "De kit staat compleet in $KIT"

if [ "${FETCH_ONLY:-0}" = "1" ]; then
  log "FETCH_ONLY=1: de kit is opgehaald en compleet; ik maak niets aan en stop hier."
  exit 0
fi

[ "$(id -u)" -eq 0 ] || die "Draai dit als root op de Proxmox-host."
command -v pct >/dev/null 2>&1 || die "pct niet gevonden: dit is geen Proxmox VE-host."
command -v pveam >/dev/null 2>&1 || die "pveam niet gevonden: dit is geen Proxmox VE-host."

exec bash "$KIT/deploy/proxmox/create-incidentrapport-lxc.sh"
