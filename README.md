# Setup Guard

A free robot that lives on GitHub. Every hour it checks your markets
against your Varis checklist and messages you on **Telegram** (with a chart)
and **WhatsApp** (short text) when a setup moves forward or is READY.

Your laptop can be off. You only need your phone online to get the message.

It never places trades. It only watches and tells you.

---

## What it checks (your rulebook, in order)

| Rule | What the guard looks for | Timeframe |
|---|---|---|
| 1 | Identify the last Daily price-action leg as higher-timeframe context. | Daily |
| 2 | Read external structure and check alignment with the Daily leg. Ignore small internal swings. Breaks require a **body close** beyond a confirmed external swing. Use 6H, then 8H only if 4H structure is unclear. | 4H (6H/8H fallback) |
| 3 | Mark the latest external BOS on the selected structure timeframe and define the current trading range from its origin swing through the low/high made after the break. | 4H (6H/8H fallback) |
| 4 | Find the 4H order block that led to the break. Refine to a contained 1H order block when available; a small, nearby 1H FVG may join only during that refinement. Never refine below 1H. | 4H → 1H |
| 5 | Price returns into the zone. | 15m |
| 6 | Liquidity sweep, then validation of the move that fed the sweep. | 15m |
| 7 | Failure to swing, then change in state of delivery (body close beyond the failed swing's origin). | 15m |
| 8 | Entry block (FVG or order block from the CISD leg), stop, targets and risk plan. A sweep alone is not a reversal. | 15m |

## Your entry sequence: no levels until price is back in the 15m POI

Entry, stop loss and take profit come only after all of this, in order:

1. Price enters your higher-timeframe zone (POI).
2. First mitigation.
3. Price comes back and sweeps that first mitigation.
4. Failure to swing on the 15-minute.
5. Change in state of delivery (CISD) on the 15-minute.
6. A new 15-minute POI forms from the CISD move.
7. Price comes back into that new 15-minute POI. Only now: entry, stop loss, take profit.

Before step 7 the alerts, the chart and the chat bot only say which step it's on and
what to wait for. `strict_entry_sequence: true` in config.yml keeps it this way; the
30-minute sweep, the 1-hour accumulation entry and the BOS-origin shortcut then show as
notes only.

## Second entry type: accumulation and distribution (Varis)

Steps 5-9 are one way in. Varis teaches a second one: inside the zone, price goes
sideways on the 1-hour (equal highs and equal lows), then a candle body closes out
of that range in your direction. The bot then marks READY with the entry at the
nearest order block inside the range and the stop past the whole range.

## Stop loss with room, and spread (Varis)

"No more tight stop loss." The stop sits past the high (low) that took the
liquidity, plus 0.1 of a 4-hour ATR of room, plus the live spread from the Deriv
feed. READY alerts also show a safer stop that covers the whole zone, with its
reward, so you can choose. Lot size always follows the stop you see.

## Every zone, every timeframe (Varis)

- **Order blocks first:** a zone starts with the 4H order block (the last opposite candle before the
  move that broke structure) and is refined on 1H. A nearby 1H fair value gap joins only
  during refinement, only when it is small (no bigger than half the refined order block). Fair value gaps
  are zones on their own only when price moved impulsively with no swing structure.
- **Inside premium/discount, never the whole half:** the whole zone must sit in
  premium (sells) or discount (buys), and be no taller than a third of the range.
- **Stronger order blocks:** one that swept liquidity is marked 💪 and listed first.
- **Big gaps:** a fair value gap too big to join the order block is shown as a place
  to watch for a reaction; the entry zone stays the order block.
- **Supply and demand zones** (a base of small candles before a strong move) are the
  second choice: the bot only watches one when no order block works.
- **Every zone:** the bot lists every POI inside the last break-of-structure leg,
  nearest to price first. It watches the nearest one for the confirmation. If price breaks through a
  zone with no confirmation, it moves on to the next zone and tells you.
- **Timeframes:** Daily for direction, 4-hour for external structure and zone source,
  1-hour to sharpen the zone, 15-minute for the confirmation.
- **6-hour and 8-hour:** used only when the 4-hour has no clear structure. They are
  built from 1-hour candles, so every price source gives the same charts.
- **30-minute:** after price reaches the zone, the sweep can show on the 15-minute or
  the 30-minute. The bot checks both and says which one.

## Liquidity assessment

The bot maps equal highs/lows, the previous Daily high/low, and recent major swing
highs/lows. It marks each target as High, Moderate, Low or Invalidated based on
observable Daily context, selected higher-timeframe structure, nearer internal
liquidity, recent delivery and opposing displacement. These labels are qualitative,
not numerical probabilities. The first version does not map session highs/lows.
For execution, first-mitigation liquidity remains the default: after price enters the
POI, wait for a fresh 15-minute swing formed at or after the first touch to be swept,
then wait for the break that validates it. If price instead takes the swing that
originated the latest BOS and closes back inside the OB, the bot treats that as the
sweep event, skips the validation break and moves directly to failure-to-swing, then
CISD and the entry block. Neither sweep alone is a reversal or entry signal.

## Prices: OANDA for supported forex/metals, Deriv fallback

The default is OANDA for markets it supports, matching the OANDA charts in the
reference examples. Add `OANDA_API_TOKEN` as a repository secret. Synthetics
and unsupported markets use Deriv; if the OANDA token is missing or a request
fails, that market also falls back to Deriv. Every alert names the feed used.
Set `data_source: deriv` to use Deriv as the default instead.

## Another MT5 broker (IC Markets, Exness, Goat Funded Trader) - optional, paid

Set `data_source: mt5` and the bot reads candles straight from your MT5 account
(IC Markets filled in; Exness and Goat Funded Trader ready to switch to), so
zones, entries and stops are your broker's own numbers. MT5 only runs on
Windows, so the GitHub robot reaches your account through **MetaApi.cloud**:

1. Sign up at metaapi.cloud and add your IC Markets MT5 login (account number,
   investor/read-only password, server name). Copy the account ID and your API token.
2. Add the secrets `METAAPI_TOKEN` and `METAAPI_ACCOUNT_ID`
   (and `METAAPI_REGION` if MetaApi puts the account outside new-york).
3. Check the symbol names in `config.yml` → `mt5` → `brokers` match your MT5 Market Watch.

Changing broker later (Exness, Goat Funded Trader): add that login on MetaApi,
change `METAAPI_ACCOUNT_ID`, and set `mt5` → `broker` to its name. No code change. Running the bot on a Windows PC/VPS with MT5
open instead? Set `connect: terminal` and it reads whatever account the app
is logged into.

If MetaApi isn't set up, the bot falls back to OANDA (if `OANDA_API_TOKEN`
is set) and then Deriv, and every alert says which feed it used.

