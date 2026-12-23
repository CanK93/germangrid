"""Postleitzahl -> Netzbetreiber aus dem Marktstammdatenregister (MaStR) der Bundesnetzagentur.

Der Gesamtdatenexport nennt zu jeder Anlage PLZ und Gemeinde und zu jedem Netzanschlusspunkt den Netzbetreiber.
Gezählt werden Anlagen in Betrieb am Niederspannungsnetz. Das ist eine statistische Ableitung, keine amtliche
Zuständigkeit: Gibt es in einer Gemeinde mehrere Betreiber, entscheidet die Adresse.

Export: https://www.marktstammdatenregister.de/MaStR/Datendownload, Lizenz dl-de/by-2-0 (Quelle nennen).
"""
import re
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

FIELDS = ["plz", "ags", "gemeinde", "operator_id", "operator", "anlagen", "anteil", "stand"]
UNITS = {"EinheitenSolar": "EinheitSolar", "EinheitenWind": "EinheitWind", "EinheitenBiomasse": "EinheitBiomasse",
         "EinheitenWasser": "EinheitWasser", "EinheitenVerbrennung": "EinheitVerbrennung",
         "EinheitenStromVerbraucher": "EinheitStromVerbraucher"}
IN_OPERATION, LOW_VOLTAGE = "35", "354"
# Weniger Anlagen sind meist Tippfehler bei PLZ oder Gemeinde.
MIN_COUNT, MIN_SHARE = 3, 0.02
SHARED_NUMBER = "10999999"  # Sammelnummer für Betreiber ohne eigene Betriebsnummer
# Im MaStR fehlende oder veraltete Betriebsnummer -> Nummer im Betreiberregister
ALIASES = {"SNB932685335767": "10000474",  # Stadtwerke Vilsbiburg, im MaStR ohne Betriebsnummer
           "10001568": "10014059"}  # EVU Langenpreising, neue Gesellschaft


def kind(name):
    return re.sub(r"(_\d+)?\.xml$", "", name)


def blocks(raw, element):
    return raw.split(f"<{element}>".encode())[1:]


def value(block, field):
    tag = f"<{field}>".encode()
    start = block.find(tag)
    return block[start + len(tag):block.find(b"<", start + len(tag))].decode("latin-1") if start >= 0 else ""


def read_part(path, name):
    """Eine Datei des Exports auf das Nötige verkürzen; Lokationen als Zahl, weil es Millionen sind."""
    with zipfile.ZipFile(path) as z:
        raw = z.read(name)
    if raw[:2] != b"\xff\xfe":
        raise ValueError(f"{name}: UTF-16 erwartet")
    # Alle gelesenen Felder kommen mit Latin-1 aus, deshalb genügt das untere Byte. Das ist um ein Vielfaches schneller.
    raw = raw[2::2]
    if kind(name) in UNITS:
        found = []
        for b in blocks(raw, UNITS[kind(name)]):
            postcode, location = value(b, "Postleitzahl"), value(b, "LokationMaStRNummer")
            if value(b, "EinheitBetriebsstatus") == IN_OPERATION and re.fullmatch(r"\d{5}", postcode) and location:
                found.append((int(location[3:]), (postcode, value(b, "Gemeindeschluessel"), value(b, "Gemeinde"))))
        return found
    if kind(name) == "Netzanschlusspunkte":
        return [(int(value(b, "LokationMaStRNummer")[3:]), value(b, "LetzteAenderung"), value(b, "NetzbetreiberMaStRNummer"))
                for b in blocks(raw, "Netzanschlusspunkt")
                if value(b, "Spannungsebene") == LOW_VOLTAGE and value(b, "LokationMaStRNummer") and value(b, "NetzbetreiberMaStRNummer")]
    return [(value(b, "MastrNummer"), value(b, "BundesnetzagenturBetriebsnummer").strip(), " ".join(value(b, "Firmenname").replace("&amp;", "&").split()))
            for b in blocks(raw, "Marktakteur") if value(b, "MastrNummer").startswith("SNB")]


def read_export(path, workers=4):
    """-> Zähler {(PLZ, Gemeindeschlüssel, Gemeinde, SNB-Nummer): Anlagen}, Netzbetreiber {SNB-Nummer: (Betriebsnummer, Name)}"""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
    connections, operators, counts = {}, {}, Counter()

    def parts(pool, wanted):
        chosen = [n for n in names if kind(n) in wanted]
        if not chosen:
            raise ValueError(f"Im Export fehlt {', '.join(sorted(wanted))}")
        return pool.map(read_part, [path] * len(chosen), chosen)
    with ProcessPoolExecutor(workers) as pool:
        for part in parts(pool, {"Marktakteure"}):
            operators |= {snb: (number, name) for snb, number, name in part}
        for part in parts(pool, {"Netzanschlusspunkte"}):
            for location, changed, snb in part:  # bei mehreren Anschlüssen zählt der zuletzt geänderte
                if location not in connections or changed > connections[location][0]:
                    connections[location] = changed, snb
        for part in parts(pool, set(UNITS)):
            for location, place in part:
                if location in connections:
                    counts[(*place, connections[location][1])] += 1
    return counts, operators


def assign(counts, operators, register, date=""):
    """Zeilen für data/plz.csv: je PLZ und Gemeinde die Betreiber, häufigster zuerst. date: Stand des Exports."""
    groups, places, names = defaultdict(Counter), defaultdict(Counter), {}
    for (postcode, ags, place, snb), n in counts.items():
        number, name = operators.get(snb, ("", ""))
        oid = ALIASES.get(snb) or ALIASES.get(number, number)
        if oid in ("", SHARED_NUMBER):
            oid = snb
        groups[postcode, ags][oid] += n
        places[ags][place] += n
        names[oid] = register.get(oid, {}).get("name") or name
    rows, weak = [], defaultdict(Counter)
    for (postcode, ags), found in groups.items():
        total = sum(found.values())
        kept = [(oid, n) for oid, n in found.items() if n >= MIN_COUNT and n / total >= MIN_SHARE]
        for oid, n in kept:
            rows.append((postcode, ags, oid, n, total))
        if not kept:
            weak[postcode][ags] = total
    # Innenstädte haben oft nur ein, zwei Anlagen. Lieber diese nutzen als gar keine Auskunft.
    known = {r[0] for r in rows}
    for postcode, by_ags in weak.items():
        if postcode not in known:
            ags = by_ags.most_common(1)[0][0]
            oid, n = groups[postcode, ags].most_common(1)[0]
            rows.append((postcode, ags, oid, n, by_ags[ags]))
    rows.sort(key=lambda r: (r[0], r[1], -r[3], r[2]))
    return [{"plz": p, "ags": a, "gemeinde": places[a].most_common(1)[0][0], "operator_id": oid, "operator": names[oid],
             "anlagen": n, "anteil": round(n / total, 4), "stand": date} for p, a, oid, n, total in rows]
