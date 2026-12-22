"""XM Pro-aansturing voor de Spooky2-interface (:5013).

Protocol (bewezen op de kast, zie references/xm-hardware-protocol.md):
kleine letters, CRLF, GEEN '='.  Eerst unlocken met :r98<nonce>, en :w99<antwort>,
daarna  :w23<centiHz>,000,  (frequentie),  :w25<millivolt>  (amplitude).
Een 'ok' alleen is geen bewijs; het display van de kast moet meeveranderen.

Registers: 20 output (beide kanalen), 21/22 golfvorm, 23/24 frequentie (centiHz),
25/26 amplitude (millivolt, p-p), 27/28 offset, 29/30 duty, 31 fase.
"""
import glob
import json
import os
import re
import sys
import time
import threading
from pathlib import Path

from flask import Blueprint, request, jsonify

sys.path.insert(0, '/home/pi/.python/spooky2')
from xmpro2 import GenXPro

xm_bp = Blueprint('xm', __name__)

PRESETS_DIR = Path('/home/pi/.python/spooky2/presets')
# Alleen de CH340 van de XM Pro (VID:PID 1a86:7523). Nooit de RFXCOM
# (0403:6001 op ttyUSB0), nooit de GPS (ttyACM0): een open van die poort
# trekt DTR laag en reset de RFXtrx, waardoor de 433-sensoren stilvallen.
def spooky_ports():
    paden = ['/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0']
    for t in sorted(glob.glob('/sys/class/tty/ttyUSB*')):
        usb = os.path.dirname(os.path.dirname(os.path.realpath(os.path.join(t, 'device'))))
        try:
            vid = open(os.path.join(usb, 'idVendor')).read().strip()
            pid = open(os.path.join(usb, 'idProduct')).read().strip()
        except Exception:
            continue
        if (vid, pid) == ('1a86', '7523'):
            paden.append('/dev/' + os.path.basename(t))
    uit = []
    for pad in paden:
        if pad not in uit:
            uit.append(pad)
    return uit


CANDIDATES = []   # wordt bij elk open bepaald door spooky_ports()
WAVES = {'sine': 100, 'square': 101, 'sawtooth': 102, 'triangle': 103}

_dev = None
_dev_port = None
_dev_lock = threading.Lock()
_run_lock = threading.Lock()
_run = {'active': False, 'name': None, 'steps': [], 'idx': -1, 'started': None,
        'finished': None, 'stop': False, 'freq': None, 'amp': None, 'error': None,
        'run_id': 0}

# actuele toestand van de kast (laatste geslaagde writes) — altijd zichtbaar in de UI
_state = {'program': None, 'freq': None, 'amp': None, 'wave': None, 'out': False,
          'updated': None}


# ---------- apparaat ----------

def open_device(force=False):
    """Open de XM Pro (CH340). Probet elk kandidaat-pad met ':v' -> 'ok'."""
    global _dev, _dev_port
    with _dev_lock:
        if _dev is not None and not force:
            return _dev
        if _dev is not None:
            try:
                _dev.close()
            except Exception:
                pass
            _dev = None
        for p in spooky_ports():
            if not os.path.exists(p):
                continue          # by-id-link kan dood zijn na re-enumeratie
            try:
                d = GenXPro(port=p)
            except Exception:
                continue
            try:
                if 'ok' in d.send(':v', 0.8).lower():
                    # unlock is verplicht: zonder :r98/:w99 blijven
                    # freq/amp/golfvorm op 'err' staan
                    ok, info = d.authenticate()
                    if not ok:
                        try: d.close()
                        except Exception: pass
                        continue
                    _dev = d
                    _dev_port = p
                    return d
            except Exception:
                pass
            try:
                d.close()
            except Exception:
                pass
        return None


def close_device():
    global _dev, _dev_port
    with _dev_lock:
        if _dev is not None:
            try:
                _dev.close()
            except Exception:
                pass
            _dev = None
            _dev_port = None


def _safe_output_off():
    d = _dev
    if d is None:
        return
    try:
        d.output(False, 0)
        d.output(False, 1)
        d.set_amp(0.0, 1)
        d.set_amp(0.0, 2)
    except Exception:
        pass


# ---------- presets ----------

THZ_PAT = re.compile(r'~[0-9]+M[0-9]')


_THZ_SET = None


