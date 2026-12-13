import test from "node:test";
import assert from "node:assert/strict";
import worker, { findMarkets, derivSymbol, journalStats, parseJournal, answer } from "../src/index.js";

const env = { REPO: "x/y", TELEGRAM_CHAT_ID: "42", TELEGRAM_BOT_TOKEN: "t", GEMINI_API_KEY: "k\n",
  WEBHOOK_SECRET: "s", GEMINI_MODELS: "m1,m2" };

const SNAP = { time: "2026-12-13T21:00", summary: "📊 Setup Guard\nWATCHING: XAUUSD SELL",
  markets: { XAUUSD: [{ side: "sell", poi_zone: [3611, 3689], planned: { stop: 3692, tp: 3502, rr_tp: 3.6 } }] } };
const CSV = "opened,market,side,entry,stop,tp,reward,status,filled,closed,result_r\n" +
  "2026-12-14,XAUUSD,sell,100,105,85,3,win,x,y,3\n2026-12-14,EURUSD,buy,1.1,1.09,1.14,4,loss,x,y,-1\n" +
  "2026-12-15,GBPUSD,sell,1.3,1.31,1.25,5,open,x,,\n";

function fakeFetch(calls, gemini = "Gold is heading to your zone, Bestie.") {
  return async (url, opts = {}) => {
    calls.push({ url, opts });
    if (url.endsWith("latest.json")) return new Response(JSON.stringify(SNAP));
    if (url.endsWith("journal.csv")) return new Response(CSV);
    if (url.includes("derivws")) return new Response(null); // no live price in tests
    if (url.includes(":generateContent")) {
      if (url.includes("/m1:")) return new Response("busy", { status: 429 });
      return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: gemini }] } }] }));
    }
    return new Response("ok");
  };
}

test("understands market names", () => {
  assert.deepEqual(findMarkets("how's gold looking?"), ["XAUUSD"]);
  assert.ok(findMarkets("where is my stop on v75").includes("Volatility 75 Index"));
  assert.ok(findMarkets("check GBPJPY").includes("GBPJPY"));
  assert.equal(derivSymbol("XAUUSD"), "frxXAUUSD");
  assert.equal(derivSymbol("Volatility 75 Index"), "R_75");
});

test("journal win rate", () => {
  const s = journalStats(parseJournal(CSV));
  assert.equal(s.trades, 2); assert.equal(s.win_rate, "50%"); assert.equal(s.total_r, 2);
  assert.deepEqual(s.open, ["GBPUSD SELL"]);
});

test("asks Gemini with the scan data, skips a busy model, trims the key", async () => {
  const calls = [];
  const reply = await answer(env, "how's gold looking?", fakeFetch(calls));
  assert.equal(reply, "Gold is heading to your zone, Bestie.");
  const g = calls.filter((c) => c.url.includes(":generateContent"));
  assert.equal(g.length, 2);                                   // m1 busy -> m2
  assert.equal(g[1].opts.headers["x-goog-api-key"], "k");
  const prompt = JSON.parse(g[1].opts.body).contents[0].parts[0].text;
  assert.ok(prompt.includes("3692") && prompt.includes("XAUUSD"));
});

test("status and journal answer without the AI", async () => {
  const calls = [];
  assert.ok((await answer(env, "status", fakeFetch(calls))).includes("WATCHING"));
  assert.ok((await answer(env, "journal", fakeFetch(calls))).includes("Win rate: 50%"));
  assert.equal(calls.filter((c) => c.url.includes("generateContent")).length, 0);
});

test("falls back to facts when the AI is down", async () => {
  const down = async (url) => url.includes("generateContent") ? new Response("x", { status: 500 })
    : fakeFetch([])(url);
  const reply = await answer(env, "how's gold?", down);
  assert.ok(reply.includes("brain is busy") && reply.includes("XAUUSD"));
});

test("only answers your own chat, and only from Telegram", async () => {
  const sent = [];
  globalThis.fetch = async (url, opts) => { sent.push(url); return fakeFetch([])(url, opts); };
  const req = (chat, secret = "s") => new Request("https://bot", { method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": secret },
    body: JSON.stringify({ message: { chat: { id: chat }, text: "status" } }) });
  assert.equal((await worker.fetch(req(99), env)).status, 200);
  assert.equal(sent.filter((u) => u.includes("sendMessage")).length, 0); // stranger: silence
  assert.equal((await worker.fetch(req(42, "wrong"), env)).status, 403);  // not from Telegram
  await worker.fetch(req(42), env);
  assert.equal(sent.filter((u) => u.includes("sendMessage")).length, 1);  // you: answered
});
