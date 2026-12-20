// Setup Guard chat bot on Telegram, with Gemini (free) as its brain.
//
// - Answers ONLY your own chat (TELEGRAM_CHAT_ID). Anyone else gets nothing.
// - Knows Varis The Trader's rules and reads what the bot's last scan saw
//   (latest.json) and your trade journal (journal.csv) from the repo.
// - Uses the last scan's feed and price; a live quote is shown only when it uses that same feed.
// - Never places, changes or closes trades. Analysis only.

export const RULES = `Varis The Trader's top-down analysis, in order:
1. Daily: identify the last leg of Daily price action as higher-timeframe context.
2. 4-hour: identify the latest clear structure and check if it agrees with the Daily last leg. Count breaks only when a candle BODY closes past a confirmed swing; a wick is not a break. If 4H structure is unclear, use 6H, then 8H. Do not change timeframe just because no POI was found.
3. Mark the last BOS on the selected structure timeframe and define the current trading range from the high that led to the break through the low made after it (reverse for buys). Alignment with the Daily last leg is higher-confluence; disagreement is lower-confluence.
4. POI is the 4H order block that led to the break, refined on 1H when a contained 1H order block exists. Never refine below 1H. A nearby small 1H FVG may join that refined OB; do not merge a 4H FVG into the OB.
5. Sells are from premium; buys are from discount. Do not confuse a liquidity target with an entry signal.
6. After POI mitigation, first-mitigation liquidity is the default: wait for a fresh 15M swing formed at or after the first touch to be swept, then wait for the break of the low/high that fed that sweep. Alternate route: if price sweeps the swing that caused the last BOS and the same candle closes back inside the OB, use that as the sweep event and skip the validation break; proceed directly to failure-to-swing, then CISD and entry block. A sweep alone is never a reversal or entry.
7. Assess each liquidity target as High, Moderate, Low or Invalidated from observable Daily context, structure, internal liquidity, delivery and opposing displacement. Never invent numerical probabilities. Say whether liquidity is only being approached, has been swept, or has a confirmed reversal. State the invalidation and required confirmation. A liquidity target is a possible destination, not an entry signal.
Stop beyond the sweep. Target = draw on liquidity (range low for sells, high for buys); take profit at the last level just before it. Equal highs/lows are liquidity, not support or resistance.`;

const PERSONA = `You are Setup Guard, Bestie's trading assistant on Telegram. Bestie trades forex and metals using OANDA when available, and synthetic indices using Deriv, following Varis The Trader's top-down analysis.
- Talk like a friendly hype-bestie (a little "slay", "periodt" now and then, not every message), in simple words a beginner understands. Short: a few lines, Telegram style.
- Use ONLY the scan data and live price given to you for numbers. If you don't have data for something, say so plainly. Never invent prices or levels.
- You can't place, change or close trades and must never say you did. Analysis only, not financial advice.
- Give zones, stop loss, take profit and reward exactly as the scan shows them when asked.
- For liquidity questions, answer separately: next likely target, evidence strength and reasons, and the confirmation required. Keep predictions distinct from observed sweeps. Never present a sweep alone as a reversal.`;

export const ALIASES = {
  gold: "XAUUSD", xau: "XAUUSD", silver: "XAGUSD", xag: "XAGUSD",
  bitcoin: "BTCUSD", btc: "BTCUSD", ethereum: "ETHUSD", eth: "ETHUSD",
  "v75": "Volatility 75 Index", "vix 75": "Volatility 75 Index", "volatility 75": "Volatility 75 Index",
  "v50": "Volatility 50 Index", "volatility 50": "Volatility 50 Index",
  "step index": "Step Index 200",
  nasdaq: "US Tech 100", "us100": "US Tech 100", "us tech": "US Tech 100",
  dax: "Germany 40", "ger40": "Germany 40", "uk100": "UK 100", ftse: "UK 100",
  cable: "GBPUSD", gu: "GBPUSD", eu: "EURUSD", fiber: "EURUSD", gj: "GBPJPY", uj: "USDJPY",
  dxy: "DXY", dollar: "DXY",
};

