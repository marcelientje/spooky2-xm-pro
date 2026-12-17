"""XM Pro driver — protocol afgeleid uit een echte USBPcap-opname van Spooky2
(16 dec 2026, Spooky.exe v20261030, firmware 204).

WAT DE SOFTWARE DOET (letterlijk uit de capture):

    host: :r00\\r\\n                     dev: :r00204,\\r\\n
    host: :r98<nonce>,\\r\\n            dev: :r98<n1>,<n2>,\\r\\n      challenge
    host: :w99<response>,\\r\\n         dev: ok\\r\\n                  unlock
    host: :w680\\r\\n  :w630\\r\\n ...    dev: ok\\r\\n                  setup
    host: :w230,000,\\r\\n             dev: ok\\r\\n                  freq 0,000 Hz
    host: :w2352800,000,\\r\\n         dev: ok\\r\\n                  freq 52800,000 Hz
    host: :w25500\\r\\n                dev: ok\\r\\n                  amplitude 500 mV
    host: :w21102\\r\\n                dev: ok\\r\\n                  golfvorm 102
    host: :n00<naam>\\r\\n             dev: :n00ok\\r\\n               programmanaam
    host: :a01<1024 getallen>\\r\\n    dev: ok\\r\\n                  golfvormtabel

KERNPUNTEN (dit ging eerder fout):
  * GEEN '=' in de commando's.  ':w2352800,000,'  niet ':w23=52800,'
  * Elke regel eindigt op CRLF (\\r\\n), niet op '.' of ','.
  * Frequentie = '<hele>,<3 decimalen>,'  ->  52800,000
  * Amplitude = kale millivolts, geen komma:  ':w25500' = 500 mV = 0,5 V
  * Golfvorm = id-nummer: 102 / 115 zijn de user-defined tabellen
"""
import os
import time
import re
import select
import termios

BAUD = termios.B57600

# golfvorm-ids zoals Spooky2 ze gebruikt
WAVEFORM = {
    'sine': 100,
    'square': 101,
    'sawtooth': 102,
    'triangle': 103,
    'user1': 102,
    'user2': 115,
}


class GenXPro:
    def __init__(self, port='/dev/ttyUSB2', baud=BAUD, timeout=1.0):
        self.port = port
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
        a = termios.tcgetattr(self.fd)
        a[0] = 0
        a[1] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[3] = 0
        a[4] = BAUD
        a[5] = BAUD
        a[6][termios.VMIN] = 0
        a[6][termios.VTIME] = 5
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    # ---------- transport ----------
    def send(self, cmd, timeout=1.2):
        """Stuurt één commando met CRLF en leest één antwoordregel."""
        if not cmd.endswith('\r\n'):
            cmd = cmd + '\r\n'
        os.write(self.fd, cmd.encode('ascii', 'ignore'))
        t0 = time.time()
        buf = b''
        while time.time() - t0 < timeout:
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if r:
                chunk = os.read(self.fd, 256)
                if not chunk:
                    continue
                buf += chunk
                if b'\n' in buf:
                    break
        return buf.decode('latin1').strip()

    def close(self):
        try:
            os.close(self.fd)
        except Exception:
            pass

    # ---------- identificatie ----------
    def version(self):
        return self.send(':r00')

    def serial_number(self):
        return self.send(':r01')

    # ---------- auth ----------
    # ---------- auth (geverifieerd tegen 3 challenges uit de capture) ----------
    def authenticate(self):
        """Spooky2-reeks: :r98<nonce>, -> :r98<v1>,<v2>, -> :w99<response>, -> ok"""
        from xmpro import auth_response
        import random
        d = list('123456789')
        random.shuffle(d)
        nonce = ''.join(d)
        r = self.send(':r98%s,' % nonce)
        m = re.search(r':r98(\d+),(\d+)', r)
        if not m:
            return False, {'nonce': nonce, 'antwoord': r}
        v1, v2 = m.group(1), m.group(2)
        resp = auth_response(nonce, v2)
        ack = self.send(':w99%s,' % resp)
        return ('ok' in ack.lower()), {'nonce': nonce, 'challenge': (v1, v2),
                                       'response': resp, 'ack': ack}

    def challenge(self):
        """Leest de challenge en geeft (nonce, n1, n2) terug."""
        r = self.send(':r98')
        m = re.match(r':r98(\d+),(\d+),?', r)
        if not m:
            return None
        return m.group(1), m.group(2)

    def unlock(self, response):
        return self.send(':w99%s,' % response)

    # ---------- instellingen ----------
    @staticmethod
    def freq_field(hz):
        """1234.5 Hz -> '123450,000'  (centiHz, dan vaste unitcode 000).

        Bewezen op de kast: ':w2352800,000,' -> display '528,00000 Hz'.
        De waarde vóór de komma is centiHz; het veld erachter moet 000 zijn
        (een andere waarde wordt stil genegeerd, met 'ok' als antwoord).
        """
        centi = int(round(max(0.0, float(hz)) * 100))
        return '%d,000' % centi

    def set_freq(self, hz, ch=1):
        reg = 23 if ch == 1 else 24
        return self.send(':w%d%s,' % (reg, self.freq_field(hz)))

    def set_amp(self, volts, ch=1):
        reg = 25 if ch == 1 else 26
        mv = int(round(float(volts) * 1000))
        return self.send(':w%d%d' % (reg, mv))

    def set_waveform(self, wf, ch=1):
        reg = 21 if ch == 1 else 22
        wid = WAVEFORM.get(str(wf).lower(), wf)
        return self.send(':w%d%s' % (reg, wid))

    def set_offset(self, value, ch=1):
        reg = 27 if ch == 1 else 28
        return self.send(':w%d%d' % (reg, int(value)))

    def set_duty(self, permille, ch=1):
        reg = 29 if ch == 1 else 30
        return self.send(':w%d%d' % (reg, int(permille)))

    def set_phase(self, tenth_deg=0, ch=1):
        reg = 31 if ch == 1 else 32
        return self.send(':w%d%d' % (reg, int(tenth_deg)))

    def output(self, on1, ch2=None):
        """Output aan/uit. ch2=None laat kanaal 2 met rust (0)."""
        a = 1 if on1 else 0
        b = 1 if ch2 else 0
        return self.send(':w20%d,%d,' % (a, b))

    def program_name(self, name):
        return self.send(':n00%s' % name[:250])

    # ---------- setup-reeks zoals Spooky2 die stuurt ----------
    def setup_like_vendor(self):
        out = {}
        for c in (':w680', ':w630', ':w640', ':w230,000,', ':w711', ':w721', ':w457',
                  ':w440', ':w250', ':w260', ':w29500', ':w27100',
                  ':w310', ':w30500', ':w28100', ':w320'):
            out[c] = self.send(c)
        return out


if __name__ == '__main__':
    import sys
    port = sys.argv[1] if len(sys.argv) > 1 else '/dev/ttyUSB2'
    g = GenXPro(port)
    print('poort   :', port)
    print(':r00    ->', g.version())
    print(':r01    ->', g.serial_number())
    print('\n-- frequentie 528 Hz --')
    print(':w23    ->', g.set_freq(528, 1))
    print('\n-- amplitude 0,5 V --')
    print(':w25    ->', g.set_amp(0.5, 1))
    print('\n-- golfvorm square --')
    print(':w21    ->', g.set_waveform('square', 1))
    print('\n-- output --')
    print(':w20    ->', g.output(False))
    g.close()
