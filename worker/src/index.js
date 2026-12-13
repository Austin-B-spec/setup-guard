// Setup Guard chat bot on Telegram, with Gemini (free) as its brain.
//
// - Answers ONLY your own chat (TELEGRAM_CHAT_ID). Anyone else gets nothing.
// - Knows Varis The Trader's rules and reads what the bot's last scan saw
//   (latest.json) and your trade journal (journal.csv) from the repo.
// - Gets a live Deriv price for the market you ask about.
// - Never places, changes or closes trades. Analysis only.

export const RULES = `Varis The Trader's top-down analysis, in order:
1. Daily: the last leg of daily price action sets the direction.
2. 4-hour: TREND = 3-4 breaks of structure the same way (long-term bias). STRUCTURE = the latest breaks (short-term bias). A break only counts on a candle BODY close; a wick is inducement. One change of character against the trend is usually a trap. Agree = high probability; disagree = low probability.
3. True trading range = from the high that caused the last break to the low after it (reverse for buys). Sell only from the PREMIUM half (above 50%), buy only from the DISCOUNT half.
4. POI (zone) = the order block / supply or demand that caused the break: broke structure, took the previous candle's wick, left a fair value gap, has liquidity in front.
5. 1-hour: wait for price to come back into the POI (mitigation).
6. 15-minute: liquidity sweep inside/around the POI, failure to swing, then a candle body closes beyond the point that caused it (change in state of delivery, CISD). Enter from the block that caused it.
7. Stop beyond the sweep. Target = the draw on liquidity (range low for sells, high for buys); take profit at the last level just before it. Reward varies (1:4 to 1:15); Bestie's own minimum is 1:3.
Equal highs/lows are liquidity, not support or resistance.`;

const PERSONA = `You are Setup Guard, Bestie's trading assistant on Telegram. Bestie trades forex, gold and Deriv synthetic indices on Deriv MT5 with a small account, using Varis The Trader's top-down analysis.
- Talk like a friendly hype-bestie (a little "slay", "periodt" now and then, not every message), in simple words a beginner understands. Short: a few lines, Telegram style.
- Use ONLY the scan data and live price given to you for numbers. If you don't have data for something, say so plainly. Never invent prices or levels.
- You can't place, change or close trades and must never say you did. Analysis only, not financial advice.
- Give zones, stop loss, take profit and reward exactly as the scan shows them when asked.`;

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

async function raw(env, file, fetchImpl) {
  try {
    const r = await fetchImpl(`https://raw.githubusercontent.com/${env.REPO}/main/${file}`,
      { cf: { cacheTtl: 30 } });
    return r.ok ? await r.text() : null;
  } catch {
    return null;
  }
}

export async function livePrice(name, fetchImpl = fetch) {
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
  if (lower === "/start" || lower === "help" || lower === "/help") {
    return "Hey Bestie! Ask me anything, like \"how's gold looking?\", \"where's my stop on V75?\", " +
      "\"what's a CISD?\" or \"how's my win rate?\". Send status for the last scan, journal for your results. " +
      "I never place trades for you.";
  }

  const markets = findMarkets(text, Object.keys(snap.markets || {}));
  const parts = [`Last scan: ${snap.time || "none yet"} (UTC). Scans run every hour.`];
  for (const m of markets) {
    const live = await livePrice(m, fetchImpl);
    parts.push(`${m}: live Deriv price ${live ?? "not available"}; last scan ${JSON.stringify((snap.markets || {})[m] || "not watched")}`);
  }
  if (!markets.length && snap.summary) parts.push("Last scan summary:\n" + snap.summary);
  parts.push("Journal: " + JSON.stringify({ ...stats, last: undefined }));
  const reply = await askGemini(env, text, parts.join("\n"), fetchImpl);
  if (reply) return reply;
  // brain unavailable: still give the facts
  return "My AI brain is busy right now, Bestie, so here are the facts:\n" + parts.slice(0, 4).join("\n");
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("Setup Guard chat bot is running.");
    if (request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }
    let update;
    try { update = await request.json(); } catch { return new Response("ok"); }
    const msg = update.message || {};
    // only YOUR chat; everyone else is ignored
    if (String(msg.chat?.id) !== String(env.TELEGRAM_CHAT_ID) || !msg.text) return new Response("ok");
    const reply = await answer(env, msg.text);
    await sendTelegram(env, reply);
    return new Response("ok");
  },
};
