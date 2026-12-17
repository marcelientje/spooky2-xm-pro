#!/usr/bin/env python3
"""Spooky2 XM Pro (Gen X Pro) driver — protocol per Polobase/freqgen genx-pro.ts."""
import os, sys, time, select, termios, tty, random

PORT = '/dev/ttyUSB1'
BAUD = termios.B57600

PAT = [(4,6,8),(6,4,1),(8,6,5),(3,2,9),(7,8,4),(3,1,7),(9,4,3),(1,6,2),(3,2,8)]

def digit_at(s, i):  # 1-based
    if i-1 < len(s) and s[i-1].isdigit():
        return int(s[i-1])
    return 0

def auth_response(nonce, v2):
    out = ''
    for k in range(9):
        a, b, c = PAT[k]
        va, vb, vc = digit_at(v2,a), digit_at(v2,b), digit_at(v2,c)
        nd = digit_at(nonce, k+1)
        indirect = digit_at(v2, nd) if 1 <= nd <= 9 else 0
        out += str(((vc*vb + va*indirect) % 9) + 1)
    return out

def gen_nonce():
    d = list('123456789')
    random.shuffle(d)
    return ''.join(d)

def encode_freq(hz):
    v = max(0.0, float(hz)); places = 0
    while places < 8 and abs(v*10**places - round(v*10**places)) > 1e-9:
        places += 1
    return round(v*10**places)*10 + (8-places)

def amp_value(vpp):
    return round(max(0.0, float(vpp))*50)

class GenXPro:
    def __init__(self, port=PORT):
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
        a = termios.tcgetattr(self.fd)
        a[0] = 0; a[1] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[3] = 0
        a[4] = BAUD; a[5] = BAUD
        a[6][termios.VMIN] = 0; a[6][termios.VTIME] = 5
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def send(self, cmd, timeout=1.5):
        os.write(self.fd, (cmd + '\n').encode())
        buf = b''
        t0 = time.time()
        while time.time() - t0 < timeout:
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                chunk = os.read(self.fd, 128)
                if not chunk:
                    continue
                buf += chunk
                if b'\n' in buf:
                    break
        return buf.decode('ascii', 'replace').strip()

    def authenticate(self, verbose=True):
        import re
        for rnd in (1, 2):
            ok = False
            for attempt in (1, 2, 3):
                nonce = gen_nonce()
                reply = self.send(':r90=%s,' % nonce)
                m = re.search(r'(\d{9,}),(\d{9,})', reply)
                if not m:
                    if verbose: print('  auth r%d a%d: geen challenge in %r' % (rnd, attempt, reply))
                    continue
                v1, v2 = m.group(1), m.group(2)
                resp = auth_response(nonce, v2)
                ack = self.send(':w92=%s.' % resp)
                if verbose: print('  auth r%d a%d: challenge %s,%s -> resp %s -> %r' % (rnd, attempt, v1, v2, resp, ack))
                if 'ok' in ack.lower():
                    ok = True; break
            if not ok:
                return False
        for c in (':w14=0,', ':w17=0,0,', ':w24=0,', ':w25=0,', ':w15=0,0,', ':w32=120,', ':w33=120,'):
            self.send(c, 0.6)
        return True

    # ===== BEWEZEN WERKEND (16 dec 2026) =====
    # De XM Pro gebruikt het OPEN JDS6600-achtige protocol met HOOFDLETTER W/R.
    # Kleine letters worden door de firmware geweigerd ('err') — dat was de "gate".
    # Framing: ':W<reg>=<waarde>.'  (punt verplicht) → 'ok'
    #  20 output beide kanalen (<ch1>,<ch2>), 21/22 golfvorm (0=sine),
    #  23/24 frequentie (<centiHz>,<unit 0>), 25/26 amplitude (millivolt),
    #  27/28 offset, 29/30 duty, 31 fase
    def set_freq(self, ch, hz):
        reg = 23 if ch == 0 else 24
        return self.send(':W%d=%d,0.' % (reg, round(hz * 100)))

    def set_amp(self, ch, vpp):
        reg = 25 if ch == 0 else 26
        return self.send(':W%d=%d.' % (reg, round(vpp * 1000)))

    def set_waveform(self, ch, n):
        reg = 21 if ch == 0 else 22
        return self.send(':W%d=%d.' % (reg, n))

    def set_offset(self, ch, pct):
        reg = 27 if ch == 0 else 28
        return self.send(':W%d=%d.' % (reg, round(1000 + pct * 10)))

    def output(self, on, ch=0):
        # :W20=<ch1>,<ch2>.  — beide kanalen in één write
        if not hasattr(self, '_out'):
            self._out = [0, 0]
        self._out[ch] = 1 if on else 0
        return self.send(':W20=%d,%d.' % (self._out[0], self._out[1]))

    def close(self):
        try: os.close(self.fd)
        except Exception: pass

if __name__ == '__main__':
    # self-test van het auth-algoritme
    t = auth_response('516793428', '621534987')
    print('self-test auth:', t, '(verwacht 319652537)', 'OK' if t == '319652537' else 'FAIL')
    print('freq-encode 1000Hz ->', encode_freq(1000), '(verwacht 10008)')
    print('freq-encode 727.5Hz ->', encode_freq(727.5), '(verwacht 72757)')
    g = GenXPro()
    print('authenticeren...')
    ok = g.authenticate()
    print('AUTH:', 'OK' if ok else 'MISLUKT')
    if ok:
        print('0V, freq 728Hz, sine:', g.set_amp(0, 0), g.set_freq(0, 728), g.set_waveform(0, 0))
        print('minimoets 0.1V + output 1s...')
        g.set_amp(0, 0.1)
        print('output aan:', g.output(True))
        time.sleep(1)
        print('output uit:', g.output(False))
        g.set_amp(0, 0)
    g.close()
