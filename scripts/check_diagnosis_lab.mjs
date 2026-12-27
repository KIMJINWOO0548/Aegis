/**
 * Synthetic Diagnosis Lab checks. Use --lighthouse to measure the desktop load
 * including navigation instead of exercising the two interactive viewports.
 * Use --dist with --lighthouse to audit an older, already built Lab.
 * Use --trace-frames for paired loopback stream measurements instead.
 */
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { once } from "node:events";
import assert from "node:assert/strict";
import { checkWorkbench, workbenchSnapshot } from "./check_workbench.mjs";

const { values: opts } = parseArgs({
  options: {
    "lighthouse-dir": { type: "string", default: process.env.LIGHTHOUSE_DIR },
    chrome: { type: "string", default: process.env.CHROME_PATH },
    output: { type: "string" },
    dist: { type: "string" },
    lighthouse: { type: "boolean" },
    workbench: { type: "boolean" },
    "capture-only": { type: "boolean" },
    "trace-frames": { type: "boolean" },
    "review-handoff": { type: "boolean" },
    "clock-python": { type: "string" },
    help: { type: "boolean", short: "h" },
  },
});
if (opts.help || !opts.chrome || !opts["lighthouse-dir"] || !opts.output) {
  console.log(
    "node scripts/check_diagnosis_lab.mjs --lighthouse-dir <installed lighthouse folder> --chrome <executable> --output <parent folder> [--dist <built UI folder>] [--workbench [--capture-only]] [--lighthouse | --review-handoff | --trace-frames [--clock-python <python executable>]]",
  );
  console.log(
    "Alternatively set LIGHTHOUSE_DIR and CHROME_PATH. Each invocation creates a new check-* output folder.",
  );
  process.exit(opts.help ? 0 : 2);
}
assert.ok(!(opts.lighthouse && opts["trace-frames"]), "Choose one measurement mode");
assert.ok(!opts.workbench || !opts["trace-frames"], "Choose one fixture");
assert.ok(!opts["capture-only"] || (opts.workbench && opts.dist && !opts.lighthouse), "Capture a baseline with --workbench --dist");
assert.ok(!opts["clock-python"] || opts["trace-frames"], "Clock requires --trace-frames");
assert.ok(!opts["review-handoff"] || !(opts.workbench || opts.lighthouse || opts["trace-frames"]), "Review requires interactive Lab");
const handoffs = [];
const root = fileURLToPath(new URL("../", import.meta.url));
const dist = fs.realpathSync(opts.dist ?? path.join(root, "ui/dist"));
const chrome = fs.realpathSync(opts.chrome);
assert.ok(fs.statSync(chrome).isFile(), "Chrome executable required");
const readJSON = (file) => JSON.parse(fs.readFileSync(file, "utf8"));
const lighthouseDir = fs.realpathSync(opts["lighthouse-dir"]);
const manifest = path.join(lighthouseDir, "package.json");
const pkg = readJSON(manifest);
assert.equal(pkg.name, "lighthouse", "Expected the local lighthouse package folder");
const cli = path.resolve(lighthouseDir, pkg.bin.lighthouse);
const puppeteerModule = createRequire(manifest).resolve("puppeteer-core");
const { WebSocketServer } = createRequire(puppeteerModule)("ws");
const index = fs.readFileSync(path.join(dist, "index.html"), "utf8");
const nav = "Diagnosis Lab";
const scenarioSelector = 'select[aria-label="시험 시나리오"]';
const records = readJSON(path.join(root, "docs/evidence/equipment-ai-v4-residuals.json")).runs;
const checkReport = readJSON(path.join(root, "docs/evidence/equipment-ai-v4-flow-checks.json"));
const stress = readJSON(path.join(root, "docs/evidence/equipment-ai-v4-direction-stress.json")).cases;
const output = path.resolve(opts.output);
fs.mkdirSync(output, { recursive: true });
const out = fs.mkdtempSync(path.join(output, "check-"));
const errors = [],
  cuts = [],
  requests = new Set();
let handshakes = 0,
  labReady = 0;
