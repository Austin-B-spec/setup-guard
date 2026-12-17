# Setup Guard strategy comparison

Compared against spoken English captions from four Varis The Trader videos and the user's labeled AUDUSD 4H chart. Captions are auto-generated, so this compares spoken rules; it does not verify every level drawn on screen.

Sources:

- [Top Down Analysis on EUR/AUD Sell Trade](https://youtu.be/8MaSEbZWCik)
- [Top Down Analysis On GBPUSD Buy Trade](https://youtu.be/WkjM3jopy5E)
- [Top Down Analysis on EUR/USD Sell Trade](https://youtu.be/gvm816EI-wM)
- [How to Master Market Structure (Basic to Advanced)](https://youtu.be/wF38l2hG-DI)

## Rules shared by the videos

1. Start with Daily direction, important liquidity and the broader draw.
2. Read the 4H structure and mark the current leg/range, POI and liquidity draw.
3. Prefer a POI aligned with that context; refine the 4H area on 1H.
4. Wait for price to mitigate the POI. Do not enter just because price reaches it.
5. Wait for liquidity to be taken before treating a lower-timeframe structure break as confirmation.
6. After the sweep, wait for failure to swing and a change in state of delivery (CISD).
7. Enter from the resulting order block/FVG, protect beyond the sweep extreme, and prefer internal-range liquidity as the take-profit.

## Video-specific observations

### External versus internal market structure

The speaker defines the structural range using the external swing high and low. A break of an external boundary changes the structure; movement contained inside the active range is internal and should not keep changing the higher-timeframe bias. A lower-timeframe pullback can therefore remain only internal movement on 4H. In the supplied AUDUSD screenshot, the red-circled sequence should not become a new 4H lower high merely because it looks like a pullback on 2H/1H; it must qualify as a confirmed external 4H swing within the active range. This is the key distinction the new external-pivot filter is intended to enforce.

### EUR/AUD sell

Daily supply liquidity is swept, Daily and 4H structure point down, and the 4H supply is refined on 1H. After mitigation, price makes an initial manipulation; the trader waits for another liquidity event, then a failed lower-timeframe swing and a close through the level that formed it. Entry is from the resulting block, with the stop above the manipulation high and an internal-range target.

### GBP/USD buy

Daily demand liquidity is swept and 4H structure breaks up. A breaker block fails to make a new external high, so the trader maps more than one 4H demand area and refines these on 1H. At the POI, a 15M liquidity sweep is followed by a protected low, failure to swing, CISD, and entry using the resulting FVG/order block. The stop is under the protected low; the target is internal-range liquidity.

### EUR/USD sell

Price is bearish and at premium supply. The trader explicitly ignores bearish structure breaks that happen before liquidity is swept. After a sweep, he uses 15M to find the follow-up structure, inducement, order block and CISD. Entry is from the POI, stop above the sweep high, and target at internal-range liquidity rather than waiting for the more distant external draw.

## Comparison with Setup Guard before the accuracy fix

| Area | Video rule | Existing implementation | Result |
|---|---|---|---|
| Daily/H4 direction | Daily context, then 4H external swing structure | Prior logic counted every local n=2 pivot/BOS; current logic filters external swings by relative ATR leg size | The internal/external distinction is implemented with a measurable proxy; the 1 ATR filter still needs historical calibration |
| Trading range | The origin swing that led to the latest BOS through the post-break low | Range high is selected from every candle between the broken low and BOS, including the BOS candle | Mismatch risk: a displacement candle can be mistaken for the origin swing |
| Main POI | 4H order block that caused the break | Zone top was extended to the range-origin high, which can turn the OB into a broad impulse-leg box | Mismatch; this is consistent with the chart-review flags |
| H1 refinement | Refine a broad 4H OB to H1; no lower POI timeframe | H1 refinement was optional, and wide parent boxes could pass without refinement | Mismatch; broad 4H parents must not remain entry POIs if H1 refinement fails |
| Small FVG | Merge only a nearby small FVG during H1 refinement | Small nearby H1 FVG merge exists | Match in concept; keep H4 gaps separate from the H1 merge |
| Breaker block | GBP/USD example explicitly uses a breaker block | No explicit breaker-block detection/type exists | Missing; should be added only with a precise failure/retest definition |
| Liquidity before confirmation | Do not trust a BOS before the required sweep | M15 state machine waits for a sweep before FTS/CISD | Match for the default route; BOS-origin route is a separate user-defined route |
| BOS-origin POI sweep | User requires entry into OB, taking the BOS-origin high/low, then close back inside | Separate route exists, but depends on the computed range origin | Match in flow; depends on correcting the origin swing calculation |
| FTS/CISD/entry block | Wait for FTS, body-close CISD, then OB/FVG | M15 state machine implements these stages | Match in concept; entry OB was overextended to the FTS swing high and needs a narrow candle-based bound |
| Target | Internal-range liquidity is preferred | Plan finds internal 4H swings and takes profit at the last level before the draw | Mostly matches |
| Higher timeframe fallback | User's rule: H4 first, then H6/H8 only if H4 is unclear; POI remains H4 refined to H1 | Structure and POI frames are now separated; H4 remains the OB source and H6/H8 can clarify structure | Implemented; fallback chart must visibly label both timeframes |
| Probability language | These clips describe setup logic, not calibrated probabilities | Directional alignment was labeled “High probability” before entry confirmation | Misleading; say “Daily and structure aligned” until probability is statistically backtested |

## Accuracy work still needed

- Correctly select the confirmed swing that originated the latest structure break, excluding the BOS/displacement candle itself.
- Bound the H4 POI to the actual last opposing candle; keep the true trading range as separate levels.
- Require H1 refinement when the H4 candle zone is too broad; if no valid H1 refinement exists, report no valid POI.
- Keep H4 candles as the POI source even when H6/H8 is used to clarify structure.
- Bound the lower-timeframe entry order block to its candle, not the whole FTS swing.
- Add breaker-block handling and compare it against a concrete labeled example before treating it as implemented.
- Validate on hand-labeled historical examples and the user's screenshots; a green workflow only proves the run completed, not that every chart level is correct.

## Current rule order reflected in Setup Guard

1. Read the latest Daily price-action leg and destination context.
2. Read 4H external structure and check alignment with the Daily leg. Use 6H, then 8H only when the 4H read is unclear.
3. Mark the latest external BOS and its origin swing; ignore internal pivots that do not break the active external range.
4. Take the order-block POI from 4H. Refine a broad zone on 1H only; merge a nearby small FVG only during that 1H refinement.
5. On mitigation, use first-mitigation confirmation by default. If the specific BOS-origin swing is swept and price closes back inside the OB, use that separate route, then require FTS/CISD. A sweep prediction is a target assessment, never a confirmed event or entry signal.

## Not established by these sources

Captions do not capture every drawn boundary or candle selection. The videos do not define a numerical liquidity-sweep probability, a universal external-swing threshold, or an exact numeric threshold for when an H4 zone is “too big.” The ATR pivot filter is a deterministic proxy, not proof that every chart annotation matches the speaker. The user-provided screenshots are examples, not labeled OHLC datasets for backtesting.

