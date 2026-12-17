#!/usr/bin/env python3
"""
Spooky2 Control — web-interface rondom de open-source s2 CLI (calum74/s2).
Draait op de Pi, poort :5013. Generator via USB (s2); zonder hardware
gebruik s2's simulatie-modus zodat de interface volledig testbaar blijft.
"""
import os
import re
import glob
import json
import time
import threading
import subprocess
from pathlib import Path

from flask import Flask, request, jsonify, send_from_directory

HOME = Path('/home/pi/.python/spooky2')
PRESETS_DIR = HOME / 'presets'
RUN_DIR = HOME / 'runs'
LOG_FILE = RUN_DIR / 'run.log'
S2_BIN = '/usr/local/bin/s2'
PORT = 5013

for d in (PRESETS_DIR, RUN_DIR):
    d.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=None)

# XM Pro-aansturing (eigen driver, open JDS6600-protocol — zie xm_routes.py)
try:
    from xm_routes import xm_bp
    app.register_blueprint(xm_bp)
except Exception as _e:      # interface blijft werken zonder XM-tak
    print('XM-tak niet geladen:', _e)


def set_simulation(on):
    """Persistente sim-toggle (s2 control/run openen device vóór optie-parse)."""
    args = ['set', 'simulation=%s' % ('on' if on else 'off')]
    if not Path(S2_BIN).exists(): return
    subprocess.run([S2_BIN, *args], capture_output=True, text=True, timeout=15)


def suf(val, unit):
    """'728' → '728Hz'; '54k'/'54kHz' laat zoals het is (s2 eist een eenheid)."""
    v = str(val).strip()
    return v if v[-2:].lower() in ('hz', 'kv', 'mv') or v[-1:].lower() in ('v',) else v + unit


def s2(*args, timeout=10):
    """Run s2 CLI, return (rc, stdout)."""
    try:
        cp = subprocess.run([S2_BIN, *args], capture_output=True, text=True, timeout=timeout)
        return cp.returncode, (cp.stdout or '') + (cp.stderr or '')
    except FileNotFoundError:
        return 127, 's2 binary niet gevonden op ' + S2_BIN
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or '') + (e.stderr or '')


RUN_STATE = {'proc': None, 'cmd': None, 'started': None}
STATE_LOCK = threading.Lock()


def _drain_log(proc):
    """Schrijf s2-output naar log en bewaak exit."""
    try:
        for line in iter(proc.stdout.readline, ''):
            with open(LOG_FILE, 'a') as f:
                f.write(line)
        proc.wait()
        with open(LOG_FILE, 'a') as f:
            f.write('--- einde program (rc=%s) %s ---\n' % (proc.returncode, time.strftime('%H:%M:%S')))
    except Exception:
        pass
    finally:
        with STATE_LOCK:
            RUN_STATE['proc'] = None


@app.route('/')
def index():
    return send_from_directory(str(HOME), 'index.html')


@app.route('/api/status')
def api_status():
    """Detecteer generator(s): s2 status + ttyUSB/FTDI check."""
    rc, out = s2('status', timeout=15)
    tusb = [os.path.basename(p) for p in glob.glob('/dev/ttyUSB*') + glob.glob('/dev/ttyACM*')]
    sim = not Path(S2_BIN).exists()
    return jsonify({
        's2_present': not sim,
        's2_raw': out.strip()[-800:],
        'serial_ports': tusb,
        'ftdi_generator': 'geen',
        'running': RUN_STATE['proc'] is not None,
        'run_cmd': RUN_STATE['cmd'],
        'started': RUN_STATE['started'],
    })


def find_presets(base=None):
    """Alle preset-.txt's onder presets/ met relpad."""
    if not PRESETS_DIR.exists():
        return []
    return sorted(str(p.relative_to(PRESETS_DIR)) for p in PRESETS_DIR.rglob('*.txt'))


_PRESET_CACHE = []
_SCAN_TS = 0.0



def norm_dur(v):
    """'2h'/'90m'/'30' → secondes-suffix (s2 parseDuration kent alléén s/m)."""
    m = re.match(r'^(\d+(?:\.\d+)?)\s*([smh]?)$', str(v).strip(), re.I)
    if not m:
        return v
    n, u = m.group(1), m.group(2).lower()
    mult = {'': 1, 's': 1, 'm': 60, 'h': 3600}[u]
    try:
        return '%ds' % round(float(n) * mult)
    except ValueError:
        return v