process.env.TEMP = process.env.TMP = process.env.TMPDIR = out;
const outputLabel = opts["trace-frames"] ? path.basename(out) : out;
console.log("Local output:", outputLabel);
function dashboard() {
  const t = new Date().toISOString();
  return {
    schemaVersion: "dashboard-1",
    generatedAtUtc: t,
    sourceMode: "FIXTURES",
    upstreamState: "CONNECTED",
    message: "Synthetic browser checks only",
    inference: { state: "NOT_REGISTERED", message: "No model" },
    devices: ["synthetic-1", "synthetic-2"].map((deviceId, i) => ({
      deviceId,
      equipmentId: null,
      moduleId: null,
      connection: { state: "CONNECTED" },
      ingestion: null,
      observations: [
        ["actualFlowLpm", 10 + i, "L/min"],
        ["supplyPressureKpa", 250 + i, "kPa"],
      ].map(([signalKey, value, unit]) => ({
        observationId: `${deviceId}:${signalKey}:0`,
        signalKey,
        value,
        unit,
        quality: "GOOD",
        observedAtUtc: t,
      })),
      diagnostics: null,
      warnings: [],
      review: null,
      engineState: "ARCHIVE_NOT_CONFIGURED",
      nativeSequence: null,
    })),
  };
}
// Exercise the production parser with a local, synthetic SignalR snapshot.
// No data is sent to an equipment endpoint or an external gateway.
function traceSnapshot(sequence) {
  const snapshot = dashboard();
  snapshot.sourceMode = "EMULATORS";
  const [device] = snapshot.devices;
  const observedAtUtc = snapshot.generatedAtUtc;
  const frameRef = {
    deviceId: device.deviceId,
    runId: "b8e088cc-712a-4b43-ae5a-9fc49b98ab6b",
    sequence: String(sequence), observedAtUtc, modeId: "PRODUCTION", deviceStateVersion: 1,
  };
  device.connection = { state: "CONNECTED", lastSequence: sequence, lastReceivedAtUtc: observedAtUtc };
  device.observations = [
    ["actualFlowLpm", 9.875, "L/min"], ["setpointFlowLpm", 10, "L/min"],
    ["supplyPressureKpa", 250, "kPa"], ["valveCommandPct", 54, "%"], ["valveFeedbackPct", 51, "%"],
  ].map(([signalKey, value, unit]) => ({
    ...frameRef, signalKey, value, unit, quality: "GOOD", receivedAtUtc: observedAtUtc,
    observationId: `${frameRef.runId}:${sequence}:${signalKey}`,
  }));
  device.diagnostics = {
    enabled: true, evaluation: "NORMAL", issues: [],
    equipmentDiagnosis: {
      schemaVersion: "equipment-diagnosis-1", diagnosisId: `trace-${sequence}`,
      modelVersion: "equipment-rca-rules-v1", featureSchemaVersion: "equipment-rca-features-1",
      frameRef, state: "READY", faultClass: "VALVE_TRACKING_FAULT", faultConfidence: null,
      evidence: [{featureId: "valveTrackingErrorPct", value: 3, unit: "%"}],
      reason: null, validUntilUtc: new Date(Date.parse(observedAtUtc) + 3000).toISOString(),
    },
  };
  return snapshot;
}

