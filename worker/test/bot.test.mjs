import test from "node:test";
import assert from "node:assert/strict";
import worker, { findMarkets, derivSymbol, journalStats, parseJournal, answer, checkScreenshot, chartUrl, openVault } from "../src/index.js";

const env = { REPO: "x/y", TELEGRAM_CHAT_ID: "42", TELEGRAM_BOT_TOKEN: "t", GEMINI_API_KEY: "k\n",
  WEBHOOK_SECRET: "s", GEMINI_MODELS: "m1,m2" };

const SNAP = { time: "2026-12-13T21:00", summary: "📊 Setup Guard\nWATCHING: XAUUSD SELL",
  markets: { XAUUSD: [{ side: "sell", poi_zone: [3611, 3689], trade: { entry: 3650, stop: 3692, tp: 3502, rr_tp: 3.6 }, levels_given: true }] } };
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


test("reads a chart screenshot and names the market", async () => {
  const calls = [];
  const f = async (url, opts = {}) => {
    calls.push({ url, opts });
    if (url.includes("getFile")) return new Response(JSON.stringify({ result: { file_path: "photos/a.jpg" } }));
    if (url.includes("/file/bot")) return new Response(new Uint8Array([1, 2, 3]));
    if (url.includes(":generateContent"))
      return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text:
        "MARKET: gold\n4-hour chart. Price is in premium at the POI; wait for the 15m sweep." }] } }] }));
    return new Response("ok");
  };
  const seen = await checkScreenshot(env, [{ file_id: "small" }, { file_id: "big" }], "", f);
  assert.equal(seen.market, "XAUUSD");
  assert.ok(seen.text.startsWith("4-hour chart") && !seen.text.includes("MARKET"));
  assert.ok(calls[0].url.includes("file_id=big"));              // the sharpest copy
  const parts = JSON.parse(calls.find((c) => c.url.includes("generateContent")).opts.body).contents[0].parts;
  assert.equal(parts[1].inlineData.data, "AQID");                // the picture itself goes to Gemini
  assert.equal(chartUrl(env, "Volatility 75 Index"), "https://raw.githubusercontent.com/x/y/charts/Volatility_75_Index.png");
});

test("a screenshot gets Gemini's read and the bot's own chart", async () => {
  const sent = [];
  globalThis.fetch = async (url, opts = {}) => {
    sent.push({ url, opts });
    if (url.includes("getFile")) return new Response(JSON.stringify({ result: { file_path: "p.jpg" } }));
    if (url.includes("/file/bot")) return new Response(new Uint8Array([1]));
    if (url.includes(":generateContent"))
      return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: "MARKET: XAUUSD\nLooks good." }] } }] }));
    return new Response("ok");
  };
  const req = new Request("https://bot", { method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": "s" },
    body: JSON.stringify({ message: { chat: { id: 42 }, photo: [{ file_id: "a" }] } }) });
  await worker.fetch(req, env);
  const photo = sent.find((c) => c.url.includes("sendPhoto"));
  assert.ok(photo && JSON.parse(photo.opts.body).photo.includes("/charts/XAUUSD.png"));
  assert.ok(sent.some((c) => c.url.includes("sendMessage") && JSON.parse(c.opts.body).text === "Looks good."));
});

test("opens the scan files the scan saved locked", async () => {
  // made by guard/vault.py with the token "123:abc"
  const blob = "SGV1:9aywenW1EJAfJe8G287nDWv2mOLsORZpIPPAop00t/nKnE5n0iQ3mam4F7PAeoE=";
  assert.equal(await openVault(blob, "123:abc"), '{"hello": "bestie"}');
  assert.equal(await openVault('{"plain": true}', "123:abc"), '{"plain": true}');
  await assert.rejects(openVault(blob, "wrong"));
});

// ---- lessons from Bestie's corrections ----
import { learn, loadLessons, lessonsText, forget, lessonsKey } from "../src/index.js";

function fakeKV() {
  const m = new Map();
  return { get: async (k) => m.get(k) ?? null, put: async (k, v) => { m.set(k, v); },
    delete: async (k) => { m.delete(k); }, _m: m };
}

function lessonFetch(calls, geminiJson) {
  return async (url, opts = {}) => {
    calls.push({ url, opts });
    if (url.includes("/getFile")) return new Response(JSON.stringify({ result: { file_path: "p.jpg" } }));
    if (url.includes("/file/bot")) return new Response(new Uint8Array([1, 2, 3]));
    if (url.includes(":generateContent")) {
      if (url.includes("/m1:")) return new Response("busy", { status: 429 });
      return new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text: JSON.stringify(geminiJson) }] } }] }));
    }
    return new Response(JSON.stringify({ ok: true, result: { message_id: 77 } }));
  };
}

const ALERT = { message_id: 10, from: { is_bot: true }, caption: "📍 POI zone: 0.6440 - 0.6458 · AUDUSD SELL", photo: [{ file_id: "bot1" }] };