def thz_namen():
    global _THZ_SET
    if _THZ_SET is None:
        try:
            _THZ_SET = set(json.loads((PRESETS_DIR / 'thz.json').read_text()))
        except Exception:
            _THZ_SET = set()
    return _THZ_SET


_USABLE = None


def bruikbaar_namen():
    """Presets waar minstens één frequentie in zit die de XM Pro kan uitzenden
    (Hz-bereik). THz/optische en lege presets vallen hier buiten."""
    global _USABLE
    if _USABLE is None:
        try:
            _USABLE = set(json.loads((PRESETS_DIR / 'usable.json').read_text()))
        except Exception:
            _USABLE = set()
    return _USABLE or None      # bestand ontbreekt (verse kloon): dan niet filteren


def is_thz_preset(txt):
    """DNA/peptide-presets van JW staan in het THz-bereik (~1840M632.585):
    optische frequenties die een XM Pro niet kan uitzenden."""
    return bool(THZ_PAT.search(txt or ''))


def parse_steps(path, met_naam=False):
    """Lees een preset en geef [(f1, f2|None, dwell_sec|None), ...] terug.

    dwell None = staat niet in het bestand (DNA/peptide-presets); de keten
    gebruikt dan de standaard-dwell uit de interface.

    Twee formaten:
      - s2-formaat:  :List4 = "f=dwell ..."  (komma = stap-einde)
      - Spooky2:     "Loaded_Frequencies=f=dwell,f=dwell"  (per programma één regel)
    """
    p = Path(path)
    if not p.is_absolute():
        p = PRESETS_DIR / path
    txt = p.read_text(errors='replace')
    steps = []

    def _dwell(s):
        # '15080 W1 G0 A20 O0' -> 15080 (per-stap opties staan achter de dwell)
        s = (s or '').strip()
        if not s:
            return None
        s = s.split()[0]
        try:
            return float(s)
        except ValueError:
            return None

    def _freq(part):
        """'528' -> (528,None); '1.5f0c0.5' -> (1.5,0.5); '7-12' -> (7,12)

        Prefixen: 'M232.12' (molecuul/mineraal) en '~8597M204.3' (octaaf) —
        die worden gestript; het getal is de frequentie.
        """
        part = part.strip().lstrip('~')
        if part[:1] == 'M' and len(part) > 1 and (part[1].isdigit() or part[1] in '.f'):
            part = part[1:]
        if 'f0c' in part:
            a, b = part.split('f0c', 1)
            try:
                return float(a), float(b)
            except ValueError:
                pass          # '1566368.31-1567151.69f0c37240' -> bereik, hieronder
        # '7-12' -> (7,12); '114850-125150c10000f0' -> (114850,125150);
        # '1566368.31-1567151.69f0c37240' -> idem. Alles ná het getal (c…/f…)
        # zijn sweep-parameters, geen frequentie.
        m = re.match(r'^([0-9.]+)(?:-([0-9.]+))?', part)
        if not m:
            return None
        try:
            a = float(m.group(1))
            b = float(m.group(2)) if m.group(2) else None
        except ValueError:
            return None
        return a, b

    # --- s2-formaat ---
    m = re.search(r':List4\s*=\s*"([^"]*)"', txt)
    if m:
        for chunk in m.group(1).split(','):
            for part in chunk.split():
                if '=' not in part:
                    continue
                freq, dwell = part.rsplit('=', 1)
                dw = _dwell(dwell)
                fr = _freq(freq)
                if dw is None or fr is None:
                    continue
                stap = (fr[0], fr[1], dw)
                steps.append(stap + (None,) if met_naam else stap)
        return steps

    # --- Spooky2-formaat: per programma een eigen regel ---
    #   "Loaded_Programs=<naam> "                 naam van het sub-programma
    #   "Loaded_Frequencies=364.56=332,393=332"  freq=dwell
    #   "Loaded_Frequencies=`1413BL 6674,..."    <programmacode> <centiHz>
    # De regels staan per programma in blokken: eerst alle Loaded_Frequencies,
    # daarna alle Loaded_Programs in dezelfde volgorde. Dus per groep paren.
    regels = [r.strip() for r in txt.splitlines()]
    i = 0
    while i < len(regels):
        if not regels[i].startswith('"Loaded_Frequencies='):
            i += 1
            continue
        freq_regels = []
        while i < len(regels) and regels[i].startswith('"Loaded_Frequencies='):
            freq_regels.append(regels[i])
            i += 1
        namen = []
        while i < len(regels) and regels[i].startswith('"Loaded_Programs='):
            namen.append(regels[i].split('=', 1)[1].strip().strip('"').strip() or None)
            i += 1
        for k, rl in enumerate(freq_regels):
            naam = namen[k] if k < len(namen) else None
            m2 = re.match(r'"Loaded_Frequencies=([^"]*)"?', rl)
            blok = m2.group(1) if m2 else ''
            for item in blok.split(','):
                item = item.strip()
                if not item:
                    continue
                if item.startswith('`'):
                    # `8365BL 827,        -> code, spatie, centiHz
                    # `8464BLR53042,      -> code+modus aan elkaar, centiHz
                    # dwell staat niet in het bestand
                    delen = item.split()
                    getal = None
                    if len(delen) >= 2:
                        getal = delen[-1]
                    else:
                        m4 = re.match(r'`\d+[A-Za-z]+(\d+)$', item)
                        if m4:
                            getal = m4.group(1)
                    if not getal:
                        continue
                    try:
                        stap = (float(getal) / 100.0, None, None)
                    except ValueError:
                        continue
                    steps.append(stap + (naam,) if met_naam else stap)
                    continue
                if THZ_PAT.match(item):
                    continue          # THz/optisch: XM Pro kan dit niet uitzenden
                if item.startswith('~'):
                    # ~6891BC97498        -> code + B + C/L/R + centiHz  (974,98 Hz)
                    # ~5676BC8538298=600  -> zelfde vorm, maar mét dwell erachter
                    kern, _, dw_txt = item.partition('=')
                    m3 = re.match(r'~\d+B[CLR]*(\d+)$', kern)
                    if not m3:
                        continue
                    dw = _dwell(dw_txt) if dw_txt else None
                    try:
                        stap = (float(m3.group(1)) / 100.0, None, dw)
                    except ValueError:
                        continue
                    steps.append(stap + (naam,) if met_naam else stap)
                    continue
                if '=' not in item:
                    continue
                freq, dwell = item.rsplit('=', 1)
                dw = _dwell(dwell)
                fr = _freq(freq)
                if dw is None or fr is None:
                    continue
                if not fr[0] or fr[0] <= 0:
                    continue          # '0=4' is een afsluiter, geen frequentie
                stap = (fr[0], fr[1], dw)
                steps.append(stap + (naam,) if met_naam else stap)
    return steps



