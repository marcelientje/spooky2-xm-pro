#!/usr/bin/env python3
"""Bouw usable.json opnieuw — met de échte parser, binnen dezelfde index als de app.

Waarom: de eerste versie (dec 2026) telde frequenties met een eigen regex. Daardoor
stonden er presets in die de parser níet kan omzetten — vooral de THz-varianten
((DNA)/(C)/(P)/(R)/(SS) met `~1840M632.585`) en een handvol Scalar-presets met
`~5676BC…`. Die verschenen in het zoekresultaat en in de picklist, maar gaven bij
openen een lege frequentiestijst of de THz-melding.

Nu: loop over de namen uit index2.json (dezelfde verzameling die het zoeken en de
boom gebruiken — dus geen spook-vermeldingen erbij), en per preset-bestand
`parse_steps()` draaien. Bruikbaar = minstens één stap én geen THz/optische frequentie.

    /home/pi/.python/s2venv/bin/python build_usable.py [--schrijf]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import xm_routes as X

PRESETS = X.PRESETS_DIR


def index_bestand_per_naam():
    """naam -> pad, precies zoals _index_naam() dat doet."""
    ip = PRESETS / 'index2.json'
    uit = {}
    for x in json.loads(ip.read_text()):
        naam = str(x.get('naam', ''))
        pad = x.get('pad', '')
        if not naam or not pad:
            continue
        uit.setdefault(naam, pad)
        # bestandsnaam is leidend (PresetName binnenin wijkt soms af)
        uit.setdefault(Path(pad).stem, pad)
    return uit


def main(schrijf=False):
    paren = index_bestand_per_naam()
    print(f"{len(paren)} namen in de index")

    bruikbaar, leeg, thz, fout, weg = {}, [], [], [], []
    for naam, pad in paren.items():
        p = PRESETS / pad
        if not p.exists():
            weg.append(naam)
            continue
        try:
            stappen = X.parse_steps(pad)
        except Exception as e:
            fout.append((naam, str(e)[:60]))
            continue
        if not stappen:
            # Geen enkele omzetbare frequentie: óf THz/optisch, óf leeg.
            (thz if X.is_thz_preset(p.read_text(errors='replace')) else leeg).append(naam)
            continue
        # Presets met een mengeling (paar Hz-stappen + THz) zijn wél uitvoerbaar:
        # parse_steps slaat de THz-regels over en de keten draait de Hz-stappen.
        bruikbaar[naam] = len(stappen)

    nieuw = set(bruikbaar)
    try:
        oud = set(json.loads((PRESETS / 'usable.json').read_text()))
    except Exception:
        oud = set()

    eruit = sorted(oud - nieuw)
    erbij = sorted(nieuw - oud)
    print(f"bruikbaar nu: {len(nieuw)}   (was {len(oud)})")
    print(f"leeg/onparseerbaar: {len(leeg)} | THz: {len(thz)} | bestand weg: {len(weg)} | fout: {len(fout)}")
    print(f"valt af: {len(eruit)} | komt erbij: {len(erbij)}")
    if eruit:
        print("  gaat eruit (voorbeelden):")
        for n in eruit[:15]:
            print("   -", n)
    if erbij:
        print("  komt erbij (voorbeelden):")
        for n in erbij[:8]:
            print("   +", n)
    if fout:
        print("  fouten:", fout[:5])

    if schrijf:
        (PRESETS / 'usable.json').write_text(json.dumps(sorted(nieuw), ensure_ascii=False))
        (PRESETS / 'usable_aantal.json').write_text(json.dumps(bruikbaar, ensure_ascii=False))
        # thz.json = alleen presets waar níets van te draaien valt (alle frequenties
        # optisch). Zo is "thz" in de UI precies "kan niet op de XM Pro".
        (PRESETS / 'thz.json').write_text(json.dumps(sorted(set(thz)), ensure_ascii=False))
        print("usable.json + usable_aantal.json + thz.json geschreven")


if __name__ == '__main__':
    main('--schrijf' in sys.argv)
