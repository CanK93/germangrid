-- Datenmodell für Netzentgelte. Eine Zeile = eine Tatsache.
-- betreiber > netzgebiet > fassung (gültig ab/bis, vorläufig/endgültig) > entgelt und zeitfenster.
-- Anwendungen lesen v_haushalt und v_gewerbe. Gefüllt wird das Modell von model.py aus den Dateien in data/.
-- Neue Preisarten (z. B. ab 2029 nach AgNes) sind neue Zeilen in entgeltart, keine neuen Spalten.

---------------------------------------------------------------- Wer und wo
CREATE TABLE betreiber (
  betreiber_id   TEXT PRIMARY KEY,                    -- Betriebsnummer der BNetzA, bleibt bei Umbenennung gleich
  name           TEXT NOT NULL,                       -- heutiger Name im Register
  nachfolger_id  TEXT REFERENCES betreiber,           -- bei Fusion: wer das Netz übernommen hat
  aktiv_bis      TEXT
);
CREATE TABLE betreiber_name (                         -- andere Namen, unter denen das Blatt oder der Kunde ihn kennt
  betreiber_id   TEXT NOT NULL REFERENCES betreiber,
  name           TEXT NOT NULL,
  quelle         TEXT NOT NULL,                       -- z. B. 'preisblatt', 'umbenennung'
  PRIMARY KEY (betreiber_id, name)
);
CREATE TABLE netzgebiet (                             -- hieran hängen die Preise, nicht am Betreiber
  netzgebiet_id  INTEGER PRIMARY KEY,
  betreiber_id   TEXT NOT NULL REFERENCES betreiber,
  name           TEXT NOT NULL DEFAULT '',            -- leer = das ganze Netz des Betreibers
  bilanzgebiet   TEXT,                                -- EIC-Code, falls bekannt
  bundesland     TEXT,                                -- bestimmt die Feiertage für die HLF
  UNIQUE (betreiber_id, name)
);
CREATE TABLE netzgebiet_ort (                         -- PLZ-Suche. Eine PLZ kann mehrere Netze haben.
  netzgebiet_id  INTEGER NOT NULL REFERENCES netzgebiet,
  plz            TEXT NOT NULL CHECK (length(plz) = 5),
  gemeinde_ags   TEXT NOT NULL CHECK (length(gemeinde_ags) = 8),
  gemeinde       TEXT NOT NULL,                       -- hilft bei der Auswahl, wenn eine PLZ mehrere Netze hat
  anlagen        INTEGER,                             -- so viele Anlagen am Ort hängen laut Register an diesem Netz
  anteil         REAL CHECK (anteil > 0 AND anteil <= 1),  -- deren Anteil an allen Anlagen am Ort
  quelle         TEXT NOT NULL,
  PRIMARY KEY (netzgebiet_id, plz, gemeinde_ags)
);

---------------------------------------------------------------- Woher
CREATE TABLE dokument (
  dokument_id    TEXT PRIMARY KEY,                    -- SHA-256 der Datei: gleiche Datei = gleiches Dokument
  url            TEXT,                                -- leer = von Hand geliefert
  geladen_am     TEXT NOT NULL,
  seiten         INTEGER
);
CREATE TABLE dokument_betreiber (                     -- ein Blatt kann für mehrere Betreiber gelten
  dokument_id    TEXT NOT NULL REFERENCES dokument,
  betreiber_id   TEXT NOT NULL REFERENCES betreiber,
  PRIMARY KEY (dokument_id, betreiber_id)
);

