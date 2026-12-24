# Manual Desk: AI മാർക്കറ്റ് അനാലിസിസ് + മാനുവൽ Paper Trading

തീയതി: 24 Dec 2026. സ്ഥിതി: പ്ലാൻ മാത്രം, കോഡ് എഴുതിയിട്ടില്ല. ഇത് പഴയ `daily-desk-plan`-ന് പകരമാണ്.

## 1. ഷംസീർ തീരുമാനിച്ചത്

- പേര് **Manual Desk**. മെനു: Intraday, Swing, Portfolio, **Manual**. മറ്റുള്ളവയിൽ നിന്ന് പൂർണ്ണമായി വേറെ.
- **സ്വിംഗ് ആണ് പ്രധാനം.** Manual Desk-ലെ ഇൻട്രാഡേ ഭാവിയിൽ.
- Strategy അടിസ്ഥാനത്തിലല്ല: ഒരു മനുഷ്യൻ അന്നത്തെ മാർക്കറ്റ് നോക്കി തിരഞ്ഞെടുക്കുന്നതുപോലെ **AI തിരഞ്ഞെടുക്കും**.
- Capital **₹5 ലക്ഷം**, Settings പേജിൽ നിന്ന് മാറ്റാം (10 / 20 ലക്ഷം, 1 കോടി, അല്ലെങ്കിൽ ഏത് തുകയും).
- Paper trade ഷംസീർ **Submit & Approve** അമർത്തുമ്പോൾ മാത്രം.

## 2. സത്യങ്ങൾ

- ഈ picks ലാഭകരമാണെന്ന് തെളിവില്ല. ഏത് സ്റ്റോക്ക് കയറും എന്ന് AI-ക്ക് ഉറപ്പായി അറിയില്ല; അത് ഒരു അഭിപ്രായമാണ്.
- AI തിരഞ്ഞെടുപ്പ് backtest ചെയ്യാൻ പറ്റില്ല (പഴയ വാർത്തയും ഫലവും model-ന് അറിയാമായിരിക്കും). Forward paper ഫലം മാത്രം തെളിവ്.
- Cash market-ൽ overnight SHORT പറ്റില്ല. ദുർബല സ്റ്റോക്കുകൾ **Likely weak / Avoid** ലിസ്റ്റിൽ മാത്രം.
- ബ്രോക്കറിലേക്ക് ഓർഡർ പോകുന്ന വഴി ഉണ്ടാകരുത്.

## 3. AI എങ്ങനെ തിരഞ്ഞെടുക്കും

**ഘട്ടം 1: കോഡ് വസ്തുതകൾ ഒരുക്കും.** Watchlist-ലെ ~506 സ്റ്റോക്കുകളിൽ നിന്ന് (section 5A) liquidity / ASM / GSM / ഡാറ്റ പ്രശ്നം ഉള്ളവ ഒഴിവാക്കി, പല കോണുകളിൽ നിന്ന് ~40 പേരെ എടുക്കും: വാർത്ത വന്നവ, ശക്തമായ sector, relative strength, volume കുതിപ്പ്, high-ന് അടുത്ത്, pullback, ദുർബലമായവ. ഓരോന്നിനും fact sheet: വില, trend, DMA, ATR, volume, support / resistance levels (ഓരോന്നിനും ID), results തീയതി, filings.

**ഘട്ടം 2: AI ട്രേഡറെപ്പോലെ ചിന്തിക്കും.** മാർക്കറ്റ് കാഴ്ചപ്പാട് → ശക്തവും ദുർബലവുമായ sector → 40-ൽ നിന്ന് പരമാവധി 5 പേർ. ഓരോന്നിനും: എന്തുകൊണ്ട്, എന്തുകൊണ്ട് തെറ്റാം, എപ്പോൾ വാങ്ങണം, ഏത് level-ൽ entry / SL / target, എത്ര ദിവസം, ഉറപ്പ് (High / Medium / Low), source link-കൾ. **"ഇന്ന് ഒന്നും വാങ്ങേണ്ട" എന്നത് സാധുവായ ഉത്തരമാണ്.**

**ഘട്ടം 3: കോഡ് പരിശോധിക്കും.** AI വില എഴുതില്ല; fact sheet-ലെ level ID തിരഞ്ഞെടുക്കുകയേ ഉള്ളൂ. SL ദൂരം 1-3 ATR, reward ≥ 1.5R (charges കഴിഞ്ഞ്), liquidity, allocation എന്നിവ പാലിക്കാത്ത idea തള്ളും, കാരണം കാണിക്കും.

