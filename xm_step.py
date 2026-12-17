"""Zet één stap op de XM Pro vanuit een LOS proces.

Wordt door xm_routes.py als subprocess gestart, omdat de kast writes vanuit het
langlopende Flask-proces wel met 'ok' beantwoordt maar het display niet bijwerkt.
Vanuit een vers proces werkt exact dezelfde reeks wel (bewezen op de kast).

Bewezen volgorde (17-12-2026):
  1. openen + unlock
  2. (bij de start) vendor-opstartreeks
  3. :n00 leeg  -> naam wissen (reset van de programma-teller)
  4. :n00<naam> -> naam op het scherm
  5. :w680      -> teller stilzetten
  6. unlock OPNIEUW (de naam-write gooit de unlock weg)
  7. frequentie, amplitude, output
  8. na een paar seconden de frequentie/amp/output nog eens, want de kast zet
     bij de stapgrens de uitgang op nul en dat kan net na onze eerste write
     gebeuren.

Gebruik:  python xm_step.py '{"port": "...", "f": 528, "label": "...", "amp": 0.5, "wave": "square"}'
"""
import json
import sys
import time

sys.path.insert(0, '/home/pi/.python/spooky2')
from xmpro2 import GenXPro


def main():
    cfg = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    port = cfg.get('port') or '/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0'
    f = float(cfg.get('f') or 0)
    amp = float(cfg.get('amp') or 0.5)
    label = (cfg.get('label') or '')[:60]
    wave = cfg.get('wave')
    setup = bool(cfg.get('setup'))
    herhaal = float(cfg.get('herhaal_na', 3.0))

    g = None
    try:
        g = GenXPro(port)
        ok, _info = g.authenticate()
        if not ok:
            print(json.dumps({'ok': False, 'fout': 'unlock mislukt'}))
            return 1
        if setup:
            g.setup_like_vendor()
        # Naam ALTIJD eerst wissen en dan opnieuw zetten: zonder die reset start
        # de kast zijn programma-teller niet opnieuw en negeert hij de
        # frequentie-write (display blijft 00000000,00000). Bewezen 17-12-2026.
        g.send(':n00', 1.0)
        time.sleep(0.3)
        if label:
            g.program_name(label)
            time.sleep(0.3)
        g.send(':w680', 0.8)
        time.sleep(0.2)
        # De naam-write gooit de unlock weg: zonder deze tweede :r98/:w99 komt de
        # frequentie-write niet door (ack 'ok', display blijft nul). Bewezen 17-12.
        g.authenticate()
        time.sleep(0.2)
        if wave:
            g.set_waveform(wave, 1)
        rf = g.set_freq(f, 1)
        ra = g.set_amp(amp, 1)
        ro = g.output(True, 0)

        # tweede ronde: de kast zet bij de stapgrens de uitgang op nul, soms net
        # na onze eerste write. Daarom dezelfde waarden nog eens, iets later.
        r2 = ''
        if herhaal > 0:
            time.sleep(herhaal)
            g.send(':w680', 0.8)
            g.authenticate()
            r2 = g.set_freq(f, 1)
            g.set_amp(amp, 1)
            g.output(True, 0)

        print(json.dumps({'ok': True, 'f': f, 'freq': rf, 'amp': ra, 'out': ro,
                          'herhaling': r2}))
        return 0
    except Exception as e:
        print(json.dumps({'ok': False, 'fout': str(e)}))
        return 1
    finally:
        try:
            if g is not None:
                g.close()
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(main())
