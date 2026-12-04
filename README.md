# Tradingboten – papperhandel med riktiga kurser

Handlar med fiktiva 100 000 kr på riktiga kurser i Norden, Europa och USA (aktier, hävstångs-ETF:er,
valutapar och råvaror som CFD:er,
både långt och kort). Allt körs gratis i molnet:

| Del | Var | Hur ofta |
|---|---|---|
| Handel (`python -m bot.run`) | GitHub Actions | var 30:e minut vardagar 07–22 UTC |
| Nyhetsanalys (`NEWS_ROUTINE.md`) | Schemalagd Claude Code-uppgift (din prenumeration) | några gånger per dag |
| Översikt (`docs/`) | GitHub Pages | uppdateras efter varje körning |

## Strategi (aggressiv)
Varje instrument får ett betyg −1…+1 av trend (glidande medelvärden), momentum (5/20/60 dagar, volym),
nyheter (Claudes bedömning) och makroläget. Över +0,55 → köp, under −0,55 → blanka. Max 6 innehav,
20 % av kapitalet per position (10 % för hävstångs-ETF), upp till 150 % brutto­exponering.
Stop loss 7 %, trailing stop 10 %. Courtage, valutaväxling, slippage och låneavgift för blankning räknas in.
Allt ställs in i `config.json`.

## Kommandon
```bash
python -m bot.run --force      # en körning nu (handlar bara på öppna marknader)
python -m bot.news pending     # visa nyheter som väntar på analys
python -m bot.export           # bygg om docs/data/dashboard.json
python -m pytest -q            # tester
```

## Filer
- `bot/` – data, nyheter, strategi, mäklare, export, `run.py` (huvudprogram)
- `data/` – portföljen, affärer, värdeutveckling, nyheter (committas av boten)
- `docs/` – översiktssidan
- `SPEC.md` – tekniska kontrakt mellan modulerna