വാർത്ത അവിശ്വസനീയമായ input ആണ്: AI-ക്ക് web search മാത്രം, action tool ഇല്ല; output JSON schema-യിൽ validate ചെയ്യും. Model, prompt version, fact sheet എന്നിവ ഓരോ idea-യോടൊപ്പം സൂക്ഷിക്കും. AI പരാജയപ്പെട്ടാൽ fact sheet മാത്രം കാണിക്കും, picks ഇല്ല.

## 4. സമയക്രമം (IST)

| എപ്പോൾ | ജോലി |
|---|---|
| ശനി | **Weekly List**: 15-20 watchlist, entry / SL / target സഹിതം |
| ദിവസവും 6:30 PM | **Daily Analysis**: watchlist **Buy ready / Wait / Remove**, പുതിയ picks, holdings **Hold / Book 50% / Exit** |
| ദിവസവും 8:40 AM | **Morning Brief**: global cues, രാത്രിയിലെ വാർത്ത; picks / holdings-നെ ബാധിക്കുന്നുണ്ടോ |

Holding കാലം 5-15 ട്രേഡിംഗ് ദിവസം.

## 5. ഡാറ്റ

| എന്ത് | എവിടെ നിന്ന് | സ്ഥിതി |
|---|---|---|
| Daily candles, NIFTY, VIX | Upstox (`market_candles`) | ഉണ്ട് |
| Results calendar, split / bonus | `results_calendar.py`, `corporate_events` | ഉണ്ട് |
| Filings (orders, pledge, rating, penalty) | NSE corporate announcements | പുതിയത് |
| FII / DII, bulk / block deals | NSE | പുതിയത് |
| ASM / GSM / T2T | NSE | പുതിയത് |
| US / Asia, GIFT Nifty, crude, USDINR, RBI, sector വാർത്ത | Claude web search (domain ലിസ്റ്റ്) | പുതിയത് |
| ഫണ്ടമെന്റൽ (വളർച്ച, കടം, ROE, pledge) | മാസത്തിൽ CSV upload | പുതിയത് |

NSE endpoint-കൾ NAS `api`-ൽ നിന്ന് കിട്ടുമോ എന്ന് Phase 1-ൽ ആദ്യം പരിശോധിക്കണം. കിട്ടാത്ത source brief-ൽ വ്യക്തമായി കാണിക്കണം.

## 5A. Universe: 500 സ്റ്റോക്കുകൾ

Saved watchlist (24 Dec: 506) നേരിട്ട് വായിക്കുക, അതിനാൽ watchlist മാറിയാൽ ഇതും മാറും. Settings-ൽ NIFTY 200 / Watchlist തിരഞ്ഞെടുക്കാം.

24 Dec-ന് പരിശോധിച്ചത് (`watchlist.py`, `candle_coverage.py`):
- 1-മിനിറ്റ് candles: 507 instruments, 30 സെഷനും പൂർണ്ണം.
- Daily candles: ~200-ന് രണ്ട് വർഷം; ബാക്കി ~300-ന് ഏകദേശം ഒക്ടോബർ 2026 മുതൽ മാത്രം. 200 DMA-യ്ക്കും 52-week high-നും പോരാ.

വേണ്ട പണി (Phase 1):
1. ~300 സ്റ്റോക്കിന് 2 വർഷത്തെ daily candle **ഒറ്റത്തവണ backfill**: Manual › Data-യിലെ ബട്ടൺ, NAS API-ൽ, weekday 9:00 AM - 3:35 PM ഒഴികെ (research VM-ന്റെ database login-ന് `market_candles` വായിക്കാനേ പറ്റൂ; swing desk-ന്റെ ഇപ്പോഴത്തെ fetch-ഉം ഇങ്ങനെയാണ്). `swing_tools` backfill ഇപ്പോൾ NIFTY 200 മാത്രം എടുക്കും.
2. ദിവസവും 500-നും daily candle വരുന്നുണ്ടോ എന്ന പരിശോധന; ഇല്ലാത്തവ അന്ന് ഒഴിവാക്കി എണ്ണം കാണിക്കുക.
3. Sector: `top_traded_500.csv`-ൽ Industry ഇല്ല. NSE-യുടെ NIFTY 500 ലിസ്റ്റിൽ നിന്ന് ചേർക്കുക; ഇല്ലാത്തത് "Unknown" എന്ന ഒറ്റ sector ആയി പരിധിയിൽ കണക്കാക്കുക.
4. ബാക്കി ~300-നും split / bonus പരിശോധന.

