#!/usr/bin/env python3
"""Bouwt een index van alle Spooky2-presets: categorie (uit Base_Preset),
naam, aantal frequenties en totale duur. Resultaat: presets/index.json
"""
import glob
import json
import os
import re

BASE = '/home/pi/.python/spooky2/presets'
OUT = os.path.join(BASE, 'index2.json')

RE_NAAM = re.compile(r'"PresetName=([^"]*)"')
RE_BASE = re.compile(r'"Base_Preset=([^"]*)"')
RE_FREQ = re.compile(r'"Loaded_Frequencies=([^"]*)"')
RE_PATH = re.compile(r'Path:\s*C:\\Spooky2\\Preset Collections\\([^\\\r\n"]+)')
RE_L1 = re.compile(r':List1\s*=\s*"([^"]*)"')
RE_L4 = re.compile(r':List4\s*=\s*"([^"]*)"')


def tel_freqs(txt):
    """Aantal frequenties en totale duur in seconden, voor beide formaten."""
    n = 0
    sec = 0.0
    for blok in RE_FREQ.findall(txt):
        for item in blok.split(','):
            item = item.strip()
            if not item:
                continue
            if item.startswith('`'):
                # `1413BL 6674  -> frequentie in Hz, duur staat niet in het bestand
                if len(item.split()) >= 2:
                    n += 1
                continue
            if '=' not in item:
                continue
            freq, dwell = item.rsplit('=', 1)
            try:
                d = float(dwell)
            except ValueError:
                d = 0.0
            # 1.5f0c0.5 = twee frequenties
            aantal = 2 if 'f0c' in freq else 1
            n += aantal
            sec += d
    l4 = RE_L4.search(txt)
    if l4:
        for chunk in l4.group(1).split(','):
            for part in chunk.split():
                if '=' not in part:
                    continue
                _, dwell = part.rsplit('=', 1)
                try:
                    d = float(dwell)
                except ValueError:
                    d = 0.0
                n += 1
                sec += d
    return n, sec


def categorie_van(txt, naam):
    m = RE_BASE.search(txt)
    if m:
        pad = m.group(1).strip('\\/').replace('/', '\\')
        return pad
    m = RE_PATH.search(txt)
    if m:
        return m.group(1)
    return 'Overig'


def main():
    items = []
    for mapnaam, patroon in (('spooky2', 'PROGRAMS_SPOOKY2/*.txt'),
                              ('dd4', 'PROGRAMS/DD4*.txt'),
                              ('alles', 'SPOOKY2/*.txt')):
        for p in sorted(glob.glob(os.path.join(BASE, patroon))):
            try:
                with open(p, 'r', errors='replace') as fh:
                    txt = fh.read()
            except Exception:
                continue
            m = RE_NAAM.search(txt)
            naam = (m.group(1).strip() if m else os.path.basename(p)[:-4])
            n, sec = tel_freqs(txt)
            items.append({
                'naam': naam or os.path.basename(p)[:-4],
                'pad': os.path.relpath(p, BASE),
                'groep': mapnaam,
                'cat': categorie_van(txt, naam),
                'aantal': n,
                'min': round(sec / 60.0, 1),
            })
        print('%s: %d' % (mapnaam, len(items)), flush=True)
    with open(OUT, 'w') as fh:
        json.dump(items, fh)
    print('geschreven:', OUT, len(items), 'items')


if __name__ == '__main__':
    main()