// Deriv's own symbol names for a live price
export function derivSymbol(name) {
  const fixed = {
    "Volatility 75 Index": "R_75", "Volatility 50 Index": "R_50",
    BTCUSD: "cryBTCUSD", ETHUSD: "cryETHUSD",
  };
  if (fixed[name]) return fixed[name];
  if (/^[A-Z]{6}$/.test(name)) return "frx" + name;
  return null;
}

export function findMarkets(text, known = []) {
  const t = ` ${text.toLowerCase()} `;
  const found = new Set();
  for (const [k, v] of Object.entries(ALIASES)) {
    if (new RegExp(`[^a-z0-9]${k.replace(/ /g, "\\s*")}[^a-z0-9]`).test(t)) found.add(v);
  }
  for (const m of text.toUpperCase().matchAll(/\b([A-Z]{6})\b/g)) found.add(m[1]);
  for (const name of known) if (t.includes(name.toLowerCase())) found.add(name);
  return [...found].slice(0, 3);
}

export function parseJournal(csv) {
  const lines = (csv || "").trim().split(/\r?\n/);
  if (lines.length < 2) return [];
  const head = lines[0].split(",");
  return lines.slice(1).map((l) => Object.fromEntries(l.split(",").map((v, i) => [head[i], v])));
}

export function journalStats(rows) {
  const wins = rows.filter((r) => r.status === "win");
  const losses = rows.filter((r) => r.status === "loss");
  const open = rows.filter((r) => r.status === "open" || r.status === "waiting");
  const taken = wins.length + losses.length;
  const totalR = [...wins, ...losses].reduce((s, r) => s + (parseFloat(r.result_r) || 0), 0);
  return {
    trades: taken, wins: wins.length, losses: losses.length,
    win_rate: taken ? Math.round((100 * wins.length) / taken) + "%" : "-",
    total_r: Math.round(totalR * 10) / 10,
    open: open.map((r) => `${r.market} ${String(r.side).toUpperCase()}`),
    last: rows.slice(-5),
  };
}

export function journalText(s) {
  return [
    "📒 Your journal so far",
    `Trades that triggered: ${s.trades} (wins ${s.wins}, losses ${s.losses})`,
    `Win rate: ${s.win_rate}`,
    `Total: ${s.total_r >= 0 ? "+" : ""}${s.total_r}R`,
    s.open.length ? `Still open: ${s.open.join(", ")}` : "No open trades right now.",
  ].join("\n");
}

// The scan saves state.json, journal.csv and latest.json locked (*.enc,
// AES-256-GCM) because the repo is public. The key comes from the Telegram bot
// token, which only the scan and this chat bot have (see guard/vault.py).
export async function openVault(text, token) {
  if (!text || !text.startsWith("SGV1:")) return text;
  const enc = new TextEncoder();
  const digest = await crypto.subtle.digest("SHA-256", enc.encode("setup-guard-vault:" + (token || "").trim()));
  const key = await crypto.subtle.importKey("raw", digest, "AES-GCM", false, ["decrypt"]);
  const bytes = Uint8Array.from(atob(text.slice(5).trim()), (ch) => ch.charCodeAt(0));
  const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: bytes.slice(0, 12) }, key, bytes.slice(12));
  return new TextDecoder().decode(plain);
}

async function rawFile(env, file, fetchImpl) {
  try {
    const r = await fetchImpl(`https://raw.githubusercontent.com/${env.REPO}/main/${file}`,
      { cf: { cacheTtl: 30 } });
    return r.ok ? await r.text() : null;
  } catch {
    return null;
  }
}

async function raw(env, file, fetchImpl) {
  const locked = await rawFile(env, file + ".enc", fetchImpl);
  if (locked && locked.startsWith("SGV1:")) {
    try {
      return await openVault(locked, env.TELEGRAM_BOT_TOKEN);
    } catch {
      return null;
    }
  }
  return rawFile(env, file, fetchImpl);
}

