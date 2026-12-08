# Incidentrapport

**Wat er gebeurd is erin, een zakelijk incidentticket eruit — in het Engels én het Nederlands.**

![Incidentrapport: één melding, twee talen](docs/img/resultaat.png)

Je typt of plakt wat er gebeurd is — zoals je het in een ticket of een appgroep zou zetten, slordig
mag. Meer is het niet. De app maakt daar een nette **Incident Description** van, in het Engels én in het
Nederlands, en leidt zelf af wie waarvoor verantwoordelijk was. Zelfde inhoud, zelfde opbouw, allebei
copy-paste klaar.

- **Eén vak, klaar.** Je hoeft alleen te typen wat er gebeurd is; de rest leidt de app zelf af.
- **Twee talen, één verhaal.** De AI herschrijft alleen wat je aanlevert; er wordt niets bij verzonnen.
- **Zoals een ticket hoort te lezen.** Kop, bullets, tijden (tot op de seconde), en één regel die de
  verantwoordelijke partij expliciet noemt.
- **Bewerken mag.** Elk rapport is na te lopen en aan te passen voordat je het verstuurt.
- **Historie.** Alles blijft bewaard, met de oorspronkelijke melding erbij, doorzoekbaar.
- **Eén beheerder.** De AI-sleutel staat op de server, niet in de browser; alleen de beheerder kan
  rapporten maken, aanpassen en instellingen wijzigen.

## Installeren op Proxmox

Draai dit als root op de Proxmox-host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Theberas04/incidentrapport/main/deploy/proxmox/install.sh)"
```

De installer zoekt zelf een vrije container-id, pakt de juiste Debian-template voor jouw
Proxmox-versie en zet de dienst op poort **8240**. Daarna:

1. Open `http://<ip-van-de-container>:8240`.
2. Maak het beheerdersaccount aan (de eerste account is beheerder).
3. Ga naar **Instellingen** en plak je [OpenRouter](https://openrouter.ai/keys)-sleutel.
4. Klik op **Test verbinding** — daarna kun je rapporten maken.

Alleen kijken wat er zou gebeuren: zet `DROOG=1` vóór de one-liner. Alleen de kit ophalen:
`FETCH_ONLY=1`.

## Zo werkt het

| Scherm | Wat je doet |
|---|---|
| **Nieuw** | Wat er gebeurd is in het vak typen en op *Maak de tekst (EN + NL)* klikken. Productie, datum en verantwoordelijke partij zijn optioneel (onder *Extra gegevens*) en worden anders uit je tekst gehaald. |
| **Resultaat** | Twee kolommen (EN / NL), elk met *Kopiëren* en *.md*. Via *Bewerken* pas je de tekst aan; *Afdrukken / PDF* maakt er een document van. |
| **Historie** | Zoeken op nummer, productie, partij of tekst; een rapport openen om het opnieuw te gebruiken. |
| **Instellingen** | AI-sleutel, model (elk OpenRouter-model), adres van de AI-dienst, standaard brontaal, wachtwoord. |

De AI krijgt een strikte opdracht: alleen feiten uit jouw melding, tijden letterlijk overnemen, geen
schuld toewijzen buiten wat er staat, en per taal exact dezelfde inhoud. Lukt dat niet — geen sleutel,
verkeerd model, dienst plat — dan zegt de app dat gewoon en blijft je melding staan.

### Formaat van de uitvoer

```text
Incident Description

• Voor de UEFA EURO 2028-loting was Engels mix op spoor 1&2 geboekt en Int Sound op 3&4.
• LiveCenter zag dat er geen IS binnenkwam en belde Bangor MCR, die alleen audio op pair één hadden.
• Om 17:05:40 heeft LiveCenter de inkomende Engelse mix gedubbeld naar de IS-pair van CCP.
• Verantwoordelijk: Bangor MCR – leverde alleen audio op pair één, zonder schone IS.
```

## Schermafbeeldingen

| Melding invoeren | Historie |
|---|---|
| ![Formulier](docs/img/nieuw.png) | ![Historie](docs/img/historie.png) |

| Instellingen |
|---|
| ![Instellingen](docs/img/instellingen.png) |

## Opbouw

```text
engine/server.py        HTTP-server, SQLite, AI-koppeling (alleen de standaardbibliotheek)
web/index.html          de hele interface: opmaak, markup en script in één bestand
test/test_server.py     tests met een nagebootste AI-dienst (unittest)
deploy/proxmox/         one-liner, container maken, inrichten, bijwerken, controleren
```

Geen pip, geen node_modules, geen Docker: Python 3 uit Debian is genoeg.

### Zelf draaien

```bash
python3 engine/server.py --poort 8240
```

De database komt in `data/` (of `INCIDENT_DATA=/pad`). Tests:

```bash
python3 test/test_server.py
```

### Bijwerken

```bash
pct exec <id> -- bash /opt/incidentrapport/deploy/proxmox/update-incidentrapport.sh
```

### Controleren

```bash
pct exec <id> -- bash /opt/incidentrapport/deploy/proxmox/check-incidentrapport.sh
```

## Privacy en kosten

De melding en het rapport staan in een SQLite-bestand op je eigen server. Alleen de tekst die je
invoert gaat naar de AI-dienst die je zelf instelt (standaard OpenRouter) — die verwerkt de prompt op
zijn servers en kan daarvoor kosten rekenen. Wil je niets naar buiten sturen, richt de app dan op een
eigen OpenAI-compatibele dienst op je LAN via *Adres van de AI-dienst*.

## Licentie

© Werdens Media. Alle rechten voorbehouden. Gebruik binnen de eigen organisatie; niet herdistribueren
zonder toestemming.