---------------------------------------------------------------- Welcher Stand
CREATE TABLE fassung (                                -- "Preise von Netz X ab 1.1.2027, vorläufig"
  fassung_id     INTEGER PRIMARY KEY,                 -- wird bei jedem build neu vergeben, nicht nach außen geben
  netzgebiet_id  INTEGER NOT NULL REFERENCES netzgebiet,
  thema          TEXT NOT NULL CHECK (thema IN ('entgelte', 'hlf')),   -- HLF kommen oft getrennt und zu anderer Zeit
  gueltig_ab     TEXT NOT NULL,
  gueltig_bis    TEXT NOT NULL,
  stand          TEXT NOT NULL CHECK (stand IN ('vorlaeufig', 'endgueltig', 'unklar')),  -- bei gemischten Blättern zählt das schwächste
  nr             INTEGER NOT NULL DEFAULT 1,          -- hochzählen, wenn ein Betreiber still nachbessert
  erfasst_am     TEXT NOT NULL,
  geprueft       INTEGER NOT NULL CHECK (geprueft IN (0, 1)),
  CHECK (gueltig_ab < gueltig_bis),
  UNIQUE (netzgebiet_id, thema, gueltig_ab, stand, nr)
);
CREATE TABLE fassung_dokument (                       -- manche Betreiber verteilen ihre Preise auf viele PDFs
  fassung_id     INTEGER NOT NULL REFERENCES fassung,
  dokument_id    TEXT NOT NULL REFERENCES dokument,
  PRIMARY KEY (fassung_id, dokument_id)
);