function oandaInstrument(name) {
  const special = { "US Tech 100": "NAS100_USD", "Germany 40": "DE30_EUR",
    "UK 100": "UK100_GBP", "US 30": "US30_USD", "DXY": null };
  if (Object.hasOwn(special, name)) return special[name];
  const s = name.replace(/[^A-Z]/g, "").toUpperCase();
  if (/^[A-Z]{6}$/.test(s) && !s.startsWith("BTC") && !s.startsWith("ETH"))
    return `${s.slice(0, 3)}_${s.slice(3)}`;
  return null;
}

export async function livePrice(name, fetchImpl = fetch, env = {}) {
  const oanda = oandaInstrument(name);
  if (oanda && env.priceSource === "OANDA") {
    if (!env.OANDA_API_TOKEN) return null;
    const host = env.OANDA_ENV === "live" ? "api-fxtrade.oanda.com" : "api-fxpractice.oanda.com";
    try {
      const r = await fetchImpl(`https://${host}/v3/instruments/${oanda}/candles?granularity=S5&count=1&price=M`,
        { headers: { Authorization: `Bearer ${env.OANDA_API_TOKEN}` } });
      if (r.ok) {
        const d = await r.json();
        const close = d.candles?.[0]?.mid?.c;
        if (close != null) return Number(close);
      }
    } catch {}
    return null;
  }
  const sym = derivSymbol(name);
  if (!sym) return null;
  try {
    const resp = await fetchImpl("https://ws.derivws.com/websockets/v3?app_id=1089",
      { headers: { Upgrade: "websocket" } });
    const ws = resp.webSocket;
    if (!ws) return null;
    ws.accept();
    const price = await new Promise((resolve) => {
      const done = setTimeout(() => resolve(null), 4000);
      ws.addEventListener("message", (ev) => {
        try {
          const d = JSON.parse(ev.data);
          const p = d.history && d.history.prices && d.history.prices.slice(-1)[0];
          clearTimeout(done);
          resolve(p ?? null);
        } catch { resolve(null); }
      });
      ws.send(JSON.stringify({ ticks_history: sym, end: "latest", count: 1, style: "ticks" }));
    });
    try { ws.close(); } catch {}
    return price;
  } catch {
    return null;
  }
}

export async function askGemini(env, question, context, fetchImpl = fetch) {
  const models = (env.GEMINI_MODELS || "gemini-3.8-flash").split(",");
  const body = JSON.stringify({
    systemInstruction: { parts: [{ text: PERSONA + "\n\n" + RULES }] },
    contents: [{ role: "user", parts: [{ text: `What the bot knows right now:\n${context}\n\nBestie says: ${question}` }] }],
  });
  for (const model of models) {
    try {
      const r = await fetchImpl(
        `https://generativelanguage.googleapis.com/v1beta/models/${model.trim()}:generateContent`,
        { method: "POST", body,
          headers: { "Content-Type": "application/json", "x-goog-api-key": (env.GEMINI_API_KEY || "").trim() } });
      if (!r.ok) continue; // busy or free limit: try the next free model
      const d = await r.json();
      const text = (d.candidates?.[0]?.content?.parts || []).map((p) => p.text || "").join("").trim();
      if (text) return text;
    } catch {}
  }
  return null;
}

export function chartUrl(env, name) {
  return `https://raw.githubusercontent.com/${env.REPO}/charts/${name.replace(/ /g, "_").replace(/\//g, "")}.png`;
}

// Send the bot's own marked-up 4H + 1H chart for a market, if the last scan drew one.
export async function sendChart(env, name, fetchImpl = fetch) {
  const url = chartUrl(env, name);
  try {
    const head = await fetchImpl(url, { method: "HEAD" });
    if (!head.ok) return false;
  } catch { return false; }
  const r = await fetchImpl(`https://api.telegram.org/bot${(env.TELEGRAM_BOT_TOKEN || "").trim()}/sendPhoto`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, photo: url + "?t=" + Date.now(),
      caption: `${name}: my chart from the last scan. 4H = POI zone. 1H = sweep, FTS, CISD, entry, SL, TP.` }),
  });
  return r.ok;
}