## OANDA prices

For charts that use OANDA prices (e.g. `OANDA:XAGUSD`), the default is
`data_source: oanda`. OANDA doesn't open accounts for every country, so check
it accepts yours first.

1. Open a free OANDA demo (practice) account and create an API token in its account settings.
2. Add it as the secret `OANDA_API_TOKEN` (Settings → Secrets and variables → Actions).

Forex, metals and indices then come from OANDA with OANDA's candle times.
Deriv synthetics (Volatility 75, Step Index) and crypto still come from Deriv.
Every alert says which feed its prices came from.

## Chart check (the bot looks at the charts) - FREE with Gemini

When price reaches a zone, and again at CISD and READY, the guard draws the
Daily, 4H, 1H and 15m charts (zone, trading range, entry, stop, targets) and an
AI looks at the pictures against Varis's rules, like a second trader. The
alert then shows TAKE / WAIT / SKIP and the problems it saw.

- **Free (default): Google Gemini.** Get a free key in Google AI Studio (no
  card), then add it as the secret `GEMINI_API_KEY` (Settings → Secrets and
  variables → Actions → New repository secret). Google may use free-tier
  requests to improve its products; they are only chart pictures.
- **Paid, optional: Claude.** Add `ANTHROPIC_API_KEY` instead, or set
  `vision.provider: claude` when both keys are set.

No key = no check; alerts still go out as normal. Settings are under `vision`
in `config.yml`.

## Chat with your bot on Telegram (free)

Message your bot like a person: "how's gold looking?", "where's my stop on V75?",
"what's a CISD?", "how's my win rate?". It answers straight away (not on the
hour), with Google Gemini as its brain, Varis's rules, the last scan
(`latest.json`), your journal (`journal.csv`) and the same-feed price when
available (otherwise the last scanned price). It only
answers your own chat (`TELEGRAM_CHAT_ID`) and never places trades.
Send `status` for the last scan and `journal` for your results.

It runs on Cloudflare Workers' free plan (`worker/`). To put it live, add a
Cloudflare API token as the secret `CLOUDFLARE_API_TOKEN` (Cloudflare → My
Profile → API Tokens → Create Token → "Edit Cloudflare Workers"), then run
Actions → chat-bot. If your Cloudflare login has more than one account, also
add `CLOUDFLARE_ACCOUNT_ID`.

## Messages you get

Alerts are short blocks with a blank line between them: what it is, the zone,
the trade, the chart check, notes. Only **high probability** setups (trend and
structure agree) get their own alert. Other valid zones go in one short
**worth watching** list. Entry, stop loss and take profit appear (in the text and
on the chart) only after the sweep, failure to swing and CISD.

