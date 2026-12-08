#!/usr/bin/env bash
# Controleert Incidentrapport in de container. Draai dit binnen de container.
set -uo pipefail

POORT="${INCIDENT_POORT:-8240}"
APP="/opt/incidentrapport"
DATA_DIR="/var/lib/incidentrapport"
goed=0

toets() { # naam, commando
  if eval "$2" >/dev/null 2>&1; then printf '  \033[1;32mok\033[0m   %s\n' "$1"; else printf '  \033[1;31mnee\033[0m  %s\n' "$1"; goed=1; fi
}

echo "Incidentrapport -- controle"
toets "de app staat in $APP"            "[ -f $APP/engine/server.py ]"
toets "de datamap $DATA_DIR bestaat"    "[ -d $DATA_DIR ]"
toets "de dienst draait"                "systemctl is-active --quiet incidentrapport"
toets "de poort $POORT antwoordt"       "curl -fsS http://127.0.0.1:$POORT/health"
toets "de pagina wordt geserveerd"      "curl -fsS http://127.0.0.1:$POORT/ | grep -q Incidentrapport"
toets "de git-herkomst staat goed"      "git -C $APP rev-parse --abbrev-ref HEAD"

echo
echo "Versie op schijf : $(cat $APP/version.txt 2>/dev/null || echo '?')"
DB="$DATA_DIR/incidentrapport.db"
echo "AI-sleutel       : $(python3 -c "import sqlite3,sys;print('ingesteld' if sqlite3.connect('$DB').execute(\"SELECT waarde FROM instellingen WHERE sleutel='ai_sleutel'\").fetchone()[0] else 'nog niet ingesteld')" 2>/dev/null || echo '?')"
echo "Rapporten        : $(python3 -c "import sqlite3;print(sqlite3.connect('$DB').execute('SELECT COUNT(*) FROM rapporten').fetchone()[0])" 2>/dev/null || echo '?')"
echo "Laatste regels van de dienst:"
journalctl -u incidentrapport -n 5 --no-pager 2>/dev/null | sed 's/^/  /'
exit $goed