500-ഉം AI-ക്ക് അയയ്ക്കില്ല: കോഡ് ദിവസവും എല്ലാം പരിശോധിച്ച് ~40 പേരെ (Settings-ൽ 20-60) മാത്രം. അതിനാൽ 200-ൽ നിന്ന് 500 ആക്കിയാൽ AI ഉപയോഗം കാര്യമായി കൂടില്ല.

## 6. Capital-ഉം allocation-ഉം

എല്ലാം **ശതമാനത്തിൽ**; capital മാറ്റിയാൽ തനിയെ മാറും. ഇവ തുടക്ക നിർദ്ദേശങ്ങൾ, എല്ലാം Settings-ൽ മാറ്റാം.

| നിയമം | % | ₹5 ലക്ഷം | ₹10 ലക്ഷം | ₹20 ലക്ഷം | ₹1 കോടി |
|---|---|---|---|---|---|
| ഒരു trade-ലെ risk | 0.75% | 3,750 | 7,500 | 15,000 | 75,000 |
| ഒരു സ്റ്റോക്കിൽ പരമാവധി | 20% | 1,00,000 | 2,00,000 | 4,00,000 | 20,00,000 |
| ഒരു sector-ൽ പരമാവധി | 30% | 1,50,000 | 3,00,000 | 6,00,000 | 30,00,000 |
| എല്ലാ open trades-ന്റെയും ആകെ risk | 4% | 20,000 | 40,000 | 80,000 | 4,00,000 |
| മാസ നഷ്ടം ഇത്രയായാൽ പുതിയ entry നിർത്തും | 6% | 30,000 | 60,000 | 1,20,000 | 6,00,000 |

- പരമാവധി open positions: 7.
- മാർക്കറ്റ് അനുസരിച്ച് ആകെ നിക്ഷേപം: ശക്തം 90%, range 50%, ദുർബലം 20%. ബാക്കി cash.
- ഒരു ഓർഡർ സ്റ്റോക്കിന്റെ ശരാശരി ദിവസ വ്യാപാരത്തിന്റെ 1%-ൽ കൂടരുത് (വലിയ capital-ൽ പ്രധാനം).
- Quantity = risk ₹ ÷ (entry − SL), മുകളിലെ എല്ലാ പരിധികളിലും ഏറ്റവും ചെറുത്. ഉദാ: entry ₹500, SL ₹480 → 3,750 ÷ 20 = 187 shares = ₹93,500 (18.7%).
- Capital മാറ്റിയാൽ പുതിയ trades-ന് മാത്രം ബാധകം.

## 7. Holdings നിയമങ്ങൾ

നിലവിലുള്ള swing കോഡ് (`advance_open`, `trail_level`, `results_due`) വീണ്ടും ഉപയോഗിക്കുക:

SL തൊട്ടാൽ Exit; 2R-ൽ പകുതി book, SL entry-യിലേക്ക്; പിന്നെ EMA20 / 10-ദിവസ low-യ്ക്ക് താഴെ close ചെയ്താൽ Exit; 12-15 ദിവസം കഴിഞ്ഞാൽ Exit; results 3 ദിവസത്തിനകമെങ്കിൽ Exit; വലിയ മോശം വാർത്ത **Review**; ബാക്കി Hold. SL താഴേക്ക് മാറ്റില്ല. ആദ്യ target 2R ആയിരിക്കും; AI-യുടെ resistance level അതിന് താഴെയാണെങ്കിൽ കാർഡിൽ മുന്നറിയിപ്പ്.

ഇവ ഷംസീറിന് **നിർദ്ദേശമായി** കാണിക്കും. SL / target ticket-ൽ ഇട്ടിട്ടുണ്ടെങ്കിൽ paper engine അവ തനിയെ നടപ്പാക്കും; ബാക്കി exit-കൾ ഷംസീർ അമർത്തണം.

ബ്രോക്കറിൽ സ്വയം വാങ്ങിയവ ഫോമിൽ ചേർക്കാം. അവയ്ക്ക് stop loss (GTT) ബ്രോക്കറിൽ തന്നെ ഇടണം: ആപ്പ് ദിവസത്തിൽ ഒരിക്കലേ പരിശോധിക്കൂ.

## 8. UI: "Manual" മെനു

`apps/web/lib/navigation.ts`-ൽ പുതിയ area-യും workspace-ഉം `manual`:

| Tab | ഉള്ളടക്കം |
|---|---|
| Today | മാർക്കറ്റ് അവസ്ഥ, sector-കൾ, വാർത്ത, Likely strong / Likely weak |
| Ideas | Idea കാർഡുകൾ (എപ്പോൾ, എത്രയ്ക്ക്, qty, തുക, capital-ന്റെ %, SL, target, കാരണം, risk, links) + **Paper Ticket** ബട്ടൺ |
| Watchlist | Buy ready / Wait / Remove |
| Holdings | Paper + സ്വയം ചേർത്തവ, Hold / Book / Exit, P&L |
| Orders | Paper ഓർഡറുകളും ചരിത്രവും |
| Scorecard | എല്ലാ ideas-ന്റെയും ഫലം |
| Settings | താഴെ |