async function checkTrace(page, mobile, capture) {
  if (mobile) await click(page, "Toggle workbench sidebar");
  await click(page, "Live Signals");
  let sequence = 100;
  const stream = setInterval(() => {
    const update = traceSnapshot(sequence++);
    for (const ws of wss.clients) {
      if (ws.readyState === 1) ws.send(JSON.stringify({type: 1, target: "snapshot", arguments: [update]}) + "\x1e");
    }
  }, 250);
  const panel = ".wb-equipment-trace";
  const flow = '[data-raw-signal="actualFlowLpm"] dd';
  try {
    await page.waitForSelector(panel + " > summary", { visible: true });
    await page.click(panel + " > summary");
    await page.waitForSelector(flow);
    assert.equal(await page.$eval(flow, el => el.textContent), "9.875 L/min");
    assert.equal(await page.$$eval("[data-raw-signal]", rows => rows.length), 5);
    await capture("trace-live");
    await click(page, "Pause live stream");
    await page.waitForSelector(panel, {hidden: true});
    assert.equal(await page.$(flow), null);
    await capture("trace-paused", false);
    await click(page, "Resume live stream");
    // An unpinned trace must outlive the 120-row packet window.
    await page.waitForSelector('.wb-latest-count[data-pending="true"]');
    await page.waitForSelector(panel + " > summary");
    await page.click(panel + " > summary");
    await page.waitForSelector(flow);
    assert.equal(await page.$eval(flow, el => el.textContent), "9.875 L/min");
    await capture("trace-following", false);
    await page.click(".wb-row-button");
    await page.waitForSelector(".wb-trace-status");
    assert.equal(await page.$(flow), null);
    await capture("trace-pinned", false);
  } finally {
    clearInterval(stream);
  }
  await page.waitForSelector(panel, { hidden: true });
  assert.equal(await page.$(flow), null);
  await capture("trace-stale", false);
}
const navJS = `(() => {
  let sent=false;
  const timer=setInterval(()=>{
    if(document.querySelector(${JSON.stringify(scenarioSelector)})){
      clearInterval(timer); fetch('/fixture-ready'); return;
    }
    const tab=[...document.querySelectorAll('nav button')].find(b=>b.textContent.trim()===${JSON.stringify(nav)});
    if(tab&&!sent){ sent=true;tab.click(); }
  },40);
})();`;
const types = {
  ".js": "application/javascript",
  ".css": "text/css",
  ".woff2": "font/woff2",
  ".woff": "font/woff",
  ".otf": "font/otf",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".json": "application/json",
  ".webp": "image/webp",
};
// Keep one coherent build even if Vite refreshes dist while Chromium is starting.
const staticFiles = new Map();
for (const rel of fs.readdirSync(dist, { recursive: true })) {
  if (!types[path.extname(rel)]) continue;
  const single = path.join(dist, rel);
  if (fs.statSync(single).isFile() && fs.realpathSync(single).startsWith(fs.realpathSync(dist) + path.sep))
    staticFiles.set(`/${rel.split(path.sep).join("/")}`, fs.readFileSync(single));
}
for (const [, src] of index.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g))
  assert(staticFiles.has(src), `Stale build ${src}`);