test("a reply to an alert with a chart and a note becomes a lesson", async () => {
  const kv = fakeKV(); const e = { ...env, LESSONS: kv }; const calls = [];
  const msg = { reply_to_message: ALERT, caption: "wrong zone, use the 4H order block at the swing high", photo: [{ file_id: "mine" }] };
  const out = await learn(e, msg, lessonFetch(calls, { clear: true, market: "AUDUSD", timeframe: "4H",
    wrong: "Zone sat inside the impulse", rule: "Take the order block at the swing high that caused the break" }));
  assert.match(out, /Lesson 1 saved/);
  const list = await loadLessons(e);
  assert.equal(list.length, 1);
  assert.equal(list[0].market, "AUDUSD");
  assert.equal(list[0].photo, "mine");
  const g = calls.find((c) => c.url.includes("/m2:"));
  assert.equal(JSON.parse(g.opts.body).contents[0].parts.length, 3);   // words + both charts
  assert.match(lessonsText(list), /1\. AUDUSD 4H: Take the order block/);
  assert.match(await forget(e, 1), /Deleted lesson 1/);
  assert.equal((await loadLessons(e)).length, 0);
});

test("an unclear correction gets one question, and the answer saves the lesson", async () => {
  const kv = fakeKV(); const e = { ...env, LESSONS: kv };
  const out = await learn(e, { reply_to_message: ALERT, text: "no" },
    lessonFetch([], { clear: false, question: "Which zone should I use instead?" }));
  assert.equal(typeof out, "object");
  assert.match(out.ask, /Which zone/);
  await kv.put("pending:77", JSON.stringify({ ...out.save, question: out.ask }));
  const out2 = await learn(e, { reply_to_message: { message_id: 77, from: { is_bot: true }, text: out.ask }, text: "the higher order block" },
    lessonFetch([], { clear: true, market: "AUDUSD", rule: "Use the higher order block" }));
  assert.match(out2, /Lesson 1 saved/);
  assert.equal(await kv.get("pending:77"), null);
});

test("the scan reads lessons only with the right key", async () => {
  const kv = fakeKV(); const e = { ...env, LESSONS: kv };
  await kv.put("lessons", JSON.stringify([{ market: "XAUUSD", rule: "r" }]));
  const bad = await worker.fetch(new Request("https://x.dev/lessons"), e);
  assert.equal(bad.status, 403);
  const ok = await worker.fetch(new Request("https://x.dev/lessons",
    { headers: { "X-Setup-Guard-Key": await lessonsKey("t") } }), e);
  assert.deepEqual(await ok.json(), [{ market: "XAUUSD", rule: "r" }]);
});

// ---- faster, chattier, always learning ----
import { thinkingFor, loadHistory } from "../src/index.js";

test("chat uses the fast model first with light thinking and a time limit", async () => {
  const calls = [];
  const e = { ...env, CHAT_MODELS: "lite-model,m2" };
  await answer(e, "how's gold looking?", fakeFetch(calls));
  const g = calls.filter((c) => c.url.includes(":generateContent"));
  assert.ok(g[0].url.includes("/lite-model:"));
  const body = JSON.parse(g[0].opts.body);
  assert.equal(body.generationConfig.thinkingConfig.thinkingLevel, "minimal");
  assert.ok(g[0].opts.signal);                                   // gives up on a slow model
  assert.equal(thinkingFor("gemini-3.8-flash"), "low");
});

test("when told it got something wrong, it asks, then saves the lesson", async () => {
  const kv = fakeKV(); const e = { ...env, LESSONS: kv };
  const ask = { reply: "Got it Bestie, what did I get wrong: the zone or the entry?", lesson: null };
  const after = [];
  const r1 = await answer(e, "you got gold wrong", fakeFetch([], JSON.stringify(ask)), after);
  await Promise.all(after);
  assert.match(r1, /what did I get wrong/);
  assert.equal((await loadLessons(e)).length, 0);                // no guessing: nothing saved yet
  assert.equal((await loadHistory(e)).length, 2);                // it remembers it asked
  const calls = [];
  const learned = { reply: "Thanks, I'll use the 1H order block at the swing high.",
    lesson: { market: "XAUUSD", timeframe: "1H", wrong: "picked a mid-leg candle", rule: "Use the last up candle at the swing high" } };
  const r2 = await answer(e, "the zone, use the last up candle at the high", fakeFetch(calls, JSON.stringify(learned)), []);
  assert.match(r2, /Saved as lesson 1/);
  assert.equal((await loadLessons(e))[0].rule, "Use the last up candle at the swing high");
  const prompt = JSON.parse(calls.find((c) => c.url.includes("/m2:")).opts.body).contents[0].parts[0].text;
  assert.ok(prompt.includes("you got gold wrong"));             // the follow-up sees the chat so far
});

test("shows typing straight away, before the answer", async () => {
  const order = [];
  globalThis.fetch = async (url, opts) => { order.push(url); return fakeFetch([])(url, opts); };
  await worker.fetch(new Request("https://bot", { method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": "s" },
    body: JSON.stringify({ message: { chat: { id: 42 }, text: "how's gold?" } }) }), env);
  const t = order.findIndex((u) => u.includes("sendChatAction"));
  const m = order.findIndex((u) => u.includes("sendMessage"));
  assert.ok(t >= 0 && t < m);
});

test("keeps asking (up to 3 times) until a correction is clear", async () => {
  const kv = fakeKV(); const e = { ...env, LESSONS: kv };
  const unclear = lessonFetch([], { clear: false, question: "Which zone?" });
  let out = await learn(e, { reply_to_message: ALERT, text: "no" }, unclear);
  await kv.put("pending:77", JSON.stringify({ ...out.save, question: out.ask }));
  out = await learn(e, { reply_to_message: { message_id: 77, from: { is_bot: true }, text: out.ask }, text: "the other one" }, unclear);
  assert.equal(typeof out, "object");                            // still unclear: asks again
  assert.equal(out.save.rounds, 2);
});
