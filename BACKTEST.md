# Backtest – vad som ändrades och varför

Körs med `python -m bot.backtest [--write]` (resultat i `docs/data/backtest.json`).
Dagliga kurser 2022-01-03 → 2026-12-03. Samma strategi- och mäklarkod som boten använder.
Signalen tas vid dagens stängning och affären görs vid nästa dags öppning, med courtage,
valutaavgift, CFD-spread, slippage och blankningsränta. Stoppen simuleras under dagen med
dagens högsta och lägsta kurs. Nyheter räknas som 0 eftersom de inte går att backtesta.
Parametrarna valdes på de första 60 % av perioden (till 2024-12-12), resten är orört test.

## Resultat (CAGR / max drawdown / Sharpe)

| | In-sample 2022–2024 | Out-of-sample 2024-12 → 2026-12 | Hela perioden |
|---|---|---|---|
| Gamla strategin | −5,3 % / −44 % / −0,08 | −16,0 % / −40 % / −0,54 | −9,8 % / −51 % / −0,27 |
| Nya strategin | **+22,1 % / −16 % / 1,17** | **−10,6 % / −30 % / −0,31** | +7,7 % / −30 % / 0,45 |
| OMXS30 (prisindex) | +1,8 % / −27 % | +14,5 % / −21 % | +6,7 % / −27 % |
| S&P 500 i SEK | +15,5 % / −15 % | +7,4 % / −26 % | +12,2 % / −26 % |

Avgifter för hela perioden: 37 000 kr med den gamla strategin och 22 000 kr med den nya.
Omsättningen gick ner från 37 till 12 gånger kapitalet per år, och snittinnehavet gick upp
från 20 till 56 dagar.

**Ärligt sagt:** den nya modellen är bättre än den gamla i alla perioder, men den slog inte
index på testperioden. Med parametrar runt de valda (6–10 innehav, stopp 4–5 ATR) blev
testperioden negativ i samtliga fall, med median −10 %. Därför går det inte att säga att
modellen har en bevisad fördel. I praktiken är det en trendföljare som tjänar mycket i
tydliga trender (2023–24) och förlorar i hackiga marknader med snabba vändningar (2025,
hösten 2026). Instrumentlistan är vald i efterhand (överlevnadsbias). Ett likaviktat köp-och-
behåll av samma aktier gav cirka 22 % per år, och den siffran är alltså också uppblåst.

## Ändringar i strategin (config.json → `strategy`)
- **Långsam trend i kärnan:** pris mot 200-dagars glidande medelvärde och avstånd till
  52-veckorshögsta. Den gav tydligast signal in-sample. Korta momentum (5–60 dagar) bidrog
  inte och har vikt 0.
- **Nyheter lutar bara:** betyg = prisbetyg + 0,2 × nyheter + 0,05 × makro. Ett köp kräver
  att prisbetyget ensamt är minst 0,3.
- **Riskbaserad storlek:** 3 % risk per position delat med stoppavståndet (4,5 × ATR), som
  mest 20 % per position. Volatila aktier får mindre positioner.
- **ATR-stopp** (4,5 ATR) och trailing stop i stället för fasta 7 % och 10 %. Positioner som
  öppnats före ändringen använder dagens ATR.
- **Ingen blankning av enskilda aktier eller råvaror.** Båda förlorade tydligt in-sample.
  Valutapar kan fortfarande blankas, och inversa ETF:er ger kort exponering.
- **Marknadsregim:** om färre än 40 % av aktierna ligger över sitt 200-dagarssnitt halveras
  nya köp, och hävstångs-ETF:er köps inte.
- **Mot spridning och onödig handel:** högst 2 innehav per korrelerad grupp (halvledare,
  krypto, olja med flera), aldrig lång och kort i samma grupp, ingen återköp av samma
  instrument inom 72 timmar efter en sälj, högst 3 nya köp per körning och inga köp de
  första och sista 30 minuterna av en börsdag.
- Funktioner som finns men är avstängda eftersom de försämrade backtesten: broms vid
  drawdown, maximal innehavstid för hävstångs-ETF:er och RSI-dämpning.
