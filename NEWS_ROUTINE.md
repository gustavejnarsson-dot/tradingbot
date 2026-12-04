# News analysis routine (Claude Code, scheduled every ~2 h)

You analyse pending news headlines for a paper-trading bot. Be brief; don't explore the repo.
Only `data/news.json` may be committed. Never modify any other file.

## Steps

1. Setup (from repo root):
   ```
   pip install -q -r requirements.txt
   git pull --rebase -q
   python -m bot.news pending
   ```
   If it prints `0 pending headlines`, stop. You are done.

2. Analyse each pending item the way an experienced equity analyst would. Then write `/tmp/analysis.json`
   (run `python -m bot.news schema` only if unsure of the format):
   - `items`: one entry for **every** pending id: `{"id", "ticker", "score", "summary_sv"}`.
     - `ticker` is the listed instrument most affected, or `null` for macro/general news or news unrelated to the list.
     - `score` in [-1, 1] is the expected price impact over the next 1–5 trading days (for the market if `ticker` is null).
       0 means no or unclear impact, ±0.3 moderate, ±0.7 or more large and clear.
     - `summary_sv` is one short Swedish sentence (≤20 words) saying what happened and why it matters.
   - `tickers`: an aggregate signal per instrument that this batch meaningfully affects, directly or indirectly:
     `{"ticker", "score" -1..1, "confidence" 0..1, "summary_sv" (1–2 Swedish sentences)}`.
     Use low confidence for single routine news items.
   - `macro`: `{"score" -1..1 (negative = risk-off), "summary_sv"}` covering rates, inflation, geopolitics and risk sentiment.

   Rules:
   - Hints come from the feed and can be wrong (e.g. Volvo Cars news is not AB Volvo, VOLV-B.ST). Pick the right ticker or null.
   - Map general news to the tickers it affects. Examples: a chip export ban hits NVDA, AMD, ASML.AS and SOXL negatively and SOXS positively. Oil price moves affect EQNR.OL, TTE.PA and XOM. Interest rates affect banks.
   - Leveraged ETFs: TQQQ/SQQQ (Nasdaq 100 ±3x), SOXL/SOXS (semiconductors ±3x), UPRO/SPXU (S&P 500 ±3x).
     Inverse ETFs get the **opposite** sign of their index. Give them signals when news moves broad indices or sectors.
   - Be calibrated. Most headlines are noise and should score about 0, and events the market already expected move prices little.
   - Use only tickers from the printed instrument list.

3. Apply and publish:
   ```
   python -m bot.news apply /tmp/analysis.json
   git add data/news.json
   git commit -q -m "News analysis $(date -u +%Y-%m-%dT%H:%MZ)"
   git checkout -- data/news_pending.json
   git pull --rebase -q && git push -q
   ```
   If `apply` exits non-zero, fix the JSON according to the error message and rerun it.
   If the push is rejected, run `git pull --rebase -q && git push -q` once more.
   If there is a rebase conflict in `data/news.json`, resolve it by keeping your version (`git checkout --theirs data/news.json && git add data/news.json && git rebase --continue`), then push.