def _scan_presets():
    """Lijst van presets cachen (60 s TTL) — niet per request scannen."""
    global _PRESET_CACHE, _SCAN_TS
    if time.time() - _SCAN_TS > 60 or not _PRESET_CACHE:
        _PRESET_CACHE = find_presets()
        _SCAN_TS = time.time()
    return _PRESET_CACHE


@app.route('/api/presets')
def api_presets():
    q = (request.args.get('q') or '').lower()
    items = _scan_presets()
    if q:
        items = [i for i in items if q in i.lower()]
    return jsonify({'presets': items[:400], 'count': len(items)})


def _original_notes(pname):
    """Zoek het originele SPOOKY2-bestand bij een presetnaam en pak Preset_Notes."""
    try:
        idx = json.load(open(HOME / 'presets' / 'index.json'))
    except Exception:
        return None
    src = idx.get(pname) or idx.get(pname.split(' [')[0])
    if not src:
        return None
    try:
        txt = open(os.path.join(str(PRESETS_DIR), 'SPOOKY2', src), encoding='utf-8', errors='replace').read(40000)
    except Exception:
        return None
    m = re.search(r'"Preset_Notes=(.*?)(?="\w*=|\Z)', txt, re.S)
    if not m:
        m = re.search(r'"Preset_Notes=((?:[^"]+)?)', txt)
    if m:
        note = m.group(1).strip()
        return note[:3500] if note else None
    return None


@app.route('/api/preset')
def api_preset_text():
    """Inhoud van een preset (preview)."""
    rel = request.args.get('path', '')
    fp = (PRESETS_DIR / rel).resolve()
    if not str(fp).startswith(str(PRESETS_DIR.resolve())) or not fp.is_file():
        return jsonify({'error': 'bestand niet gevonden'}), 404
    try:
        txt = fp.read_text(errors='replace')[:40000]
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    # s2-bestand ontleed voor schema-info + notes uit het origineel
    name = m2.group(1) if (m2 := re.search(r':List2="([^"]*)"', txt)) else (os.path.basename(rel)[ :-4] if rel.lower().endswith('.txt') else rel)
    steps = []
    if ':List4=' in txt:
        prog = re.search(r':List4="([^"]*)"', txt)
        for tok in (prog.group(1).split() if prog else []):
            mstep = re.match(r'^([0-9.]+(?:-[0-9.]+)?)=([0-9.]+)$', tok)
            if mstep:
                steps.append(mstep.groups())
    info = None
    if steps:
        freqs = []
        for fr, dw in steps:
            a, b = (fr.split('-') + [fr])[:2] if '-' in fr else (fr, fr)
            try:
                freqs += [float(a), float(b)]
            except ValueError:
                pass
        tot_s = sum(float(dw) for _, dw in steps)
        info = {
            'stappen': len(steps),
            'duur_min': round(tot_s / 60, 1),
            'freq_min': min(freqs) if freqs else None,
            'freq_max': max(freqs) if freqs else None,
        }
    note = _original_notes(name) if name else None
    staps = []
    for fr, dw in steps:
        if '-' in fr:
            a, b = fr.split('-', 1)
        else:
            a = b = fr
        staps.append({'f1': a, 'f2': b, 'sec': dw})
    return jsonify({'path': rel, 'text': txt[:1500], 'schema': info, 'note': note, 'name': name, 'stap': staps})