# ---------- sweep-instellingen (fijnere stappen) ----------
# Vroeger werd een sweep hard op max. 60 punten gekapt, waardoor een spectrum-
# sweep van 27 kHz in sprongen van ~457 Hz liep. Nu bepaalt de stapgrootte het
# aantal punten, met een bovengrens en een minimum-duur per punt. De waarden
# staan in sweep.json naast de app, zodat ze zonder herstart aan te passen zijn:
#   {"stap_hz": 50, "max_punten": 2000, "min_dwell_s": 2.0}

SWEEP_STANDAARD = {'stap_hz': 50.0, 'max_punten': 2000, 'min_dwell_s': 2.0}
_SWEEP_PAD = Path(__file__).with_name('sweep.json')


def sweep_instellingen():
    """Lees sweep.json (of gebruik de standaard); ongeldige waarden negeren."""
    cfg = dict(SWEEP_STANDAARD)
    try:
        ruw = json.loads(_SWEEP_PAD.read_text())
        for k in cfg:
            if k in ruw:
                w = float(ruw[k])
                if w > 0:
                    cfg[k] = w
    except Exception:
        pass
    return cfg


def sweep_punten(f1, f2, dwell_s, cfg=None):
    """Hoeveel tussenpunten voor een sweep van f1 naar f2 in dwell_s seconden."""
    cfg = cfg or sweep_instellingen()
    span = abs(float(f2) - float(f1))
    stap = max(0.01, float(cfg['stap_hz']))
    n = int(round(span / stap)) + 1
    n = max(2, n)
    n = min(n, int(cfg['max_punten']))
    n = min(n, max(2, int(float(dwell_s) / float(cfg['min_dwell_s']))))
    return max(2, n)

# ---------- keten-worker ----------

def _xlog(txt):
    """Kleine diagnosticus: schrijft naar /tmp/xm_steps.log (max 400 regels)."""
    try:
        with open('/tmp/xm_steps.log', 'a') as f:
            f.write('%s %s\n' % (time.strftime('%H:%M:%S'), txt))
    except Exception:
        pass