function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

// You sent a chart screenshot: Gemini reads it against Varis's rules,
// then the bot sends its own marked-up chart for that market.
export async function checkScreenshot(env, photos, caption, fetchImpl = fetch) {
  const token = (env.TELEGRAM_BOT_TOKEN || "").trim();
  const best = photos[photos.length - 1];
  let image;
  try {
    const f = await (await fetchImpl(`https://api.telegram.org/bot${token}/getFile?file_id=${best.file_id}`)).json();
    const img = await fetchImpl(`https://api.telegram.org/file/bot${token}/${f.result.file_path}`);
    image = toBase64(await img.arrayBuffer());
  } catch {
    return { text: "I couldn't open that picture, Bestie. Try sending it again?", market: null };
  }
  const ask = `Bestie sent this chart screenshot${caption ? ` with the note: "${caption}"` : ""}.
First line exactly: MARKET: <symbol you can read on the chart, like XAUUSD, GBPJPY, Volatility 75 Index, or unknown>
Then, in a few short lines: which timeframe it is if you can tell, and whether it matches Varis's setup (trend vs structure, premium/discount, POI, sweep, failure to swing, CISD, entry). Say what's missing or what to wait for. Only describe what you can see.`;
  const models = (env.GEMINI_MODELS || "gemini-3.8-flash").split(",");
  const body = JSON.stringify({
    systemInstruction: { parts: [{ text: PERSONA + "\n\n" + RULES }] },
    contents: [{ role: "user", parts: [{ text: ask }, { inlineData: { mimeType: "image/jpeg", data: image } }] }],
  });
  for (const model of models) {
    try {
      const r = await fetchImpl(
        `https://generativelanguage.googleapis.com/v1beta/models/${model.trim()}:generateContent`,
        { method: "POST", body,
          headers: { "Content-Type": "application/json", "x-goog-api-key": (env.GEMINI_API_KEY || "").trim() } });
      if (!r.ok) continue;
      const d = await r.json();
      const text = (d.candidates?.[0]?.content?.parts || []).map((p) => p.text || "").join("").trim();
      if (!text) continue;
      const m = text.match(/^MARKET:\s*(.+)$/im);
      let market = m ? m[1].trim() : null;
      if (market && /unknown/i.test(market)) market = null;
      if (market) market = findMarkets(market)[0] || market.toUpperCase();
      return { text: text.replace(/^MARKET:.*\n?/im, "").trim(), market };
    } catch {}
  }
  return { text: "My AI brain is busy right now, Bestie, so I couldn't read the picture. Try again in a minute.", market: null };
}


// ---- Lessons: Bestie corrects an alert, the bot remembers ----
// He swipe-replies to one of the bot's alerts with his own chart and a note.
// Gemini turns it into a short lesson (pair, timeframe, what was wrong, the
// rule to follow), which is kept in Cloudflare KV (free). The hourly scan
// reads them and checks every new setup for that pair against them.
const LESSON_KEY = "lessons";
const MAX_LESSONS = 200;

export async function loadLessons(env) {
  if (!env.LESSONS) return [];
  try { return JSON.parse((await env.LESSONS.get(LESSON_KEY)) || "[]"); } catch { return []; }
}

async function saveLessons(env, list) {
  await env.LESSONS.put(LESSON_KEY, JSON.stringify(list.slice(-MAX_LESSONS)));
}

export function lessonsText(list) {
  if (!list.length) return "No lessons yet, Bestie. Swipe-reply to one of my alerts with your chart and a note, and I'll learn it.";
  return "📚 What you've taught me:\n" + list.map((l, i) =>
    `${i + 1}. ${l.market || "Any pair"}${l.tf ? " " + l.tf : ""}: ${l.rule}`).join("\n") +
    "\n\nSend forget and a number to delete one.";
}

