# GermanGrid

Python-Plattform zur Sammlung, Extraktion und Versionierung deutscher Stromnetzentgelte aus Originalpreisblättern.

## Start

**Version 0.2** – Gemini als Standardanbieter, OpenAI optional.

Python 3.11+ (getestet mit 3.12). Im Projektordner:

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e .
python -m scripts.prepare_inputs
python -m germangrid bootstrap
python -m germangrid status
python -m germangrid export data/runtime/netzentgelte.csv
python -m germangrid serve
```

API-Dokumentation: http://127.0.0.1:8000/docs

Bootstrap ist wiederholbar und benötigt keine API. Nach dem Download und Bootstrap sind 813 Betreiber (Betriebsnummern aus der VNB-Strom-Tabelle für 2026, BNetzA § 23b EnWG, Stand 17.07.2026), sechs Original-PDFs und 40 manuell aus den beiden Netze-BW-PDFs übertragene Einzelwerte. Die Liste ist eine regulatorische Startgrundgesamtheit, keine bestätigte vollständige Liste aller aktiven deutschen Netzbetreiber. Bayernwerk 2027 ist als Quelle enthalten, der Download war im Arbeitsumfeld mit HTTP 403 gesperrt.

## Gemini kostenlos über GitHub Actions testen

1. Google AI Studio: https://aistudio.google.com/apikey – API-Key erstellen, Free Tier beibehalten.
2. GitHub: https://github.com/CanK93/germangrid/settings/secrets/actions – New repository secret, Name **GEMINI_API_KEY**, Wert = API-Key.
3. https://github.com/CanK93/germangrid/actions – Workflow **GermanGrid** öffnen, **Run workflow** wählen und `gemini-3.8-flash` starten.

Der manuelle Lauf lädt genau das ausgewählte echte Preisblatt (Netze BW 2027), extrahiert es mit Gemini, speichert das Ergebnis in SQLite, exportiert CSV und prüft unabhängig zwei bekannte RLM-Referenzwerte. Der Workflow ist fehlgeschlagen, falls keine Extraktion vorliegt, die Referenzabweichung zu groß ist oder fachliche Prüfungen nicht bestanden werden. Das Laufartefakt `germangrid-gemini-result` enthält report.json, CSV und die SQLite-Datenbank. CI bei Push/PR arbeitet ohne Schlüssel und ohne API-Kosten. Keine automatische Massenverarbeitung.

## Automatisierte Beschaffung und KI-Extraktion

```bash
# Linux/macOS:
export GEMINI_API_KEY="..."
# Windows PowerShell: $env:GEMINI_API_KEY="..."
python -m germangrid collect --year 2027 --operator 10000843 --provider gemini --known-only
python -m germangrid jobs
python -m germangrid export data/runtime/netzentgelte.csv
```

Der Gemini-Adapter verwendet die native PDF-Eingabe und ein verbindliches JSON-Schema der Gemini Developer API. Google-Websuche ist im kostenlosen API-Tarif nicht verfügbar. Für Recherche darf optional `OPENAI_API_KEY` gesetzt werden. Mit `--known-only` verarbeitet GermanGrid ausschließlich bekannte Quellen, ohne KI-Websuche. Mit `--provider openai` kann der bisherige Adapter genutzt werden. Die Modelle sind über Umgebungsvariablen konfigurierbar.

Neue Quellen lassen sich mit `add-source <Betriebsnummer> <Jahr> <PDF-URL>` eintragen. Das Betreiberregister kann über `import-register <XLSX>` aktualisiert werden. Für bekanntes Material kann `fetch --year 2027` ohne KI-Schlüssel eingesetzt werden. Original-PDFs und XLSX werden auf Abruf von offiziellen Quellen heruntergeladen; sie werden nicht im öffentlichen Repository gespeichert.

Die KI-Adapter und lokale Verarbeitung sind mit Mock-API und echten Originaldokumenten getestet. Der Live-Gemini-Aufruf wartet auf ein API-Secret.

## Design

- `germangrid/ai.py`: OpenAI-Webrecherche und PDF-Eingabe mit JSON-Schema.
- `germangrid/gemini.py`: Gemini-PDF-Eingabe mit JSON-Schema.
- `germangrid/pipeline.py`: Download, Archivierung, Extraktion, Prüfschleife.
- `germangrid/models.py`: Tarifkategorien, Gültigkeit, Szenario, Preisbestandteile und Belegseiten.
- `germangrid/validation.py`: Gültigkeitsjahr, Betreiber, Quellenwerte, Dubletten, Einheiten, RLM-Tarifübergang.
- `germangrid/storage.py`: SQLite-Datenbank, unveränderliche PDF-Hashes, Extraktionshistorie und CSV.
- `germangrid/api.py`: Lese-API mit OpenAPI.
- `data/bootstrap/`: Quellliste und lokale, heruntergeladene Originalquellen.
- `data/runtime/`: lokal erzeugte Datenbank, Dokumentenarchiv und Export.

SQLite ermöglicht den sofortigen Start ohne Server. PostgreSQL ist später möglich, sobald mehrere Worker oder Nutzer parallel schreiben müssen. Sämtliche Daten bleiben auswertbar über CSV und API.

## Datenqualität und Grenzen

`reference_partial`: manuell übertragene RLM-Jahresleistungspreise als Startreferenz. `auto_checked`: automatisierte Plausibilitätsprüfungen bestanden, keine Garantie vollständiger oder fachlich verifizierter Extraktion. `review_required`: offene Abweichungen. Der Export enthält alle Status und Szenarien ausdrücklich gekennzeichnet. Bei Aktualisierungen bleiben alte Dokumentversionen erhalten; Abnehmer müssen die korrekte Version und das tatsächlich geltende Szenario auswählen. Sonderregeln und Zeitfenster werden zunächst textuell erfasst, die vollständige strukturierte Zeitfenstermodellierung steht aus. Die aktuelle Version enthält keinen flächendeckenden Tarifdatensatz und noch keine Berechnungsengine.

## Quellen

- BNetzA, Netzentgelttransparenz: https://www.bundesnetzagentur.de/NET/start.html (XLSX: https://www.netzentgelttransparenz.de/990270)
- Netze BW, Stuttgart Netze, Stromnetz Berlin und Bayernwerk: Original-URLs in `germangrid/bootstrap.py` und `data/bootstrap/sources.csv`.
- Gemini API: https://ai.google.dev/gemini-api/docs/document-processing
- OpenAI File Inputs: https://developers.openai.com/api/docs/guides/file-inputs
- OpenAI Structured Outputs: https://developers.openai.com/api/docs/guides/structured-outputs
- OpenAI Web Search: https://developers.openai.com/api/docs/guides/tools-web-search

## Test

```bash
python -m unittest discover -s tests -v
```

### Vorübergehende Gemini-Fehler

Bei HTTP 429/500/502/503/504 wartet die Pipeline und wiederholt den Aufruf; bei weiterem Ausfall wechselt sie zwischen den drei bekannten Free-Tier-Modellen. Das tatsächlich erfolgreiche Modell und alle API-Versuche werden erfasst. Andere HTTP-Fehler werden ohne automatischen Modellwechsel gemeldet. Ein Push mit Commit-Marker `[gemini-live]` auf main kann genauso wie ein manueller Workflow-Start einen einzelnen Live-Test auslösen. Normale Pushes und Pull Requests führen ausschließlich Offline-Tests aus.

### Pilot: 13 Netzbetreiber, Tarifjahr 2027

Der Workflow **GermanGrid pilot** verarbeitet die 13 direkt geprüften Originalpreisblätter
in `data/pilot/sources.csv` ausschließlich mit Gemini 3.5 Flash-Lite.
Je Dokument sind vier unabhängig am Original erfasste RLM-Referenzpreise
(Mittelspannung, netto, unter/ab 2.500 h, Leistungs- und Arbeitspreis)
sowie PDF-Seiten und SHA-256 hinterlegt. Die Referenzen gehen nicht in den Modellprompt.
Sechs lokal nicht abrufbare Kandidaten stehen separat in
`data/pilot/unavailable_sources.csv`.

Start über Actions > GermanGrid pilot > Run workflow oder Commit-Marker
`[gemini-pilot]`. Erfordert das Repository-Secret `GEMINI_API_KEY`.
Ergebnisse: `report.json`, `summary.csv`, `netzentgelte.csv`, SQLite und archivierte PDFs
im Actions-Artifact. Teilresultate bleiben auch bei fehlgeschlagenen Prüfungen erhalten.
Vier Referenzpreise je Dokument prüfen eine Stichprobe, nicht alle extrahierten Komponenten.
Vorläufige und endgültige Netzentgelte sind getrennt gekennzeichnet.