def _ensure_unlock(d):
    """Controleer of de kast schrijfacties accepteert; unlock opnieuw als het moet.

    ':w230,000,' zet CH1 op 0 Hz (onschadelijk) en antwoordt 'ok' als de unlock
    geldig is. Zo niet -> opnieuw :r98/:w99 en nog eens proberen.
    """
    try:
        r = d.send(':w230,000,', 1.0)
    except Exception:
        return False
    if 'ok' in str(r).lower():
        return True
    try:
        ok, _info = d.authenticate()
    except Exception:
        return False
    if not ok:
        return False
    try:
        r = d.send(':w230,000,', 1.0)
    except Exception:
        return False
    return 'ok' in str(r).lower()


def _set_freq_safe(f, d):
    """Frequentie zetten; bij 'err' opnieuw unlocken en één keer herhalen.

    Nodig omdat een power-cycle van de kast de unlock wist terwijl de
    seriele verbinding blijft bestaan.
    """
    try:
        r = d.set_freq(f, 1)
    except Exception:
        return False
    if 'ok' in str(r).lower():
        return True
    if _ensure_unlock(d):
        try:
            r = d.set_freq(f, 1)
        except Exception:
            return False
    return 'ok' in str(r).lower()


def _set_freq(f, d):
    d.set_freq(f, 1)


def _stap_batch(port, f, label, amp, wave=None, setup=False):
    """Zet één stap op de kast via een LOS proces (xm_step.py).

    Waarom een subprocess: vanuit het langlopende Flask-proces antwoordt de kast
    'ok' op alles, maar verandert het display niet. Exact dezelfde reeks vanuit
    een vers proces werkt wel (herhaald bewezen op de kast, 17-12-2026).
    """
    import json as _json
    import subprocess as _sub
    cfg = {'port': port, 'f': float(f), 'label': str(label or '')[:60],
           'amp': float(amp), 'wave': wave, 'setup': bool(setup)}
    try:
        r = _sub.run([sys.executable, '/home/pi/.python/spooky2/xm_step.py', _json.dumps(cfg)],
                     capture_output=True, text=True, timeout=30)
        uit = (r.stdout or '').strip() or (r.stderr or '').strip()[:120]
        _xlog('stap f=%s -> %s' % (f, uit[:120]))
        return r.returncode == 0 and '"ok": true' in uit
    except Exception as e:
        _xlog('stap f=%s subprocess fout: %s' % (f, e))
        return False


RUNFILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'runs', 'active.json')


def _save_run(steps, name, amp, wave, idx, rid, started):
    """Bewaar de lopende keten op schijf, zodat een herstart van de dienst
    (of van de Pi) de keten kan hervatten in plaats van hem te verliezen."""
    try:
        os.makedirs(os.path.dirname(RUNFILE), exist_ok=True)
        tijd = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(RUNFILE + '.tmp', 'w') as fh:
            json.dump({'run_id': rid, 'name': name, 'amp': amp, 'wave': wave,
                       'idx': idx, 'started': started, 'bewaard': tijd,
                       'steps': [list(x) for x in steps]}, fh)
        os.replace(RUNFILE + '.tmp', RUNFILE)
    except Exception as e:
        _xlog('kon runstate niet bewaren: %s' % e)


def _clear_run():
    try:
        if os.path.exists(RUNFILE):
            os.remove(RUNFILE)
    except Exception:
        pass


def _resume_on_boot():
    """Hervat een keten die door een herstart is afgebroken."""
    if not os.path.exists(RUNFILE):
        return False
    try:
        with open(RUNFILE) as fh:
            st = json.load(fh)
    except Exception:
        return False
    steps = [tuple(x) for x in (st.get('steps') or [])]
    idx = int(st.get('idx') or 0)
    if not steps or idx >= len(steps) - 1:
        _clear_run()
        return False
    with _run_lock:
        if _run['active']:
            return False
        _run.update(active=True, stop=False, error=None, finished=None,
                    name=st.get('name'), steps=steps, idx=idx,
                    started=time.time() - sum(float(x[2] or 0) for x in steps[:idx]),
                    run_id=int(time.time()))
        rid = _run['run_id']
    _xlog('keten HERVAT vanaf stap %d van %d (%s)' % (idx + 1, len(steps), st.get('name')))
    threading.Thread(target=_worker, args=(steps, st.get('name'), st.get('amp'), st.get('wave')),
                     kwargs={'rid': rid, 'start_i': idx}, daemon=True).start()
    return True