async function photoBase64(env, photos, fetchImpl) {
  const token = (env.TELEGRAM_BOT_TOKEN || "").trim();
  const best = photos[photos.length - 1];
  const f = await (await fetchImpl(`https://api.telegram.org/bot${token}/getFile?file_id=${best.file_id}`)).json();
  const img = await fetchImpl(`https://api.telegram.org/file/bot${token}/${f.result.file_path}`);
  return toBase64(await img.arrayBuffer());
}

// Turn his correction into a lesson. Returns {clear, question, market, tf, wrong, rule}.
export async function readCorrection(env, alertText, note, botPhoto, hisPhoto, fetchImpl = fetch) {
  const parts = [{ text:
`The bot sent Bestie this alert:\n"""${(alertText || "(chart only)").slice(0, 1500)}"""\n` +
`Bestie replied to correct it with this note: "${note || "(no words, only his chart)"}".\n` +
(botPhoto ? "Image 1 is the bot's chart. " : "") + (hisPhoto ? `Image ${botPhoto ? 2 : 1} is Bestie's own chart.` : "") +
`\nWork out what the bot got wrong and the rule Bestie wants it to follow from now on.
Answer with JSON only: {"clear": true or false, "question": "one short question if not clear, else empty",
"market": "pair or index name, or empty", "timeframe": "e.g. 4H, 1H, or empty",
"wrong": "what the bot did wrong, one short sentence", "rule": "the rule to follow next time, one short sentence in plain words"}.
Only use what you can see and what he said. If you can't tell what he means, set clear to false and ask.` }];
  for (const b64 of [botPhoto, hisPhoto]) if (b64) parts.push({ inlineData: { mimeType: "image/jpeg", data: b64 } });
  const models = (env.GEMINI_MODELS || "gemini-3.8-flash").split(",");
  const body = JSON.stringify({
    systemInstruction: { parts: [{ text: RULES }] },
    contents: [{ role: "user", parts }],
    generationConfig: { responseMimeType: "application/json" },
  });
  for (const model of models) {
    try {
      const r = await fetchImpl(
        `https://generativelanguage.googleapis.com/v1beta/models/${model.trim()}:generateContent`,
        { method: "POST", body,
          headers: { "Content-Type": "application/json", "x-goog-api-key": (env.GEMINI_API_KEY || "").trim() } });
      if (!r.ok) continue;
      const d = await r.json();
      const text = (d.candidates?.[0]?.content?.parts || []).map((p) => p.text || "").join("").trim();
      const j = JSON.parse(text.slice(text.indexOf("{"), text.lastIndexOf("}") + 1));
      let market = (j.market || "").trim();
      market = market ? (findMarkets(market)[0] || market.toUpperCase()) : (findMarkets(alertText || "")[0] || "");
      return { clear: j.clear !== false && !!j.rule, question: j.question || "", market,
        tf: (j.timeframe || "").trim(), wrong: (j.wrong || "").trim(), rule: (j.rule || "").trim() };
    } catch {}
  }
  return null;
}