**Paper Ticket:** ബട്ടൺ → നിറഞ്ഞ ഫോം (MARKET / LIMIT / trigger, qty, SL, target) → risk, തുക, charges തത്സമയം → Review → **Submit & Approve**. സ്വന്തമായി symbol തിരഞ്ഞും ഇടാം. വലിയ PAPER ബാഡ്ജ്.

**Settings പേജ്:** capital (5 / 10 / 20 ലക്ഷം / 1 കോടി ബട്ടണുകളും സ്വന്തം തുകയും), section 6-ലെ എല്ലാ %, positions എണ്ണം, പരമാവധി ideas, holding ദിവസം, AI model, മാസ ചെലവ് പരിധി, web search ഓൺ / ഓഫ്, news domain ലിസ്റ്റ്, സമയങ്ങൾ, Telegram, desk ഓൺ / ഓഫ്.

## 9. Backend

- സ്വന്തം table-കൾ: `manual_briefs`, `manual_ideas`, `manual_news`, `manual_orders`, `manual_fills`, `manual_positions`. Intraday / swing table-കളിൽ ഒന്നും എഴുതില്ല. **Alembic migration വേണം, അനുമതി ആവശ്യം.** Settings `application_settings`-ൽ.
- `app/services/manual_desk/`, `api/routes/manual_desk.py`. `api` container-ലെ scheduler-ൽ ഓടും; scanner-worker-ൽ ഒന്നും ചേർക്കില്ല.
- Fill: സ്വിംഗ് daily candle-ൽ, `swing_backtest`-ലെ നിയമങ്ങൾ (gap-ൽ open വില; SL-ഉം target-ഉം ഒരേ ദിവസമെങ്കിൽ SL ആദ്യം). Submit ചെയ്തതിന് ശേഷമുള്ള candle-ൽ മാത്രം fill. Delivery charges.
- ടെസ്റ്റ്: `manual_desk` ഒരു broker order / live module-ഉം import ചെയ്യുന്നില്ല.

## 10. AI access-ഉം ചെലവും

**തീരുമാനം (24 Dec): ഇപ്പോൾ Pro subscription + Sonnet; ആവശ്യമെങ്കിൽ പിന്നീട് API.** Settings-ൽ രണ്ട് തിരഞ്ഞെടുപ്പ്: **Connection** (Claude subscription / API) , **Model** (Sonnet default, Opus, Haiku). മാറ്റം അടുത്ത run മുതൽ; ഓരോ idea-യിലും model രേഖപ്പെടുത്തും.