def _worker(steps, name, amp, wave, showname=False, rid=None, start_i=0):
    d = open_device()
    if d is None:
        with _run_lock:
            _run.update(active=False, error='XM Pro niet gevonden')
        return
    port = getattr(d, 'port', None)
    try:
        try:
            d.close()
        except Exception:
            pass
        # opstartreeks + eerste stap, in een LOS proces
        eerste_label = steps[start_i][3] if len(steps[start_i]) > 3 and steps[start_i][3] else name
        if not _stap_batch(port, steps[start_i][0], eerste_label, amp, wave, setup=True):
            _xlog('start: eerste stap mislukt')
        _state['program'] = str(name)[:60]

        _state['amp'] = float(amp)
        _state['wave'] = {v: k for k, v in WAVES.items()}.get(wave, 'square')
        _huidig = None
        for i in range(start_i, len(steps)):
            stap = steps[i]
            f1, f2, dw = stap[0], stap[1], stap[2]
            label = stap[3] if len(stap) > 3 else None
            if label and label != _huidig:
                _huidig = label
                _state['label'] = str(label)[:60]
            with _run_lock:
                if _run['stop'] and (_run.get('run_id') == rid):
                    break
                _run['idx'] = i
                _run['freq'] = f1
                _run['step_started'] = time.time()
            _state['freq'] = f1
            _state['out'] = True
            _save_run(steps, name, amp, wave, i, rid, _run.get('started'))

            if f2 is None:
                _stap_batch(port, f1, label or name, amp)
                t0 = time.time()
                while time.time() - t0 < dw:
                    with _run_lock:
                        if _run['stop'] and (_run.get('run_id') == rid):
                            break
                    time.sleep(0.2)
            else:
                # sweep: één sessie openhouden voor de hele stap
                g = None
                try:
                    g = GenXPro(port)
                    g.authenticate()
                    g.program_name(str(label or name)[:60])
                    g.send(':w680', 0.8)
                    g.set_amp(amp, 1)
                    g.output(True, 0)
                    n = sweep_punten(f1, f2, dw)
                    for k in range(n):
                        with _run_lock:
                            if _run['stop']:
                                break
                        f = f1 + (f2 - f1) * k / (n - 1)
                        g.set_freq(f, 1)
                        with _run_lock:
                            _run['freq'] = f
                        time.sleep(dw / n)
                except Exception as e:
                    _xlog('sweep fout: %s' % e)
                finally:
                    try:
                        if g is not None:
                            g.close()
                    except Exception:
                        pass
    except Exception as e:
        with _run_lock:
            _run['error'] = str(e)
    finally:
        # alleen opruimen als er niet al een nieuwe keten is gestart
        with _run_lock:
            eigen = (rid is None) or (_run.get('run_id') == rid)
        if eigen:
            _safe_output_off()
            with _run_lock:
                _run.update(active=False, finished=time.time(), idx=-1, freq=None, step_started=None)
            _clear_run()


# ---------- routes ----------

@xm_bp.route('/api/xm/status')
def xm_status():
    d = open_device()
    out = {'connected': d is not None, 'port': _dev_port}
    with _run_lock:
        out.update(active=_run['active'], name=_run['name'], idx=_run['idx'],
                   steps=len(_run['steps']), started=_run['started'],
                   error=_run['error'], freq=_run['freq'])
        out['now'] = dict(_state)
    # GEEN :v meer sturen tijdens het pollen: dat las de antwoorden van de
    # worker weg (challenge/ack raakten door elkaar -> alles 'err').
    return jsonify(out)