// A reply to one of the bot's messages. Returns the text to send back.
export async function learn(env, msg, fetchImpl = fetch) {
  if (!env.LESSONS) return "I can't save lessons yet, Bestie: my lesson storage isn't set up.";
  const replied = msg.reply_to_message || {};
  const note = (msg.caption || msg.text || "").trim();
  // an answer to a question I asked about an earlier correction
  const pendingKey = `pending:${replied.message_id}`;
  const pending = await env.LESSONS.get(pendingKey);
  let draft = pending ? JSON.parse(pending) : null;
  let alertText = draft ? draft.alert : (replied.caption || replied.text || "");
  let fullNote = draft ? `${draft.note} (when I asked "${draft.question}", he answered: ${note})` : note;
  let botPhoto = null, hisPhoto = null;
  try {
    const botPhotos = draft ? draft.botPhotos : replied.photo;
    const hisPhotos = msg.photo && msg.photo.length ? msg.photo : (draft ? draft.hisPhotos : null);
    if (botPhotos && botPhotos.length) botPhoto = await photoBase64(env, botPhotos, fetchImpl);
    if (hisPhotos && hisPhotos.length) hisPhoto = await photoBase64(env, hisPhotos, fetchImpl);
  } catch {}
  const c = await readCorrection(env, alertText, fullNote, botPhoto, hisPhoto, fetchImpl);
  if (!c) return "My AI brain is busy right now, Bestie, so I couldn't read your correction. Reply to the alert again in a minute.";
  if (!c.clear && !draft) {
    return { ask: `❓ ${c.question || "What should I have done differently here?"}`,
      save: { alert: alertText, note, question: c.question,
        botPhotos: replied.photo || null, hisPhotos: msg.photo || null } };
  }
  if (draft) await env.LESSONS.delete(pendingKey);
  const list = await loadLessons(env);
  list.push({ time: new Date().toISOString(), market: c.market || null, tf: c.tf || null,
    wrong: c.wrong, rule: c.rule || fullNote, note: fullNote, alert: alertText.slice(0, 300),
    photo: (msg.photo && msg.photo.length) ? msg.photo[msg.photo.length - 1].file_id : null });
  await saveLessons(env, list);
  return `📚 Lesson ${list.length} saved, Bestie: ${c.market || "any pair"}${c.tf ? " " + c.tf : ""}: ${c.rule}\n` +
    "I'll check every new setup for this against it. Send lessons to see them all.";
}

export async function forget(env, n) {
  const list = await loadLessons(env);
  if (!(n >= 1 && n <= list.length)) return `I don't have a lesson ${n}, Bestie. Send lessons to see the list.`;
  const [gone] = list.splice(n - 1, 1);
  await saveLessons(env, list);
  return `Deleted lesson ${n}: ${gone.rule}`;
}

// The hourly scan reads the lessons here. The key comes from the Telegram bot
// token, which only the scan and this chat bot have.
export async function lessonsKey(token) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("setup-guard-lessons:" + (token || "").trim()));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function sendTelegramMessage(env, text, fetchImpl = fetch) {
  const r = await fetchImpl(`https://api.telegram.org/bot${(env.TELEGRAM_BOT_TOKEN || "").trim()}/sendMessage`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text: text.slice(0, 4000) }),
  });
  try { return (await r.json()).result?.message_id ?? null; } catch { return null; }
}

export async function sendTelegram(env, text, fetchImpl = fetch) {
  return fetchImpl(`https://api.telegram.org/bot${(env.TELEGRAM_BOT_TOKEN || "").trim()}/sendMessage`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_id: env.TELEGRAM_CHAT_ID, text: text.slice(0, 4000) }),
  });
}

