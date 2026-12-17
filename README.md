# Spooky2 XM Pro — webinterface op de Raspberry Pi

Bestuurt een **Spooky2 XM Pro** generator vanaf een Raspberry Pi via de
CH340 USB-seriepoort, met een eigen webinterface op poort **5013**.

## Wat het doet

- **Frequentie, amplitude, golfvorm en output** zetten op beide kanalen
- **Presets browsen**: dezelfde mappenboom als Spooky2 op Windows
  (13 categorieën, ca. 40.000 presets), met frequentielijst en duur per preset
- **Preset of keten starten** en live volgen: huidige frequentie, sub-programma,
  resterende tijd van het sub-programma en van het geheel
- **Programmanaam** op het scherm van de kast zetten

## Bestanden

| Bestand | Functie |
|---|---|
| `app.py` | Flask-app, registreert de blueprint, serveert `index.html` op :5013 |
| `xm_routes.py` | Alle `/api/xm/*`- en `/api/presets/*`-endpoints, de keten-worker |
| `xmpro2.py` | De driver: seriële protocol, unlock, frequentie/amplitude/golfvorm |
| `index.html` | De webinterface (één bestand, geen build-stap) |
| `build_preset_index.py` | Bouwt `presets/index2.json` uit de preset-map |

## Draaien

```bash
python3 app.py          # of als systemd-service: spooky2-ui.service
```

De presets horen in `presets/` (zie `.gitignore`) — die map komt uit een
Spooky2-installatie op Windows en zit bewust niet in deze repo.

## Protocol-valkuilen (kort)

- Frequentieveld is **centiHz** met een vaste unitcode: `:w23<centiHz>,000,`
  (528 Hz = `:w2352800,000,`). Een andere waarde dan `000` wordt stil genegeerd.
- **Unlock is verplicht** (`:r98<nonce>,` → `:w99<respons>,`), anders geeft
  schrijven naar de registers 21–32 `err`.
- **`:w681` nooit sturen** als de frequentie op het scherm moet blijven: die
  vlag zet de kast in programma-stand en dan blijven OUT 1/OUT 2 op nul.
  De naam alleen (`:n00<naam>`) mag wel.
- Na een power-cycle van de kast is de **opstartreeks** nodig voordat writes
  effect hebben.
- `:v` en `ok` zijn **geen bewijs** dat een commando werkte — alleen het
  display of een uitlezing telt.
- De status-poll mag niet met de kast praten tijdens een lopende preset;
  anders kruisen de antwoorden en vervalt de unlock.