@xm_bp.route('/api/xm/set', methods=['POST'])
def xm_set():
    d = open_device()
    if d is None:
        return jsonify({'error': 'XM Pro niet gevonden (CH340 op ttyUSB2?)'}), 503
    b = request.get_json(silent=True) or {}
    res = {}
    try:
        if b.get('program') is not None:
            naam = str(b['program'])[:60]
            res['program'] = d.program_name(naam)
            _state['program'] = naam
        if b.get('waveform') is not None:
            wname = str(b['waveform']).lower()
            wid = WAVES.get(wname, 100)
            res['waveform'] = d.set_waveform(wid, 1)
            if 'ok' in str(res['waveform']).lower():
                _state['wave'] = wname
        if b.get('freq') is not None:
            res['freq'] = d.set_freq(float(b['freq']), 1)
            if 'ok' not in str(res['freq']).lower() and _ensure_unlock(d):
                res['freq'] = d.set_freq(float(b['freq']), 1)
            if 'ok' in str(res['freq']).lower():
                _state['freq'] = float(b['freq'])
        if b.get('amp') is not None:
            res['amp'] = d.set_amp(float(b['amp']), 1)
            if 'ok' not in str(res['amp']).lower() and _ensure_unlock(d):
                res['amp'] = d.set_amp(float(b['amp']), 1)
            if 'ok' in str(res['amp']).lower():
                _state['amp'] = float(b['amp'])
        if b.get('output') is not None:
            on = bool(b['output'])
            if on and not (float(b.get('amp') or _state.get('amp') or 0) > 0):
                res['warn'] = 'output aan met amplitude 0'
            res['output'] = d.output(on, 0)
            if 'ok' in str(res['output']).lower():
                _state['out'] = on
        _state['updated'] = time.time()
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'ok': True, 'acks': res, 'now': dict(_state)})


@xm_bp.route('/api/xm/run', methods=['POST'])
def xm_run():
    b = request.get_json(silent=True) or {}
    preset = b.get('preset')
    chain = b.get('chain')
    amp = float(b.get('amp') or 0.5)
    wave = WAVES.get(str(b.get('waveform') or 'square').lower(), 101)
    paths = []
    if chain:
        # natuurlijke volgorde: 'Deep Detox v4.0' eerst, dan 2, 3, ... 11
        # (gewone sortering zet '10.' en '11.' vooraan -> die beginnen op 63 Hz)
        def _volgorde(pp):
            m = re.search(r'\b(\d+)\.', pp.stem)
            return (int(m.group(1)) if m else 1, pp.stem)
        paths = sorted(PRESETS_DIR.glob('PROGRAMS/%s *.txt' % chain), key=_volgorde)
    elif preset:
        # preset mag een pad zijn of alleen een naam (zoals de browser hem toont)
        p = Path(str(preset))
        if not p.is_absolute() and not (PRESETS_DIR / p).exists():
            x = _index_naam().get(str(preset).lower())
            if x:
                p = PRESETS_DIR / x['pad']
        paths = [p]
    dw_std = float(b.get('dwell') or 60)
    dw_std = max(1.0, min(3600.0, dw_std))
    steps, names, onbekend = [], [], 0
    for pth in paths:
        st = parse_steps(pth, met_naam=True)
        if st:
            bestand = Path(str(pth)).stem
            for (f1_, f2_, sec_, lbl_) in st:
                if not sec_:            # dwell staat niet in de preset
                    sec_ = dw_std
                    onbekend += 1
                steps.append((f1_, f2_, sec_, lbl_ or bestand))
            names.append(bestand)
    if not steps:
        thz = False
        for pth in paths:
            try:
                thz = thz or is_thz_preset(Path(str(pth)).read_text(errors='replace'))
            except Exception:
                pass
        if thz:
            return jsonify({'error': 'Deze preset werkt in het THz-bereik (optisch, voor laser/plasma); '
                                     'de XM Pro kan dat niet uitzenden.'}), 400
        return jsonify({'error': 'Deze preset bevat geen frequenties die ik kan lezen '
                                 '(leeg shell-preset of onbekend formaat): %s' % (preset or chain)}), 400
    with _run_lock:
        if _run['active']:
            return jsonify({'error': 'er loopt al een keten'}), 409
        try:
            rid = int(_run.get('run_id') or 0) + 1
        except (TypeError, ValueError):
            rid = int(time.time())
        _run.update(active=True, name=(chain or Path(str(preset)).stem) + ' (%d prog, %d stappen)' % (len(names), len(steps)),
                    steps=steps, idx=-1, started=time.time(), finished=None, stop=False,
                    error=None, freq=None, amp=amp, run_id=rid)
    showname = bool(b.get('showname'))
    threading.Thread(target=_worker, args=(steps, chain or preset, amp, wave, showname, rid), daemon=True).start()
    total = sum(s[2] for s in steps)
    return jsonify({'ok': True, 'stappen': len(steps), 'programmas': len(names),
                    'totaal_min': round(total / 60, 1), 'dwell': dw_std,
                    'dwell_onbekend': onbekend})


@xm_bp.route('/api/xm/stop', methods=['POST'])
def xm_stop():
    with _run_lock:
        _run['stop'] = True
    _safe_output_off()
    return jsonify({'ok': True})


