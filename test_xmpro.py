import sys, time, os, glob, subprocess
sys.path.insert(0, '/home/pi/.python/spooky2')
from xmpro import GenXPro

def find_port():
    out = subprocess.run(['bash','-c',
        "for d in /dev/ttyUSB*; do m=$(udevadm info -q property -n $d 2>/dev/null | grep -c 1a86); "
        "[ \"$m\" -gt 0 ] && echo $d; done"], capture_output=True, text=True).stdout.split()
    return out[0] if out else None

p = find_port()
print('CH340-poort:', p)
if not p:
    print('NIET AANGESLOTEN'); sys.exit(1)

g = GenXPro(port=p)
def t(c, to=1.0):
    r = g.send(c, to); print('%-24r -> %r' % (c, r)); time.sleep(0.2); return r
print(':v ->', t(':v'))
time.sleep(0.5)

print('\n=== HZ met 5 decimalen als INTEGER (nooit geprobeerd) ===')
for c in (':w23=72800000,', ':w24=72800000,', ':w23=72800000', ':w2372800000,',
          ':w23=728000,', ':w23=7280000,'):
    t(c)

print('\n=== amplitude-schalen ===')
for c in (':w25=50000000,', ':w25100000,', ':w25=100000,', ':w25=100,'):
    t(c)

print('\n=== met CR i.p.v. alleen komma ===')
for c in (':w23=72800,\r', ':w23=72800000,\r'):
    t(c)

print('\n=== geheugenlees (uit GenMem) ===')
t(':w11=1,,'); t(':r11,'); t(':r51,'); t(':w11=0,0,')

print('\n=== referentie ===')
t(':v')
g.close()