export async function answer(env, text, fetchImpl = fetch) {
  const lower = text.trim().toLowerCase();
  const snapText = await raw(env, "latest.json", fetchImpl);
  let snap = {};
  try { snap = JSON.parse(snapText || "{}"); } catch {}
  const rows = parseJournal(await raw(env, "journal.csv", fetchImpl));
  const stats = journalStats(rows);

  if (["status", "/status", "scan", "/scan"].includes(lower)) {
    return snap.summary || "I don't have a scan yet. The next one comes on the hour.";
  }
  if (["journal", "/journal", "week", "/week"].includes(lower)) return journalText(stats);
  if (["lessons", "/lessons"].includes(lower)) return lessonsText(await loadLessons(env));
  const fm = lower.match(/^\/?forget\s+(\d+)$/);
  if (fm) return env.LESSONS ? forget(env, Number(fm[1])) : "My lesson storage isn't set up yet.";
  if (lower === "/start" || lower === "help" || lower === "/help") {
    return "Hey Bestie! Ask me anything, like \"how's gold looking?\", \"where's my stop on V75?\", " +
      "\"what's a CISD?\" or \"how's my win rate?\". Reply to one of my alerts with your chart and a note to teach me, " +
      "send lessons to see what you've taught me. Send a chart screenshot and I'll check it against Varis's rules " +
      "and send you my own marked-up chart. Send status for the last scan, journal for your results. " +
      "I never place trades for you.";
  }

  const markets = findMarkets(text, Object.keys(snap.markets || {}));
  const parts = [`Last scan: ${snap.time || "none yet"} (UTC). Scans run every hour.`];
  for (const m of markets) {
    const rows = (snap.markets || {})[m] || [];
    const scan = rows[0] || null;
    const source = scan?.price_source || "Deriv";
    const live = await livePrice(m, fetchImpl, { ...env, priceSource: source });
    const quote = live != null ? `live ${source} price ${live}`
      : scan?.price != null ? `latest scanned ${source} price ${scan.price}` : `${source} price not available`;
    parts.push(`${m}: ${quote}; last scan ${JSON.stringify(rows.length ? rows : "not watched")}`);
  }
  if (!markets.length && snap.summary) parts.push("Last scan summary:\n" + snap.summary);
  parts.push("Journal: " + JSON.stringify({ ...stats, last: undefined }));
  const taught = (await loadLessons(env)).filter((l) => !l.market || markets.includes(l.market)).slice(-8);
  if (taught.length) parts.push("Lessons Bestie taught you: " + taught.map((l) => `${l.market || "any"}: ${l.rule}`).join(" | "));
  const reply = await askGemini(env, text, parts.join("\n"), fetchImpl);
  if (reply) return reply;
  // brain unavailable: still give the facts
  return "My AI brain is busy right now, Bestie, so here are the facts:\n" + parts.slice(0, 4).join("\n");
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      const url = new URL(request.url);
      if (url.pathname === "/lessons") {
        if (request.headers.get("X-Setup-Guard-Key") !== await lessonsKey(env.TELEGRAM_BOT_TOKEN)) {
          return new Response("forbidden", { status: 403 });
        }
        return new Response(JSON.stringify(await loadLessons(env)), { headers: { "Content-Type": "application/json" } });
      }
      return new Response("Setup Guard chat bot is running.");
    }
    if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }
    let update;
    try { update = await request.json(); } catch { return new Response("ok"); }
    const msg = update.message || {};
    // only YOUR chat; everyone else is ignored
    if (String(msg.chat?.id) !== String(env.TELEGRAM_CHAT_ID)) return new Response("ok");
    // a reply to one of the bot's own messages = a correction to learn from
    const rep = msg.reply_to_message;
    const isCorrection = rep && rep.from?.is_bot && env.LESSONS && (
      (rep.photo && rep.photo.length) || /POI zone|Zone \d|Setup Guard/i.test(rep.text || rep.caption || "") ||
      !!(await env.LESSONS.get(`pending:${rep.message_id}`)));
    if (isCorrection) {
      const out = await learn(env, msg);
      if (typeof out === "string") {
        await sendTelegram(env, out);
      } else {
        const id = await sendTelegramMessage(env, out.ask);
        if (id != null) await env.LESSONS.put(`pending:${id}`, JSON.stringify({ ...out.save, question: out.ask }),
          { expirationTtl: 3 * 24 * 3600 });
      }
      return new Response("ok");
    }
    if (msg.photo && msg.photo.length) {
      const seen = await checkScreenshot(env, msg.photo, msg.caption || "");
      await sendTelegram(env, seen.text);
      if (seen.market && !(await sendChart(env, seen.market))) {
        await sendTelegram(env, `I don't have a drawn ${seen.market} chart from the last scan (no live zone there right now).`);
      }
      return new Response("ok");
    }
    if (!msg.text) return new Response("ok");
    const reply = await answer(env, msg.text);
    await sendTelegram(env, reply);
    // "show me the gold chart" -> also send the bot's marked-up chart
    if (/\b(chart|draw|show)\b/i.test(msg.text)) {
      for (const m of findMarkets(msg.text).slice(0, 2)) await sendChart(env, m);
    }
    return new Response("ok");
  },
};