@xm_bp.route('/api/xm/live')
def xm_live():
    with _run_lock:
        st = dict(_run)
    nu = time.time()
    total = sum(s[2] for s in st['steps']) if st['steps'] else 0
    idx = st['idx']
    klaar = sum(s[2] for s in st['steps'][:max(0, idx)]) if st['steps'] else 0

    # tijd binnen de huidige stap meetellen, anders loopt de klok alleen per stap
    in_stap = 0.0
    if st.get('active') and st.get('step_started') and 0 <= idx < len(st['steps']):
        in_stap = max(0.0, nu - st['step_started'])
        in_stap = min(in_stap, st['steps'][idx][2])
    st['total_s'] = total
    st['done_s'] = klaar + in_stap
    st['left_s'] = max(0.0, total - st['done_s'])
    st['eta'] = (nu + st['left_s']) if st.get('active') else None

    stap = None
    if st['steps'] and 0 <= idx < len(st['steps']):
        z = st['steps'][idx]
        label = z[3] if len(z) > 3 else None
        sub_left = 0.0
        sub_steps = 0
        j = idx
        while j < len(st['steps']):
            zz = st['steps'][j]
            if (zz[3] if len(zz) > 3 else None) != label:
                break
            sub_left += zz[2]
            sub_steps += 1
            j += 1
        stap = {'nr': idx + 1, 'van': len(st['steps']),
                'f': z[0], 'f2': z[1], 'sec': z[2], 'label': label,
                'verstreken_s': in_stap,
                'step_left_s': max(0.0, z[2] - in_stap),
                'sub_left_s': max(0.0, sub_left - in_stap),
                'sub_steps': sub_steps}
    st['stap'] = stap
    st.pop('steps', None)
    return jsonify(st)

# ---------- preset-browser ----------

@xm_bp.route('/api/presets/tree')
def presets_tree():
    """De echte Spooky2-boom: categorie -> submappen -> presets."""
    import json as _json
    tp = PRESETS_DIR / 'tree.json'
    if not tp.exists():
        return jsonify([])
    try:
        boom = _json.loads(tp.read_text())['tree']
    except Exception:
        return jsonify([])
    ok = None if request.args.get('alles') == '1' else bruikbaar_namen()
    out = []
    for cat, subs in boom.items():
        subs_out, tot = [], 0
        for sub, namen in sorted(subs.items(), key=lambda kv: -len(kv[1])):
            n = len(namen) if ok is None else sum(1 for x in namen if x in ok)
            if n:
                subs_out.append({'naam': sub, 'n': n})
                tot += n
        if subs_out:
            out.append({'naam': cat, 'n': tot, 'subs': subs_out})
    out.sort(key=lambda x: -x['n'])
    return jsonify(out)


def _index_naam():
    """naam(lower) -> {aantal, min, pad} uit de voorgebouwde index."""
    global _IDX_NAAM
    try:
        return _IDX_NAAM
    except NameError:
        pass
    import json as _json
    _IDX_NAAM = {}
    ip = PRESETS_DIR / 'index2.json'
    if ip.exists():
        try:
            for x in _json.loads(ip.read_text()):
                _IDX_NAAM.setdefault(str(x.get('naam', '')).lower(), x)
                # bestandsnaam is leidend: PresetName binnenin wijkt soms af
                _IDX_NAAM[os.path.splitext(os.path.basename(x.get('pad', '')))[0].lower()] = x
        except Exception:
            pass
    # De telling in index2.json komt uit een oude, eigen parser; usable_aantal.json
    # heeft het echte aantal stappen per preset (build_usable.py). Die is leidend.
    ap = PRESETS_DIR / 'usable_aantal.json'
    if ap.exists() and _IDX_NAAM:
        try:
            echt = _json.loads(ap.read_text())
            for naam_l, x in _IDX_NAAM.items():
                if naam_l in echt:
                    x['aantal'] = echt[naam_l]
        except Exception:
            pass
    return _IDX_NAAM