*Subscription വഴി (ഇപ്പോൾ):*
- `manual-ai-worker` എന്ന ചെറിയ container, VM 160-ൽ (broker credentials ഇല്ലാത്ത host). മാറ്റം വരുത്താത്ത `claude` CLI ഓടിക്കും: `claude -p --model <settings> --tools "WebSearch" --allowedTools "WebSearch" --output-format json --json-schema ... --max-turns N --no-session-persistence`, ശൂന്യ ഫോൾഡറിൽ. `--bare` പാടില്ല (subscription login വായിക്കില്ല).
- Login: ഷംസീർ `claude setup-token` ഓടിച്ച് token VM-ലെ env ഫയലിൽ (600) **സ്വയം** ഇടും. ആപ്പിന്റെ UI / database token ചോദിക്കുകയോ സൂക്ഷിക്കുകയോ ചെയ്യരുത്. ഒരു വർഷം കഴിഞ്ഞ് പുതുക്കണം; UI-ൽ "Connected / Failed / Limit reached" മാത്രം. `ANTHROPIC_API_KEY` അതേ environment-ൽ ഉണ്ടാകരുത് (അതിന് മുൻഗണന കിട്ടും).
- Subscription login **ഷംസീറിന്റെ സ്വന്തം ഉപയോഗത്തിന് മാത്രം**. ആപ്പ് മറ്റൊരാൾ ഉപയോഗിച്ചാൽ API നിർബന്ധം (https://code.claude.com/docs/en/legal-and-compliance).
- Limit തീർന്നാൽ: 30 മിനിറ്റ് ഇടവിട്ട് 3 തവണ ശ്രമിക്കും; എന്നിട്ടും ഇല്ലെങ്കിൽ Telegram-ൽ അറിയിക്കും, "ഇന്ന് AI picks ഇല്ല". പഴയ picks പുതിയതായി കാണിക്കില്ല. UI-ൽ **Run again** ബട്ടൺ.
- ഉപയോഗം കുറയ്ക്കാൻ: 6:30 PM ഒരു പ്രധാന run, 8:40 AM ചെറിയ run, ശനി ഒരു run. `is_error`, `structured_output` പരിശോധിക്കണം.
- Phase 2 തുടക്കത്തിൽ ഒരു യഥാർത്ഥ run Pro limit-ന്റെ എത്ര എടുക്കുന്നു എന്ന് അളക്കണം.

*API വഴി (പിന്നീട്):* `anthropic` Python SDK; Sonnet 5.6 $2 / $10, Opus 5.6 $4 / $20 per 1M tokens, web search $10 / 1,000. ഊഹം: മാസം ~$20 (Sonnet), ~$33 (Opus). രണ്ടിനും ഒരേ prompt, schema, പരിശോധന: `AnalysisProvider` interface.
- **Max / Ultra / Team plan-ൽ മാസ API credits ഉണ്ട്** (Max $100, Ultra $200); claude.ai › Settings › Billing-ൽ claim ചെയ്ത് Console organization-ലേക്ക് link ചെയ്യണം. Pro-യിൽ ഇല്ല (ഷംസീറിന്റെ plan Pro ആണ്). (https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers)
- API key ഷംസീർ തന്നെ Settings-ൽ നൽകും; encrypted; ഒരിക്കലും log ചെയ്യില്ല. Console-ൽ spend limit കൂടി വെക്കണം.

## 11. Scorecard

- **എടുത്താലും ഇല്ലെങ്കിലും** ഓരോ idea-യും track ചെയ്യും, charges കഴിഞ്ഞുള്ള R.
- വേറെ വേറെ: AI ideas / ഷംസീർ എടുത്തവ / സ്വന്തം ideas. താരതമ്യം: NIFTY, അതേ 40-ൽ നിന്നുള്ള random picks, നിലവിലുള്ള swing desk.
- വിലയിരുത്തൽ: കുറഞ്ഞത് 3 മാസവും 100 triggered ideas-ഉം. Prompt / model മാറിയാൽ പുതിയ version, പുതിയ എണ്ണം.

## 12. ഘട്ടങ്ങൾ (ഓരോന്നും പ്രത്യേക PR)

| Phase | ഉള്ളടക്കം |
|---|---|
| 1 | Migration, Manual മെനു, Settings പേജ്, data collectors |
| 2 | Fact sheet, AI അനാലിസിസ്, Today / Ideas / Watchlist, idea tracking |
| 3 | Paper Ticket, Orders, Holdings |
| 4 | Scorecard, Telegram, ഫണ്ടമെന്റൽ CSV |
| 5 (ഭാവി) | Manual Desk ഇൻട്രാഡേ (9:30 check, 1-മിനിറ്റ് fill, SHORT) |

## 13. തീരുമാനങ്ങൾ (ഷംസീർ, 24 Dec 2026)

1. `manual_*` table-കൾക്കുള്ള Alembic migration: **അനുവദിച്ചു** (നിലവിലുള്ള table-കളിൽ മാറ്റമില്ല).
2. AI: **Pro subscription, Sonnet**, model UI-ൽ നിന്ന് മാറ്റാം, API പിന്നീട്.
3. Section 6-ലെ allocation %: **അംഗീകരിച്ചു**.
4. Universe: 500 (watchlist) ആണ് നിർദ്ദേശം; ഷംസീർ review കഴിഞ്ഞ് 24 Dec-ന് അംഗീകരിച്ചു; ഘട്ടം 1 തുടങ്ങി.

## 14. പണിയുമ്പോഴുള്ള നിയമങ്ങൾ

- `CLAUDE.md` മുഴുവനും. Order placement, live risk gates, protective stop തൊടരുത്.
- `origin/main`-ൽ നിന്ന് പുതിയ branch, സ്വന്തം worktree. `claude/desk-settings` checkout-ലെ commit ചെയ്യാത്ത മാറ്റങ്ങൾ തൊടരുത്.
- ടെസ്റ്റ് `scripts/run-tests.sh` വഴി മാത്രം; deploy ഷംസീറിന്റെ അനുമതിയോടെ.
- 2027 holiday ലിസ്റ്റ് ആപ്പിൽ confirm ചെയ്തില്ലെങ്കിൽ ജനുവരി മുതൽ ട്രേഡിംഗ്-ദിവസ ജോലികൾ ഓടില്ല.
