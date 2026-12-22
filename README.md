# GermanGrid

Stromnetzentgelte der deutschen Verteilnetzbetreiber, ausgelesen aus den offiziell veröffentlichten PDF-Preisblättern.

Die Daten liegen direkt in diesem Repository:

- `data/netzentgelte-JAHR.csv`: Kerntarife, eine Zeile je Betreiber, Netzgebiet und Spannungsebene
- `data/tariffs/JAHR/`: je Preisblatt eine JSON-Datei mit allen Einzelpreisen, Belegseite, Originaltext und Prüfergebnis

Die Spalte `quality` sagt, wie belastbar eine Zeile ist: `auto_checked` hat alle Prüfungen unten bestanden, `review_required` hat offene Auffälligkeiten. Letztere nicht ungeprüft verwenden. Alle Preise sind netto, ohne Umlagen, Konzessionsabgabe und Messung.

## Ablauf

Der Workflow **GermanGrid** läuft täglich. Beschaffung und Auswertung sind getrennt: Sperrt eine Website den Abruf, wird das zuletzt geladene PDF trotzdem ausgewertet. Fällt die KI aus, bleiben die PDFs für den nächsten Lauf liegen.

1. `acquire` ruft bekannte Quellen ab. Tote Links ersetzt es über die offizielle Seite des Betreibers. Bei vorläufigen Preisblättern schaut es nach dem endgültigen.
2. `discover` sucht Preisblätter für Betreiber ohne Quelle (braucht `OPENAI_API_KEY`).
3. `extract` wertet neue PDFs aus (braucht `GEMINI_API_KEY`). Jedes Dokument wird nur einmal bezahlt.
4. `build` erzeugt CSV und SQLite.

Ein Preisblatt braucht etwa fünf bis zehn KI-Aufrufe. Im kostenlosen Gemini-Tarif ist das Tageskontingent nach einigen Dutzend Dokumenten erreicht. Der Lauf hört dann sauber auf und macht am nächsten Tag weiter. Schneller geht es mit bezahltem Gemini-Zugang oder über `Run workflow` mit `provider: openai`.

## Wie Fehler auffallen

- **Vollständigkeit:** Vor dem KI-Aufruf wird jede Preiszahl im PDF-Text gezählt. Was danach fehlt, wird gezielt nachgefordert und sonst als Fehler gemeldet.
- **Keine erfundenen Werte:** Jeder Preis muss auf der angegebenen Seite stehen, sonst wird er verworfen.
- **Rechenprobe bei 2.500 h:** Beide Preisreihen müssen dort dasselbe Entgelt ergeben. Vertauschte Spalten fallen so ohne Referenzwert auf.
- **§ 14a EnWG:** Modul 1 und Modul 2 müssen rechnerisch zum Arbeitspreis passen.
- **Zeitfenster zu Modul 3:** Jede Uhrzeit muss auf der Seite stehen. Fehlt ein Fenster zum Hoch- oder Niedertarif, geht das Blatt in die Prüfung.
- **Widersprüche** zwischen zwei Tabellen eines Preisblatts bleiben leer und werden gemeldet.

Seiten mit Auffälligkeiten liest ein stärkeres Modell noch einmal. Übernommen wird das nur, wenn danach weniger Fehler übrig sind. Einheiten rechnet der Code um, nicht die KI.

`data/reference/rlm_annual.csv` enthält Vergleichswerte aus den Originalen; `status` zeigt die Trefferquote.

## Benutzen

```bash
python -m pip install -e .
python -m germangrid status --year 2027
python -m germangrid serve            # API: http://127.0.0.1:8000/docs
python -m germangrid recheck --year 2027   # nach Regeländerungen neu prüfen, ohne KI
```

Mit Schlüssel (siehe `.env.example`) lassen sich alle Schritte auch lokal ausführen.

### Gesperrte Websites

Einige Betreiber lehnen Abrufe aus Rechenzentren ab. GermanGrid umgeht das nicht. PDF im Browser laden und übernehmen:

```bash
python -m germangrid import-pdf 10010465 2027 preisblatt.pdf --url https://www.e-dis-netz.de/...
python -m germangrid extract --year 2027 --operator 10010465
```

Danach `data/` committen. Oft genügt auch `acquire` vom eigenen Rechner.

## Grenzen

- Gescannte PDFs ohne Text landen immer in `review_required`.
- Die Rechenproben sichern die Kerntarife ab. Bei Messung, Blindstrom und Sonderpreisen ist geprüft, dass die Zahl auf der Seite steht, nicht aber jede Zuordnung.
- Das Betreiberregister der BNetzA ist die Ausgangsliste, keine Garantie für alle aktiven Netzbetreiber.
- Die Original-PDFs liegen nicht im Repository, nur ihre Quelle und Prüfsumme.

## Aufbau

`acquire.py` Beschaffung und Suche · `pages.py` PDF-Text und Zahleninventar · `extract.py` Auswertung · `providers.py` Gemini und OpenAI · `units.py` Zahlen und Einheiten · `core.py` Kerntabelle · `windows.py` Zeitfenster Modul 3 · `validation.py` Prüfungen · `data.py` Dateien und SQLite · `api.py` · `cli.py`

Tests: `python -m unittest discover -s tests -t .`