@xm_bp.route('/api/presets/items')
def presets_items():
    """Presets in categorie/submap, met frequentie-aantal en duur."""
    import json as _json
    tp = PRESETS_DIR / 'tree.json'
    if not tp.exists():
        return jsonify([])
    try:
        boom = _json.loads(tp.read_text())['tree']
    except Exception:
        return jsonify([])
    cat = request.args.get('cat', '')
    sub = request.args.get('sub', '')
    q = (request.args.get('q') or '').strip().lower()
    idx = _index_naam()
    # Zoeken gaat over ALLE 40.000 presets, niet alleen de gekozen categorie.
    ok = None if request.args.get('alles') == '1' else bruikbaar_namen()
    if q:
        woorden = [w for w in q.split() if w]
        hits = [x for x in idx.values()
                if all(w in str(x.get('naam', '')).lower() for w in woorden)
                and (ok is None or x.get('naam', '') in ok)]
        eerste = woorden[0] if woorden else ''
        hits.sort(key=lambda x: (0 if str(x.get('naam', '')).lower().startswith(eerste) else 1,
                                 len(str(x.get('naam', ''))), str(x.get('naam', '')).lower()))
        return jsonify([{'naam': x.get('naam', ''),
                         'aantal': x.get('aantal', 0),
                         'min': x.get('min', 0),
                         'lokaal': True,
                         'thz': x.get('naam', '') in thz_namen(),
                         'cat': x.get('cat', '')} for x in hits[:400]])
    namen = []
    if cat in boom and sub:
        namen = boom[cat].get(sub, [])
    elif cat in boom:
        for v in boom[cat].values():
            namen += v
    if ok is not None:
        namen = [n for n in namen if n in ok]
    out = []
    for n in sorted(namen, key=str.lower)[:400]:
        x = idx.get(n.lower())
        out.append({'naam': n,
                    'aantal': x['aantal'] if x else 0,
                    'min': x['min'] if x else 0,
                    'lokaal': bool(x),
                    'thz': n in thz_namen()})
    return jsonify(out)


@xm_bp.route('/api/presets/detail')
def presets_detail():
    """Frequentielijst van één preset (op naam, uit de lokale map)."""
    naam = request.args.get('naam', '')
    idx = _index_naam()
    x = idx.get(naam.lower())
    if not x:
        return jsonify({'error': 'preset niet lokaal aanwezig'}), 404
    try:
        p = (PRESETS_DIR / x['pad']).resolve()
        p.relative_to(PRESETS_DIR.resolve())
    except Exception:
        return jsonify({'error': 'ongeldig pad'}), 400
    st = parse_steps(p)
    txt = p.read_text(errors='replace') if p.exists() else ''
    if not st and is_thz_preset(txt):
        # THz/optische preset: wél tonen (aanklikbaar), maar niet uit te zenden
        waarden = []
        for blok in re.findall(r'"Loaded_Frequencies=([^"]*)"', txt):
            for it in blok.split(','):
                m4 = re.match(r'~[0-9]+M([0-9.]+)', it.strip())
                if m4:
                    try:
                        waarden.append(round(float(m4.group(1)), 3))
                    except ValueError:
                        pass
        return jsonify({'naam': naam, 'thz': True, 'stappen': [], 'min': 0,
                        'thz_lijst': waarden})
    note = ''
    m = re.search(r'"Preset_Notes=(.*?)"\s*$', txt, re.M | re.S)
    if m:
        note = m.group(1).replace('||', '\n').strip()[:3000]
    progs = re.findall(r'"Loaded_Programs=([^"]*)"', txt)
    return jsonify({'naam': naam,
                    'min': round(sum((y[2] or 0) for y in st) / 60.0, 1),
                    'dwell_onbekend': sum(1 for y in st if not y[2]),
                    'note': note,
                    'programmas': [x.strip() for x in progs][:60],
                    'stappen': [{'f': y[0], 'f2': y[1], 'sec': y[2]} for y in st]})


@xm_bp.route('/api/presets/search')
def presets_search():
    """Vrije zoekactie over alle 40k presets (naam)."""
    q = (request.args.get('q') or '').strip().lower()
    if len(q) < 2:
        return jsonify([])
    idx = _index_naam()
    gezien, out = set(), []
    for naam_l, x in idx.items():
        if q not in naam_l or naam_l in gezien:
            continue
        gezien.add(naam_l)
        out.append({'naam': x.get('naam') or naam_l,
                    'pad': x.get('pad'),
                    'aantal': x.get('aantal', 0),
                    'min': x.get('min', 0),
                    'lokaal': True})
    out.sort(key=lambda y: y['naam'].lower())
    return jsonify(out[:150])


# Een keten die door een herstart van de dienst of de Pi is afgebroken, hervatten.
try:
    _resume_on_boot()
except Exception as _e:      # nooit de app laten stuklopen op dit herstelpad
    _xlog('hervatten bij opstart mislukt: %s' % _e)
