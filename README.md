# Tradingboten – papperhandel med riktiga kurser

Handlar med fiktiva 100 000 kr på riktiga kurser i Norden, Europa och USA (aktier, hävstångs-ETF:er,
valutapar och råvaror som CFD:er,
både långt och kort). Allt körs gratis i molnet:

| Del | Var | Hur ofta |
|---|---|---|
| Handel (`python -m bot.run`) | GitHub Actions | var 30:e minut vardagar 07–22 UTC |
| Nyhetsanalys (`NEWS_ROUTINE.md`) | Schemalagd Claude Code-uppgift (din prenumeration) | några gånger per dag |
| Översikt (`docs/`) | GitHub Pages | uppdateras efter varje körning |

## Strategi (trendföljande, aggressiv men riskstyrd)
- **Betyg per instrument:** prisbaserad kärna (trend mot 20/50/200-dagars snitt + långsiktig trend och avstånd till årshögsta)
  plus en lutning från nyheter (Claudes analys, 20 %) och makroläget (5 %). Köp vid betyg ≥ 0,4 om priskärnan ≥ 0,3.
- **Storlek efter risk (high risk, high reward):** 4,5 % av kapitalet riskeras per position (stopp och trailing stop på 5,5 × ATR), max 30 % per position, max 6 innehav,
  upp till 150 % bruttoexponering.
- **Stopp:** ATR-baserad stop loss och trailing stop.
- **Blankning:** bara valutapar och inversa ETF:er (blankning av enskilda aktier och råvaror förlorade i testerna).
- **Skydd:** halverade köp när färre än 40 % av aktierna är över sitt 200-dagars snitt, max 2 innehav per korrelerad grupp
  (t.ex. halvledare), 72 h karens efter försäljning, inga köp första/sista 30 min av en börsdag.
- Courtage, valutaväxling, spread, slippage och låneavgift räknas in. Allt ställs in i `config.json`.
- Historiskt test och resultat: se [BACKTEST.md](BACKTEST.md) (`python -m bot.backtest`).

## Kommandon
```bash
python -m bot.run --force      # en körning nu (handlar bara på öppna marknader)
python -m bot.news pending     # visa nyheter som väntar på analys
python -m bot.export           # bygg om docs/data/dashboard.json
python -m pytest -q            # tester
python -m bot.backtest         # historiskt test (utan nyheter)
python -m bot.health summary   # driftstatus
```

## Filer
- `bot/` – data, nyheter, strategi, mäklare, export, `run.py` (huvudprogram)
- `data/` – portföljen, affärer, värdeutveckling, nyheter (committas av boten)
- `docs/` – översiktssidan
- `SPEC.md` – tekniska kontrakt mellan modulerna