@app.route('/api/run', methods=['POST'])
def api_run():
    """Start: sim=1 voor s2-simulatie; anders echte generator."""
    d = request.get_json(force=True) or {}
    preset = d.get('preset')
    duration = str(d.get('duration') or '30m')
    amplitude = str(d.get('amplitude') or '10')
    waveform = str(d.get('waveform') or 'square')
    loop = 'on' if d.get('loop') else 'off'
    iterations = str(d.get('iterations') or '1')
    sim = bool(d.get('sim'))
    cmd = [S2_BIN, 'run', 'preset=%s' % preset,
           'duration=%s' % duration, 'amplitude=%sV' % str(amplitude).rstrip('Vv'),
           'waveform=%s' % waveform, 'loop=%s' % loop, 'iterations=%s' % iterations]
    simopt = (['simulation=on'] if sim else [])
    duration = norm_dur(duration)
    cmd = ['/usr/bin/stdbuf', '-oL'] + [S2_BIN, 'run', *simopt,
           'preset=%s' % str((PRESETS_DIR / preset).resolve()), 'duration=%s' % duration,
           'amplitude=%sV' % str(amplitude).rstrip('Vv'), 'waveform=%s' % waveform,
           'loop=%s' % loop, 'iterations=%s' % iterations, 'verbosity=2']
    env = dict(os.environ)
    if sim:
        env['S2_FORCE_SIM'] = '1'
    with STATE_LOCK:
        if RUN_STATE['proc'] is not None and RUN_STATE['proc'].poll() is None:
            return jsonify({'error': 'er draait al een programma; stop eerst'}), 409
        LOG_FILE.write_text('')
        with open(LOG_FILE, 'a') as f:
            f.write('cmd: ' + ' '.join(cmd) + '\n')
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1, env=env)
        except FileNotFoundError:
            return jsonify({'error': 's2 niet gevonden'}), 500
        RUN_STATE.update({'proc': proc, 'cmd': cmd, 'started': time.time()})
        threading.Thread(target=_drain_log, args=(proc,), daemon=True).start()
    return jsonify({'ok': True, 'cmd': cmd})


@app.route('/api/stop', methods=['POST'])
def api_stop():
    """Stop het lopende s2-proces; zet eventueel output stil via control."""
    with STATE_LOCK:
        proc = RUN_STATE['proc']
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
    sim = bool(request.get_json(force=True).get('sim')) if request.get_json(silent=True) else False
    set_simulation(sim)
    args = [S2_BIN, 'control', 'frequency=0Hz', 'amplitude=0V', 'waveform=sine',
            'output=off', 'duration=1s']
    rc, out = s2(*args, timeout=20)
    with STATE_LOCK:
        RUN_STATE.update({'proc': None, 'cmd': None, 'started': None})
    _sync_log('STOP - output stilgezet (freq=0, amp=0): rc=%s %s' % (rc, out[-200:]))
    return jsonify({'ok': True, 'control_rc': rc})


def _sync_log(msg):
    with open(LOG_FILE, 'a') as f:
        f.write(msg + '\n')