- 👀 approaching a zone
- 🟡 price is in the zone
- 🟠 CISD done, nearly ready
- 🟢 **READY**: entry, stop loss (with room and spread), a safer stop covering the whole zone, T1, T2, risk-to-reward, lot size + chart
- 🔵 price reached the entry block
- 🔴 zone or setup broken

Send your Telegram bot the word **status** at any time; within about an
hour it replies with every market and which step it is on.

---

## One-time setup (about 15 minutes, all free)

### 1. Telegram bot
1. In Telegram, search **@BotFather**, tap Start, send `/newbot`.
2. Give it any name, then a username ending in `bot` (e.g. `austin_setup_bot`).
3. BotFather sends a long **token**, like `7123456789:AAH...`. Copy it.
4. Open your new bot and press **Start** (it can't message you until you do).
5. Search **@userinfobot**, press Start. It replies with your **Id** (a number). Copy it.

### 2. WhatsApp (CallMeBot, free for personal use)
1. Open https://www.callmebot.com/blog/free-api-whatsapp-messages/ and save the
   phone number shown there to your contacts.
2. Send it this exact WhatsApp message: `I allow callmebot to send me messages`
3. It replies with your **apikey**. (No reply in 2 minutes? Try again after 24 hours.)

### 3. GitHub
1. Create a **Private** GitHub repository named `setup-guard`.
   Private repositories use GitHub Actions within the account's included
   minutes and storage; usage above the included quota may be charged.
   Keep passwords and API keys in Actions Secrets, never in the code.
2. Upload these files (or let Claude push them for you).
3. Go to **Settings → Secrets and variables → Actions → New repository secret**
   and add these four:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the token from BotFather |
| `TELEGRAM_CHAT_ID` | your Id from @userinfobot |
| `WHATSAPP_PHONE` | your WhatsApp number with country code, e.g. `+2349012345678` |
| `WHATSAPP_APIKEY` | the apikey from CallMeBot |

4. Open the **Actions** tab, enable workflows, click **Setup Guard → Run workflow**.
   Within a few minutes you get a test report on Telegram listing every market.

That's it. It now runs every hour on its own (change `SCAN_EVERY_MIN` at the top of `.github/workflows/guard.yml` to scan more often, e.g. 15).

---

## Changing things later

Edit `config.yml` on GitHub (pencil icon):
- `markets`: add or remove markets by name
- `manual_zones`: add your own zones (top, bottom, buy/sell)
- `alerts`: turn each message type on or off
- `account`: balance and risk %

## Teach the bot your way (lessons)

When an alert is almost right, swipe-reply to it on Telegram with your own chart
and a note, like "the zone should be this order block". The chat bot turns it
into a short lesson (pair, timeframe, what was wrong, the rule to follow) and
saves it in free Cloudflare KV storage. If your note isn't clear, it asks you one
question first. Every chart check after that reads your lessons for that pair, so
a setup that repeats an old mistake is flagged. Send `lessons` to see them all and
`forget 3` to delete one. It learns from examples: the zone rules themselves
change only when a repeated lesson is turned into a code fix.

## Fast, chatty and always learning (chat bot)

- Telegram shows "typing..." the moment you send a message, and the answer uses
  Gemini's fastest free model with light thinking, so most replies land in a few seconds.
- Tell it "you got this wrong" in plain chat. It asks what it missed, one question at a
  time, until it understands, then saves the lesson. Later alerts are checked against it.
- When its rules and its chart check disagree, the alert asks you whether the zone is
  right; swipe-reply to answer and it learns from that too.

## Your scan data stays private

The repo is public (GitHub Actions minutes are free and unlimited for public
repos). The files the scan keeps between runs, state.json, journal.csv and
latest.json, are saved locked as *.enc files (guard/vault.py), with a key made
from your TELEGRAM_BOT_TOKEN secret. Only the scan and your Telegram chat bot
can open them.

## Good to know
- Each run stays alive about 5.5 hours and scans on its own clock (1 minute after each hourly candle close), because GitHub's timer alone can skip hours on new free projects. A new run is always queued to take over.
- Hourly checks can be up to an hour late on the 15-minute entry steps. Set `SCAN_EVERY_MIN` to 15 if you want faster READY alerts.
- Prices come from Deriv's free public feed. Markets Deriv doesn't offer there
  are listed in the first message and skipped.
- The checklist is turned into exact rules a computer can follow. Some calls a
  human makes by eye (a "clean" zone, a "real" impulse) are approximated, so
  always confirm on your chart before acting.
- On a $100 account, gold's smallest lot usually risks far more than 2%; the
  READY message warns you when that happens.