---------------------------------------------------------------- Was es kostet
CREATE TABLE spannungsebene (
  ebene          TEXT PRIMARY KEY,
  name           TEXT NOT NULL,
  rang           INTEGER NOT NULL UNIQUE,             -- 1 = Höchstspannung ... 7 = Niederspannung
  hlf_schwelle   REAL NOT NULL                        -- Erheblichkeitsschwelle für atypische Netznutzung
);
CREATE TABLE entgeltart (                             -- Katalog. Neue Preisarten sind neue Zeilen, keine neuen Spalten.
  art            TEXT PRIMARY KEY,
  name           TEXT NOT NULL,
  system         TEXT NOT NULL,                       -- RLM Jahr, RLM Monat, SLP, § 14a, Speicher ...
  bestandteil    TEXT NOT NULL CHECK (bestandteil IN ('grundpreis', 'leistung', 'arbeit', 'rabatt')),
  einheit        TEXT NOT NULL,                       -- genau eine Einheit je Art
  gueltig_ab     TEXT NOT NULL DEFAULT '2024-01-01',
  gueltig_bis    TEXT NOT NULL DEFAULT '9999-12-31'
);
CREATE TABLE kundengruppe (gruppe TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE entgelt (                                -- der Kern
  fassung_id     INTEGER NOT NULL REFERENCES fassung,
  ebene          TEXT NOT NULL REFERENCES spannungsebene,
  art            TEXT NOT NULL REFERENCES entgeltart,
  gruppe         TEXT NOT NULL DEFAULT 'standard' REFERENCES kundengruppe,
  wert           REAL NOT NULL CHECK (wert >= 0),     -- netto; Rabatte positiv, das Vorzeichen steckt in der Art
  dokument_id    TEXT REFERENCES dokument,            -- Beleg
  seite          INTEGER,
  wortlaut       TEXT,
  PRIMARY KEY (fassung_id, ebene, art, gruppe)        -- ein Preis kann nie doppelt oder widersprüchlich drinstehen
);

---------------------------------------------------------------- Wann es gilt
CREATE TABLE zeitfenster (                            -- § 14a Modul 3 und HLF in einer Form
  zeitfenster_id INTEGER PRIMARY KEY,
  fassung_id     INTEGER NOT NULL REFERENCES fassung,
  ebene          TEXT NOT NULL REFERENCES spannungsebene,
  zweck          TEXT NOT NULL CHECK (zweck IN ('modul3_hoch', 'modul3_niedrig', 'hlf')),
  monate         INTEGER CHECK (monate BETWEEN 1 AND 4095), -- 12 Bit, Januar = 1, Februar = 2, März = 4 ...; leer = Blatt nennt keine Quartale
  von_min        INTEGER NOT NULL CHECK (von_min BETWEEN 0 AND 1425 AND von_min % 15 = 0),
  bis_min        INTEGER NOT NULL CHECK (bis_min BETWEEN 15 AND 1440 AND bis_min % 15 = 0),  -- echtes Ende, exklusiv
  tage           TEXT NOT NULL CHECK (tage IN ('alle', 'werktage')), -- werktage: Mo bis Fr ohne Feiertag, Brückentag, 24.12. bis 1.1.
  dokument_id    TEXT REFERENCES dokument,
  seite          INTEGER,
  CHECK (von_min < bis_min)                           -- über Mitternacht = zwei Zeilen
);
CREATE UNIQUE INDEX zeitfenster_eindeutig ON zeitfenster (fassung_id, ebene, zweck, coalesce(monate, 0), von_min);
CREATE TABLE hlf_abdeckung (                          -- "kein Fenster im Sommer" ist etwas anderes als "wissen wir nicht"
  fassung_id     INTEGER NOT NULL REFERENCES fassung,
  ebene          TEXT NOT NULL REFERENCES spannungsebene,
  saison         TEXT NOT NULL CHECK (saison IN ('fruehling', 'sommer', 'herbst', 'winter')),
  hat_fenster    INTEGER NOT NULL CHECK (hat_fenster IN (0, 1)),
  PRIMARY KEY (fassung_id, ebene, saison)
);

---------------------------------------------------------------- Was bundesweit dazukommt
CREATE TABLE abgabe (                                 -- KWKG, Offshore, besondere Netznutzung, Umsatzsteuer
  abgabe         TEXT NOT NULL,
  gruppe         TEXT NOT NULL,
  gueltig_ab     TEXT NOT NULL,
  gueltig_bis    TEXT NOT NULL,
  wert           REAL NOT NULL,
  einheit        TEXT NOT NULL,
  quelle         TEXT NOT NULL,
  PRIMARY KEY (abgabe, gruppe, gueltig_ab)
);

---------------------------------------------------------------- Fertige Sichten für Anwendungen
CREATE VIEW v_aktuell AS                              -- je Netz, Thema und Zeitraum die beste Fassung
SELECT * FROM (
  SELECT f.*, row_number() OVER (PARTITION BY netzgebiet_id, thema, gueltig_ab
    ORDER BY stand = 'vorlaeufig', erfasst_am DESC, nr DESC) AS platz
  FROM fassung f) WHERE platz = 1;

CREATE VIEW v_haushalt AS                             -- Wärmepumpe, Wallbox, Heimspeicher
SELECT b.betreiber_id, b.name AS betreiber, n.netzgebiet_id, f.gueltig_ab, f.stand, f.geprueft,
  max(CASE art WHEN 'SLP_GP' THEN wert END) AS grundpreis,
  max(CASE art WHEN 'SLP_AP' THEN wert END) AS arbeitspreis,
  max(CASE art WHEN 'M1_RABATT' THEN wert END) AS modul1_rabatt,
  max(CASE art WHEN 'M2_AP' THEN wert END) AS modul2_arbeitspreis,
  max(CASE art WHEN 'M3_ST' THEN wert END) AS modul3_standard,
  max(CASE art WHEN 'M3_HT' THEN wert END) AS modul3_hoch,
  max(CASE art WHEN 'M3_NT' THEN wert END) AS modul3_niedrig
FROM v_aktuell f JOIN netzgebiet n USING (netzgebiet_id) JOIN betreiber b USING (betreiber_id) JOIN entgelt e USING (fassung_id)
WHERE f.thema = 'entgelte' AND e.ebene = 'NS' AND e.gruppe = 'standard'
GROUP BY f.fassung_id;

CREATE VIEW v_gewerbe AS                              -- Kunden mit Leistungsmessung, eine Zeile je Spannungsebene
SELECT b.betreiber_id, b.name AS betreiber, n.netzgebiet_id, f.gueltig_ab, f.stand, f.geprueft, e.ebene,
  max(CASE art WHEN 'JLP_LP_U2500' THEN wert END) AS lp_unter_2500,
  max(CASE art WHEN 'JLP_AP_U2500' THEN wert END) AS ap_unter_2500,
  max(CASE art WHEN 'JLP_LP_AB2500' THEN wert END) AS lp_ab_2500,
  max(CASE art WHEN 'JLP_AP_AB2500' THEN wert END) AS ap_ab_2500,
  max(CASE art WHEN 'MLP_LP' THEN wert END) AS lp_monat,
  max(CASE art WHEN 'MLP_AP' THEN wert END) AS ap_monat
FROM v_aktuell f JOIN netzgebiet n USING (netzgebiet_id) JOIN betreiber b USING (betreiber_id) JOIN entgelt e USING (fassung_id)
WHERE f.thema = 'entgelte' AND e.gruppe = 'standard'
GROUP BY f.fassung_id, e.ebene;