const server = createServer((req, res) => {
  const url = new URL(req.url, "http://127.0.0.1");
  const p = url.pathname;
  requests.add(`${req.method} ${p}`);
  function send(type, content, status = 200) {
    res.writeHead(status, {
      "content-type": type,
      "cache-control": "no-store",
      "content-security-policy": `default-src 'self'; connect-src 'self' ws://127.0.0.1:${server.address().port}; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'`,
    });
    res.end(content);
  }
  function json(data) {
    send("application/json", JSON.stringify(data));
  }
  if (req.headers.host !== `127.0.0.1:${server.address().port}`) return send("text/plain", "Bad host", 400);
  if (p === "/hubs/dashboard/negotiate" && req.method === "POST")
    return json({
      negotiateVersion: 1,
      connectionId: "synthetic-only",
      connectionToken: "synthetic-only",
      availableTransports: [{ transport: "WebSockets", transferFormats: ["Text"] }],
    });
  if (req.method !== "GET") return send("text/plain", "Read-only", 405);
  if (p === "/api/session") return send("text/plain", "", 204);
  if (p === "/api/dashboard") return json(opts.workbench ? workbenchSnapshot(dashboard(), 0) : dashboard());
  if (p === "/")
    return send(
      "text/html; charset=utf-8",
      url.searchParams.has("lab")
        ? index.replace("</head>", '<script src="/fixture-nav.js" defer></script></head>')
        : index,
    );
  if (p === "/fixture-nav.js") return send("application/javascript; charset=utf-8", navJS);
  if (p === "/fixture-ready") {
    labReady++;
    return send("text/plain", "", 204);
  }
  if (p === "/favicon.ico") return send("image/x-icon", "", 204);
  const mime = types[path.extname(p)];
  if (mime && staticFiles.has(p)) return send(mime, staticFiles.get(p));
  errors.push(opts["trace-frames"] ? "MISSING_RESOURCE" : `Missing local resource ${p}`);
  return send("text/plain", "Unavailable in isolated fixture", 404);
});
const wss = new WebSocketServer({ server, path: "/hubs/dashboard" });
wss.on("connection", (ws, req) => {
  if (
    req.headers.host !== `127.0.0.1:${server.address().port}` ||
    req.headers.origin !== `http://127.0.0.1:${server.address().port}`
  ) {
    ws.terminate();
    return;
  }
  ws.on("error", (e) => errors.push(opts["trace-frames"] ? "SOCKET_ERROR" : String(e)));
  const pulse = setInterval(() => {
    if (ws.readyState === 1) ws.send('{"type":6}\x1e');
  }, 10000);
  ws.on("close", () => clearInterval(pulse));
  ws.on("message", (raw) => {
    if (raw.toString().includes('"protocol"')) {
      ws.send("{}\x1e");
      handshakes++;
    }
  });
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const origin = `http://127.0.0.1:${server.address().port}`;
const click = async (page, label) => {
  const button = await page.waitForFunction(
    (name) =>
      [...document.querySelectorAll("button")].find(
        (b) =>
          !b.disabled &&
          b.getClientRects().length &&
          (b.textContent.trim() === name || b.getAttribute("aria-label") === name),
      ),
    {},
    label,
  );
  await button.asElement().click();
};
async function settle(page) {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}
async function smoke(browser, mobile) {
  const page = await browser.newPage();
  const profile = mobile ? "mobile" : "desktop";
  const width = mobile ? 390 : 1440,
    height = mobile ? 844 : 900;
  const initial = handshakes;
  page.setDefaultTimeout(90000);
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("response", (r) => {
    if (r.status() >= 400) errors.push(`${r.url()} ${r.status()}`);
  });
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  await page.setViewport({ width, height, deviceScaleFactor: 1, isMobile: mobile, hasTouch: mobile });
  async function capture(state, save = true) {
    await settle(page);
    if (state.startsWith("trace-")) {
      const visible = state === "trace-live" || state === "trace-following";
      assert.equal(await page.$$eval("[data-raw-signal]", rows => rows.length), visible ? 5 : 0);
    } else if (state.startsWith("detection-")) {
      const selected = state.slice("detection-".length);
      const study = readJSON(path.join(root, "docs/evidence/equipment-ai-flow-ablation.json"));
      const condition = study.conditions[selected];
      assert.equal(await page.$eval(".fd-panel[data-condition]", el => el.dataset.condition), selected);
      const pair = await page.$$eval(".fd-panel[data-condition] > table tbody tr:first-child td", cells => cells.map(td => td.textContent));
      assert.deepEqual(pair, ["withoutML", "withML"].map(name => {
        const metrics = condition.metrics[name];
        return `${metrics.timelyEvents}/${metrics.events}`;
      }));
      assert.ok((await page.$eval(".fd-legend", el => el.textContent)).includes(`${condition.comparison.earlier}건 빨라짐`));
      assert.equal(await page.$$eval(".fd-panel details tbody tr", rows => rows.length), condition.changed.length);
    } else if (state.startsWith("checks-")) {
      const key = await page.$eval(".fck-lab", (el) => el.dataset.key);
      assert.equal(await page.$$eval(".fck-candidates li", rows => rows.length), checkReport.nodes[key].candidates.length);
    } else if (state.startsWith("recovery-")) {
      const selected = state.slice("recovery-".length);
      const runs = readJSON(path.join(root, "docs/evidence/equipment-ai-v4-flow-recovery.json")).runs;
      const run = runs.find((item) => item.case === selected);
      assert.ok(run, "missing recovery case");
      assert.equal(await page.$eval(".fr-verdict", (el) => el.dataset.state), run.expected);
      assert.deepEqual(
        await page.$$eval(".fr-windows [data-role]", (rows) => rows.map((el) => el.dataset.role)),
        run.windows.map((win) => win.role),
      );
    } else if (state.startsWith("consensus")) {
      const stamp = await page.$eval(".fc-result > strong", (el) => el.textContent);
      assert.equal(stamp, state === "consensus" ? "하방 이탈" : "판단 보류");
      assert.equal(await page.$$eval(".fc-score tbody tr", (rows) => rows.length), 6);
    } else if (state !== "stress") {
      const data = await page.evaluate(
        (sel) => ({
          scenario: document.querySelector(sel)?.value,
          seed: Number(document.querySelector(".dl-seeds button[aria-pressed=true]")?.textContent),
          status: document.querySelector(".dl-detail header span")?.textContent,
          timestamp: document.querySelector(".dl-values header span")?.textContent,
          values: [...document.querySelectorAll(".dl-values tbody tr")]
            .map((tr) => tr.querySelector("td").textContent)
            .sort(),
        }),
        scenarioSelector,
      );
      const record = records.find((r) => r.case === data.scenario && r.seed === data.seed);
      assert.ok(record, "missing case or seed");
      assert.equal(data.status, record.snapshot.state);
      assert.ok(data.timestamp?.endsWith(`T${record.snapshot.tick}`));
      assert.deepEqual(
        data.values,
        record.snapshot.evidence
          .map((item) => (item.observable ? `${item.value.toFixed(3)} ${item.unit}` : "—"))
          .sort(),
      );
      const slider = ".dl-preview input[type=range]";
      if (state === "lab" || state === "sensor-missing") {
        await page.focus(slider);
        await page.keyboard.press("Home");
        await page.waitForFunction(() =>
          document.querySelector(".dl-axis output").textContent.includes("-1.0"),
        );
        await page.keyboard.press("End");
        await page.waitForFunction(() =>
          document.querySelector(".dl-axis output").textContent.includes("6.9"),
        );
        const vals = await page.$$eval(".dl-preview header b", (xs) => xs.map((x) => x.textContent));
        assert.deepEqual(
          vals,
          ["primary", "reference", "target"].map((k) => record.preview[k].at(-1)?.toFixed(3) ?? "결측"),
        );
        await page.$eval(slider, (x) => x.blur());
      }
    } else {
      const totals = await page.$$eval(".dl-stress tbody tr", (rows) =>
        rows.map((row) => [...row.querySelectorAll("td")].map((td) => td.textContent).join("/")).sort(),
      );
      assert.deepEqual(
        totals,
        Object.values(stress)
          .map(({ v4, referenceOnly }) =>
            [
              v4.total,
              referenceOnly.correct,
              v4.correct,
              v4.unknown,
              v4.opposite,
              v4.falseInBand,
              v4.falseDeviation,
            ].join("/"),
          )
          .sort(),
      );
    }
    const details = await page.evaluate(() => {
      const root = document.documentElement;
      const main = document.querySelector(".wb-main");
      if (!main) throw Error("Missing workbench");
      return {
        viewport: window.innerWidth,
        documentWidth: root.scrollWidth,
        mainWidth: main?.clientWidth,
        mainContentWidth: main?.scrollWidth,
        scrollers: [...document.querySelectorAll(".wb-main *")]
          .filter(
            (e) =>
              e.clientWidth &&
              e.scrollWidth > e.clientWidth + 1 &&
              getComputedStyle(e).overflowX !== "visible",
          )
          .map((e) => [e.className, e.scrollWidth - e.clientWidth])
          .slice(0, 12),
      };
    });
    cuts.push({ profile, state, ...details });
    if (
      details.viewport !== width ||
      details.documentWidth > width + 1 ||
      details.mainContentWidth > details.mainWidth + 1
    )
      errors.push(`horizontal overflow at ${profile} ${state}`);
    if (save) await page.screenshot({ path: path.join(out, `${profile}-${state}.png`) });
  }
  try {
    await page.goto(`${origin}/`, { waitUntil: "networkidle2" });
    await page.waitForSelector("#workbench-sidebar");
    if (mobile) await click(page, "Toggle workbench sidebar");
    await click(page, nav);
    await page.waitForSelector(scenarioSelector, { visible: true });
    assert.equal(await page.$eval(scenarioSelector, (e) => e.value), "valve-lag");
    await capture("lab");
    for (const value of ["sensor-missing", "pressure-and-sensor"]) {
      const before = await page.$eval("main", (el) => el.textContent);
      await page.select(scenarioSelector, value);
      await page.waitForFunction(
        (sel, v, before) =>
          document.querySelector(sel)?.value === v && document.querySelector("main").textContent !== before,
        {},
        scenarioSelector,
        value,
        before,
      );
      await capture(value);
    }
    for (const seed of ["2897", "3923", "1701"]) {
      await click(page, seed);
      await settle(page);
      const result = await page.evaluate((n) => {
        const b = [...document.querySelectorAll("button")].find((el) => el.textContent.trim() === n);
        return (
          b?.getAttribute("aria-pressed") ??
          b?.getAttribute("aria-selected") ??
          b?.getAttribute("data-active")
        );
      }, seed);
      if (result !== "true") errors.push(`${profile} unconfirmed seed ${seed} attribute ${result}`);
      await capture(`seed-${seed}`, false);
    }
    const before = await page.$eval("main", (el) => el.textContent);
    await click(page, "계측 반례");
    await page.waitForFunction((t) => document.querySelector("main").textContent !== t, {}, before);
    await capture("stress");
    const loaded = await page.evaluate(() => performance.getEntriesByType("resource").map((r) => r.name));
    assert.ok(loaded.some((x) => x.endsWith("PretendardVariable.woff2")));
    assert.ok(!loaded.some((x) => x.includes("FlowConsensus-") || x.endsWith(".otf")));
    await click(page, "계측 비교");
    await page.waitForSelector(".fc-result");
    await click(page, "참값 확인");
    await page.waitForSelector(".fc-reveal");
    await capture("consensus");
    await click(page, "2계기 · 1고장");
    await capture("consensus-two", false);
    await page.select(".fc-lab select", "beyond-model-pair");
    await click(page, "3계기 · 1고장");
    await click(page, "참값 확인");
    await page.waitForFunction(() => document.querySelector(".fc-reveal")?.textContent.includes("반대 방향"));
    await click(page, "3계기 · 2고장");
    await click(page, "선택 조건");
    await page.waitForFunction(() =>
      document.querySelector(".fc-bench small")?.textContent.includes("100개"),
    );
    await capture("consensus-pair");
    await page.select(".fc-lab select", "stale-witness");
    await capture("consensus-stale", false);
    const loadedRecovery = await page.evaluate(() =>
      performance.getEntriesByType("resource").some((entry) => entry.name.includes("FlowRecovery-")),
    );
    assert.equal(loadedRecovery, false);
    await click(page, "회복 검증");
    const recoverySelector = 'select[aria-label="회복 검증 사례"]';
    await page.waitForSelector(recoverySelector, { visible: true });
    assert.equal(await page.$eval(recoverySelector, (el) => el.value), "recurring-extra");
    await capture("recovery-recurring-extra");
    for (const id of ["poor-first", "verified", "no-load", "recurring-partial"]) {
      await page.select(recoverySelector, id);
      await capture(`recovery-${id}`, id === "poor-first" || id === "verified");
    }
    assert.equal(await page.evaluate(() =>
      performance.getEntriesByType("resource").some((entry) => entry.name.includes("FlowChecks-"))), false);
    await click(page, "점검 순서");
    const selector = 'select[aria-label="재생 기록"]';
    const expectKey = (key) => page.waitForFunction(
      expected => document.querySelector(".fck-lab")?.dataset.key === expected, {}, key,
    );
    await page.waitForSelector(".fck-lab");
    await page.select(selector, "pressure-and-sensor");
    await expectKey("----");
    await capture("checks-start");
    await click(page, "응답 없음");
    await expectKey("?---");
    assert.equal(await page.$(".fck-profiles"), null);
    await capture("checks-skip", false);
    await click(page, "이전 단계");
    await expectKey("----");
    await click(page, "기록 확인");
    await expectKey("1---");
    await click(page, "기록 확인");
    await expectKey("11--");
    assert.equal(await page.$(".fck-review"), null);
    assert.ok(await page.$('.fck-profiles[data-status="PENDING"][data-known="2"]'));
    assert.deepEqual(await page.$$eval(".fck-temporal", rows => rows.map(row => row.dataset.signature)),
      ["OFFSET_LOW", "DROP"]);
    await capture("checks-match");
    await click(page, "나머지 근거 대조");
    await expectKey("1100");
    assert.ok(await page.$('.fck-profiles[data-status="MATCH"][data-known="4"]'));
    await capture("checks-audited");
    await page.click(".fck-review summary");
    const reviewValues = () => page.$$eval(".fck-review select", fields => fields.map(field => field.value));
    assert.deepEqual(await reviewValues(), ["PENDING", "PENDING"]);
    await page.select('[data-review="meter"] select', "CONTRADICTED");
    await page.select('[data-review="supply"] select', "SUPPORTED");
    assert.deepEqual(await reviewValues(), ["CONTRADICTED", "SUPPORTED"]);
    await page.$eval(".fck-review", el => el.scrollIntoView({block: "start"}));
    await capture("checks-review");
    const downloads = path.join(out, profile);
    fs.mkdirSync(downloads, { recursive: true });
    const cdp = await page.createCDPSession();
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: downloads });
    await page.click(".fck-review button");
    const file = path.join(downloads, "aegis-review-pressure-and-sensor-1701.json");
    for (let i = 0; i < 50 && !fs.existsSync(file); i++) await new Promise(resolve => setTimeout(resolve, 100));
    const draft = readJSON(file);
    assert.equal(draft.mode, "SHADOW");
    assert.equal(draft.source, "SYNTHETIC");
    assert.equal(draft.case, "pressure-and-sensor");
    assert.equal(draft.seed, 1701);
    assert.match(draft.windowSha256, /^[0-9a-f]{64}$/);
    assert.deepEqual(draft.items.map(item => [item.id, item.review]), [["meter", "CONTRADICTED"], ["supply", "SUPPORTED"]]);
    assert.equal(draft.intervention, "UNVERIFIED");
    assert.equal(draft.recovery, "UNVERIFIED");
    await cdp.detach();
    await click(page, "이전 단계");
    await expectKey("11--");
    assert.equal(await page.$(".fck-review"), null);
    await click(page, "나머지 근거 대조");
    await expectKey("1100");
    assert.deepEqual(await reviewValues(), ["PENDING", "PENDING"]);
    await click(page, "처음부터");
    await expectKey("----");
    assert.equal(await page.$(".fck-profiles"), null);
    await page.click('.fck-options [data-check="valve"]');
    await click(page, "기록 확인");
    await expectKey("---0");
    await capture("checks-alternative", false);
    await click(page, "2897");
    await expectKey("----");
    await page.select(selector, "sensor-missing");
    await expectKey("????");
    assert.equal(await page.$(".fck-review"), null);
    assert.equal(await page.$(".fck-options button"), null);
    await capture("checks-unavailable", false);
    if (opts["review-handoff"]) {
      const { checkReviewHandoff } = await import("./check_review_handoff.mjs");
      const temporal = readJSON(path.join(root, "docs/evidence/equipment-ai-v4-flow-profiles.json"));
      handoffs.push(await checkReviewHandoff(page, checkReport, temporal, fs.readFileSync(file, "utf8")));
    }
    assert.equal(await page.evaluate(() =>
      performance.getEntriesByType("resource").some(entry => entry.name.includes("FlowDetection-"))), false);
    await click(page, "감지 비교");
    await page.waitForSelector(".fd-study select", { visible: true });
    const controls = () => page.$eval(".fd-panel[aria-label='정상 대조군']", el => el.textContent);
    const fixed = await controls();
    await capture("detection-original");
    for (const condition of ["missing", "delayed", "expired", "original"]) {
      await page.select(".fd-study select", condition);
      await page.waitForSelector(`.fd-panel[data-condition="${condition}"]`);
      assert.equal(await controls(), fixed);
      if (condition === "expired") {
        await page.focus(".fd-panel summary");
        await page.keyboard.press("Enter");
        await page.waitForSelector(".fd-panel details[open] tbody tr", { visible: true });
      }
      await capture(`detection-${condition}`, condition === "expired");
    }
    await checkTrace(page, mobile, capture);
    if (handshakes <= initial) errors.push(`no synthetic SignalR handshake for ${profile}`);
  } catch (e) {
    errors.push(`${profile} ${e.stack}`);
    await page.screenshot({ path: path.join(out, `${profile}-error.png`) });
    fs.writeFileSync(
      path.join(out, `${profile}-error.txt`),
      await page.evaluate(() => document.body.textContent),
    );
  } finally {
    await page.close();
  }
}