@app.route('/api/manual', methods=['POST'])
def api_manual():
    """Directe besturing: frequency/waveform/amplitude (kHz-of-Hz auto)."""
    d = request.get_json(force=True) or {}
    sim = bool(d.get('sim'))
    freq = str(d.get('frequency') or '1000')
    wf = str(d.get('waveform') or 'square')
    amp = str(d.get('amplitude') or '10')
    set_simulation(sim)
    mdur = norm_dur(d.get('duration') or '30m')
    freq = suf(freq, 'Hz')
    # freq kan 728k zijn → seconden; min-preset: List4="728=3600"
    ptxt = ':List1="Manual"\n:List2="Manual %s %s %s"\n:List4="%s=%s"\n' % (freq, wf, amp, freq.replace(',','.'), mdur)
    (RUN_DIR / 'Manual.txt').write_text(ptxt)
    cmd = [S2_BIN, 'run'] + (['simulation=on'] if sim else []) + [
           'preset=%s' % (RUN_DIR / 'Manual.txt'), 'duration=%s' % mdur,
           'amplitude=%sV' % str(amp).rstrip('Vv'), 'waveform=%s' % wf]
    with STATE_LOCK:
        if RUN_STATE['proc'] is not None and RUN_STATE['proc'].poll() is None:
            return jsonify({'error': 'er draait al iets; stop eerst'}), 409
        LOG_FILE.write_text('')
        with open(LOG_FILE, 'a') as f:
            f.write('manual: %s\n' % ' '.join(cmd[1:]))
        proc = subprocess.Popen(['/usr/bin/stdbuf', '-oL'] + cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        RUN_STATE.update({'proc': proc, 'cmd': cmd, 'started': time.time()})
        threading.Thread(target=_drain_log, args=(proc,), daemon=True).start()
    return jsonify({'ok': True, 'cmd': cmd[1:], 'note': 'stopt na %s' % mdur})




@app.route('/api/live')
def api_live():
    """Live-state van een lopende run: preset + stappen + starttijd, voor de UI-ticker."""
    with STATE_LOCK:
        proc = RUN_STATE.get('proc')
        cmd = RUN_STATE.get('cmd') or []
        started = RUN_STATE.get('started')
        if not proc or proc.poll() is not None:
            return jsonify({'running': False})
    preset = None
    for a in cmd:
        if a.startswith('preset='):
            preset = a[len('preset='):]
    if not preset:
        return jsonify({'running': True, 'cmd': cmd, 'started': started})
    fp = (PRESETS_DIR / preset).resolve()
    if not str(fp).startswith(str(PRESETS_DIR.resolve())) or not fp.is_file():
        return jsonify({'running': True, 'cmd': cmd, 'started': started, 'name': preset})
    try:
        txt = fp.read_text(errors='replace')[:60000]
    except Exception:
        return jsonify({'running': True, 'started': started, 'name': preset})
    name = (re.search(r':List2="([^"]*)"', txt) or [None, None])[1]
    total = 0.0; staps = []
    m4 = re.search(r':List4="([^"]*)"', txt)
    if m4:
        for tok in m4.group(1).split():
            mstep = re.match(r'^([0-9.]+(?:-[0-9.]+)?)=([0-9.]+)$', tok)
            if not mstep: continue
            fr, dw = mstep.group(1), float(mstep.group(2))
            if '-' in fr:
                a, b = fr.split('-', 1)
            else:
                a = b = fr
            staps.append({'f1': float(a), 'f2': float(b), 'sec': dw})
            total += dw
    sim_run = any(a == 'simulation=on' for a in cmd) or any(a.endswith('simulation=on') for a in cmd)
    return jsonify({'running': True, 'name': name, 'started': started,
                    'total_s': total, 'stap': staps, 'preset': preset,
                    'speed': 100 if sim_run else 1})

@app.route('/api/current')
def api_current():
    """Laatste GeneratorState uit de run-log — de freq die de generator écht krijgt."""
    with STATE_LOCK:
        proc = RUN_STATE.get('proc')
        running = bool(proc) and proc.poll() is None
    try:
        txt = LOG_FILE.read_text(errors='replace')
    except Exception:
        return jsonify({'running': running, 'freq': None})
    hits = re.findall(r'\[([0-9.]+)\s+([01])\.([01])\s+([0-9.]+)V\s+([0-9.]+)Hz\]', txt)
    if not hits:
        hits = re.findall(r'\[([0-9.]+)\s+([0-9\.]+)V\s+([0-9.]+)Hz\]', txt)
    if not hits:
        return jsonify({'running': running, 'freq': None})
    last = hits[-1]
    item = {'amp': float(last[3]), 'freq': float(last[4])} if len(last) == 5 else {'amp': float(last[1]), 'freq': float(last[2])}
    return jsonify({'running': running, **item, 's2_line': '[' + ' '.join(last) + ']'})


@app.route('/api/log')
def api_log():
    try:
        txt = LOG_FILE.read_text(errors='replace')
        return jsonify({'log': txt[-6000:]})
    except FileNotFoundError:
        return jsonify({'log': ''})


@app.route('/api/upload', methods=['POST'])
def api_upload():
    """Preset-txt uploaden (multi-bestand)."""
    saved = []
    for f in request.files.getlist('files'):
        rel = f.filename
        dest = (PRESETS_DIR / rel).resolve()
        if not str(dest).startswith(str(PRESETS_DIR.resolve())):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        f.save(str(dest))
        saved.append(rel)
    try:
        _scan_presets()
    except Exception:
        pass
    return jsonify({'saved': saved, 'count': len(saved)})


if __name__ == '__main__':
    threading.Thread(target=_scan_presets, daemon=True).start()
    threading.Thread(target=lambda: (_scan_presets(), threading.Timer(60, (lambda: None)).start(), )[-1], daemon=True).start()
    app.run(host='0.0.0.0', port=PORT, threaded=True)
