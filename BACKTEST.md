# Backtest – vad som ändrades och varför

Körs med `python -m bot.backtest [--write]` (resultat i `docs/data/backtest.json`).
Dagliga kurser 2022-01-03 → 2026-12-03, samma strategi- och mäklarkod som boten. Signal vid
dagens stängning, affär vid nästa dags öppning med courtage, valutaavgift, CFD-spread,
slippage, blankningsränta och (nytt) 6 % ränta på belåning. Stoppen simuleras intradag.
Nyheter = 0. Parametrar väljs på de första 60 % (till 2024-12-12), resten är orört test.

## December 2026: bredare stopp (5,5 × ATR)

Testat 2026-12-08 med avgifter för Avanza Small, 6 innehav och 4,5 % risk per position.
Avkastning per år (CAGR), hela perioden 2022-01 → 2026-12-07:

| Stopp och trailing stop | 4,5 ATR (förut) | 5 | **5,5 (nu)** | 6 | 7 | 8 |
|---|---|---|---|---|---|---|
| Hela perioden, CAGR / max DD | +13,9 % / −31 % | +25,8 % / −31 % | **+26,1 % / −24 %** | +20,3 % / −34 % | +15,4 % / −27 % | +15,7 % / −34 % |
| Out-of-sample, CAGR / Sharpe | +24,8 % / 0,90 | +15,9 % / 0,66 | **+33,6 % / 1,14** | +28,2 % / 1,00 | +12,2 % / 0,58 | +23,5 % / 0,91 |

Index samma period: OMXS30 +6,7 %/år, S&P 500 i SEK +12,0 %/år.
Ett bredare stopp låter vinnare löpa och ger färre affärer, och courtaget blev cirka 23 000 kr mot 30 000 kr.
Alla värden 5–8 slår 4,5 över hela perioden, och 5,5 ligger mitt i det bästa området.
Obs: out-of-sample-delen användes i jämförelsen, så den är inte längre helt orörd.
Resultaten hoppar mellan närliggande värden, vilket visar hur mycket slumpen påverkar.

Testat och inte infört: sektorgräns (max 2 eller 3 per sektor), minsta köpstorlek (2 000–5 000 kr),
fler innehav, mer risk per position, 200 % bruttoexponering, större hävstångs-ETF:er,
lägre köpgräns, inget regimfilter, momentumvikt 0,3, snävare trailing stop (3 ATR).
Alla gav lägre avkastning eller större fall.

## Resultat (CAGR / max drawdown / Sharpe)

| | In-sample 2022–2024 | Out-of-sample 2024-12 → 2026-12 | Hela perioden |
|---|---|---|---|
| Strategin, gamla listan (97 instrument) | +26,7 % / −17 % / 1,34 | −3,5 % / −30 % / −0,01 | +13,6 % / −30 % / 0,69 |
| **Strategin, nya listan (507 instrument)** | **+15,4 % / −22 % / 0,78** | **+28,9 % / −24 % / 1,06** | **+20,7 % / −24 % / 0,90** |
| OMXS30 (prisindex) | +1,8 % / −27 % / 0,19 | +14,5 % / −21 % / 0,89 | +6,7 % / −27 % / 0,46 |
| S&P 500 i SEK | +15,5 % / −15 % / 0,78 | +7,4 % / −26 % / 0,45 | +12,2 % / −26 % / 0,65 |

Strategiparametrarna är oförändrade. Skillnaden kommer från den bredare listan
(S&P 500, STOXX 600 och nordiska large/mid caps). Den gamla listan var handplockad i
efterhand, och siffran för den är därför mindre pålitlig. Den nya listan innehåller dagens
indexbolag och har också överlevnadsbias, men mindre. (Siffran −10,6 % i förra versionen
kom från en äldre kodversion. Samma kod på den gamla listan ger i dag −3,5 %.)

## Testat men inte påslaget

Funktionerna finns i koden och styrs i `config.json`, men de förbättrade inte
riskjusterad avkastning out-of-sample på den nya listan.

**12-1-momentum som tvärsnittsfaktor** (`weights.xs_mom`): avkastningen från t−252 till t−21
delat med volatiliteten och rankat över hela listan. Sharpe:

| vikt xs_mom | 0 | 0,25 | 0,5 | 1,0 |
|---|---|---|---|---|
| In-sample | 0,75 | 0,60 | 0,94 | 1,03 |
| Out-of-sample | **1,09** | 0,68 | 0,47 | 0,10 |

Samma mönster med 6 och 12 innehav (6: OOS 0,85 → 0,17, 12: 0,80 → 0,65). Faktorn hjälper
2022–24 men förlorar 2025–26. På den gamla listan såg den bra ut out-of-sample, men det
berodde på att vinnarna valts i efterhand. Avstängd.

**Volatilitetsmål för portföljen** (`vol_target_pct`): bruttoexponeringen sätts så att
förväntad volatilitet blir målet, mellan 30 % och 150 % (belåning tillåts då). Volatiliteten
skattas per instrument som max(20d, 60d) med en konstant korrelation på 0,5. Effekt på
OOS (Sharpe / Calmar / max DD):

| | av | 20 % | 25 % | 30 % |
|---|---|---|---|---|
| OOS | 1,09 / 1,23 / −24 % | 0,92 / 0,86 / −15 % | 0,85 / 0,87 / −18 % | 0,99 / 1,07 / −19 % |
| In-sample Sharpe | 0,75 | 0,28 | 0,32 | 0,28 |

Drawdown blir lägre, men Sharpe och Calmar blir sämre både in- och out-of-sample. Att
minska befintliga innehav när volatiliteten stiger (`vol_target_trim`) var sämre i alla
test. Avstängt. När målet är påslaget räknas svag marknad (regimfiltret) som det minsta av
de två skalfaktorerna, inte som produkten, så att samma oro inte straffas två gånger.

**Gräns per sektor/bransch** (`max_per_sector`, `max_per_industry`, från universumets
"sector"/"industry"): bransch max 2 gav OOS Sharpe 0,87 mot 1,09. Avstängt. De
handgjorda korrelationsgrupperna (`max_per_group` = 2) gäller som förut.

## Drift med 500 instrument
- Dagliga kurser sparas i `data/cache/daily.csv` (cirka 7 MB, 300 handelsdagar, bara
  avslutade dagar). Cachen fylls på en gång per UTC-dygn med senaste månaden. En aktie
  laddas om helt om historiken har ändrats med mer än 0,5 % (split eller utdelning), och
  allt laddas om var 30:e dag. Filen committas med `data/`. Den är vanlig CSV sorterad på
  datum, så git sparar bara den nya raden per dag. Saknas filen laddas allt ner igen
  (cirka 15 s).
- Intradagskurser hämtas bara för öppna marknader och nuvarande innehav. Föregående
  stängning tas från cachen, så den separata nedladdningen av dagliga kurser behövs inte.
- En körning med 507 instrument tar cirka 16 s utan cache och 5–6 s med cache.