async function audit() {
  const file = path.join(out, "lighthouse.json");
  const params = [
    opts.workbench ? origin : `${origin}/?lab=1`,
    "--preset=desktop",
    "--only-categories=performance,accessibility",
    "--output=json",
    `--output-path=${file}`,
    "--chrome-flags=--headless --disable-background-networking --no-first-run",
    "--quiet",
  ];

  const child = spawn(process.execPath, [cli, ...params], {
    cwd: out,
    env: { ...process.env, CHROME_PATH: chrome },
    stdio: "inherit",
    windowsHide: true,
  });
  const [code] = await once(child, "exit");
  assert.equal(code, 0, "Lighthouse failed");
  const report = readJSON(file);
  assert.ok(!report.runtimeError, report.runtimeError?.message);
  assert.ok((opts.workbench || labReady) && handshakes, "Lighthouse did not reach the dashboard or establish SignalR");
  console.log({
    performance: report.categories.performance.score,
    accessibility: report.categories.accessibility.score,
    CLS: report.audits["cumulative-layout-shift"].numericValue,
    labReady,
  });
}

let traceReport;
try {
  if (opts.lighthouse) {
    await audit();
  } else {
    const { default: puppeteer } = await import(pathToFileURL(puppeteerModule).href);
    const browser = await puppeteer.launch({
      headless: true,
      timeout: 120000,
      executablePath: chrome,
      args: [
        "--disable-background-networking",
        "--no-first-run",
        "--disable-extensions",
        "--renderer-process-limit=1",
      ],
    });
    try {
      if (opts["trace-frames"]) {
        const { runTraceFrames } = await import("./measure_trace_frames.mjs");
        traceReport = await runTraceFrames({ browser, origin, wss, traceSnapshot, click, errors, python: opts["clock-python"] });
        if (handshakes !== 1 || !traceReport.pause || traceReport.runs.length !== traceReport.conditions.length)
          errors.push("Incomplete trace frame check");
      } else if (opts.workbench) {
        for (const mobile of [false, true]) {
          cuts.push(await checkWorkbench({browser, origin, mobile, dashboard, wss, click, settle, out, captureOnly: opts["capture-only"]}));
        }
      } else {
        await smoke(browser, false);
        await smoke(browser, true);
      }
    } finally {
      await browser.close();
    }

    if (!opts["trace-frames"]) assert.equal(cuts.length, opts.workbench ? 2 : 66, "Some interactive checks did not run");
    if (opts["review-handoff"] && !errors.length) {
      assert.equal(handoffs.length, 2);
      assert.deepEqual(handoffs[0], handoffs[1], "Desktop and mobile exports differ");
      fs.writeFileSync(path.join(out, "review-handoff.json"), JSON.stringify(handoffs[0], null, 2) + "\n", {flag:"wx"});
    }
  }
} catch (error) {
  errors.push(opts["trace-frames"] ? "TRACE_HARNESS_ERROR" : String(error.stack ?? error));
} finally {
  for (const ws of wss.clients) ws.terminate();
  wss.close();
  server.closeAllConnections();
  server.close();
  const report = {
    nav,
    handshakes,
    labReady,
    indexSha256: createHash("sha256").update(index).digest("hex"),
    requests: opts["trace-frames"] ? requests.size : [...requests],
    cuts,
    errors,
  };
  if (opts["trace-frames"]) {
    const summary = { ...traceReport, errors, withinLimits: !!traceReport && !errors.length };
    fs.writeFileSync(path.join(out, "trace-frames.json"), JSON.stringify(summary, null, 2));
  }
  fs.writeFileSync(path.join(out, "smoke.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ output: outputLabel, checks: traceReport?.runs.length ?? cuts.length, handshakes, labReady, errors }));
  if (errors.length) process.exitCode = 1;
}
