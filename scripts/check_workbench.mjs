// Isolated SignalR fixture for the live workbench. All units and limits are synthetic.
import assert from "node:assert/strict";
import path from "node:path";

export function workbenchSnapshot(base, n, at = Date.now(), eventAt = at) {
  const stamp = new Date(at).toISOString();
  const event = new Date(eventAt).toISOString();
  return {
    ...base, generatedAtUtc: stamp, sourceMode: "EMULATORS",
    inference: {state: "ACTIVE", message: "Synthetic UI check", latencyMs: 4.8, confidence: 0.976, anomalyScore: 0.86},
    devices: ["04", "01", "03", "02"].map((suffix, i) => {
      const deviceId = "synthetic-" + suffix;
      const abnormal = i === 0 && n === 8;
      return {
        ...base.devices[0], deviceId, moduleId: "Module-" + suffix,
        diagnostics: {enabled: true, evaluation: i === 0 ? "ANOMALOUS" : "NORMAL", issues: []},
        observations: base.devices[0].observations.map((o, j) => ({
          ...o, observationId: [deviceId, n, o.signalKey].join(":"), observedAtUtc: stamp,
          value: j ? 250 : i === 2 ? 11.2 : abnormal ? 12.75 : Math.round((10 + Math.sin(n) / 4) * 100) / 100,
          ...(!j && i !== 1 ? {thresholds: [9, 11]} : {}),
          packet: {sequenceId: n, riskScore: abnormal ? 0.86 : 0.12},
        })),
        review: i !== 0 || n < 8 ? null : {
          algorithmVersion: "flow-review-dotnet-dev-1", state: "READY", observedAtUtc: stamp,
          rawErrorLpm: null, trendErrorLpm: null, contextReason: null, eventCount: 1, omittedEventCount: 0,
          events: [{eventId: 1, disposition: "UNRESOLVED", startAtUtc: event, lastAtUtc: event,
            sampleCount: 1, peakDeviationLpm: 2.75, endReason: null, relatedSignalKeys: ["actualFlowLpm"]}],
        },
      };
    }),
  };
}

export async function checkWorkbench({browser, origin, mobile, dashboard, wss, click, settle, out, captureOnly}) {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", e => errors.push(String(e)));
  const profile = mobile ? "mobile" : "desktop";
  const capture = async name => {
    await settle(page);
    await page.screenshot({path: path.join(out, profile + "-" + name + ".png")});
  };
  page.setDefaultTimeout(15000);
  await page.setViewport(mobile ? {width: 390, height: 844, isMobile: true, hasTouch: true} : {width: 1440, height: 900});
  try {
    await page.goto(origin, {waitUntil: "networkidle0"});
    await page.waitForSelector(".wb-row-button");
    const start = Date.now() - 450;
    const eventAt = start + 8 * 30;
    const send = (n, at) => {
      const update = workbenchSnapshot(dashboard(), n, at, eventAt);
      for (const ws of wss.clients) {
        if (ws.readyState === 1) ws.send(JSON.stringify({type: 1, target: "snapshot", arguments: [update]}) + "\x1e");
      }
    };
    for (let n = 1; n <= 16; n++) send(n, start + n * 30);
    await page.waitForFunction(() => parseInt(document.querySelector(".wb-count").textContent, 10) >= 32);
    await page.$eval(".wb-table-scroll", el => { el.scrollTop = (el.scrollHeight - el.clientHeight) * 0.55; });
    await page.waitForSelector('tr[data-anomalous="true"]');
    await capture("workbench");
    if (captureOnly) return {profile, captureOnly};
    const stats = await page.evaluate(() => ({
      overflow: document.documentElement.scrollWidth - innerWidth,
      values: [...document.querySelectorAll(".wb-kpi-number, .wb-signal-value strong")].map(el => parseFloat(getComputedStyle(el).fontSize)),
      range: document.querySelector(".wb-signal-range")?.textContent,
      states: [...document.querySelectorAll(".wb-module")].map(el => [
        el.dataset.level, el.querySelector(".wb-level")?.textContent, !!el.querySelector(".wb-level svg"),
      ]),
    }));
    assert.equal(stats.overflow, 0);
    assert.equal(stats.values.length, 4);
    assert.ok(stats.values.every(size => size >= 32));
    assert.match(stats.range, /9.*11 L\/min/);
    assert.deepEqual(stats.states, [["danger","위험",true],["caution","주의",true],["normal","정상",true],["normal","정상",true]]);
    assert.equal(await page.$eval(".wb-modules details", el => el.open), false);
    const row = 'tr[data-anomalous="true"] .wb-row-button';
    await page.$eval(row, el => el.scrollIntoView({block: "center"}));
    const scroll = await page.$eval(".wb-table-scroll", el => el.scrollTop);
    await page.focus(row);
    await page.keyboard.press("Enter");
    const dialog = "dialog.wb-origin[open]";
    await page.waitForSelector(dialog);
    assert.match(await page.$eval(dialog, el => el.innerText), /12\.75 L\/min/);
    await capture("origin");
    await page.keyboard.press("Escape");
    await page.waitForSelector(dialog, {hidden: true});
    assert.equal(await page.$eval(".wb-table-scroll", el => el.scrollTop), scroll);
    assert.ok(await page.$eval(row, el => document.activeElement === el));
    await page.click(".wb-anomaly-link");
    await page.waitForSelector(dialog);
    assert.ok((await page.$eval(dialog, el => el.innerText)).includes(new Date(eventAt).toISOString()));
    await page.click(".wb-origin button");
    await page.waitForSelector(dialog, {hidden: true});
    assert.ok(await page.$eval(".wb-anomaly-link", el => document.activeElement === el));
    const canvas = ".wb-chart canvas";
    await page.$eval(canvas, el => el.scrollIntoView({block: "center"}));
    const rect = await page.$eval(canvas, el => {
      const box = el.getBoundingClientRect();
      return {x: box.x, y: box.y + box.height / 2, width: box.width};
    });
    const oldest = await page.$eval(".wb-chart-scale time", el => Date.parse(el.dateTime));
    const x = rect.x + 9 + (eventAt - oldest) * (rect.width - 18) / (start + 16 * 30 - oldest);
    await page.mouse.click(x, rect.y);
    await page.waitForSelector(dialog);
    assert.ok((await page.$eval(dialog, el => el.innerText)).includes("synthetic-04:8:actualFlowLpm"));
    for (let n = 17; n <= 140; n++) send(n, start + 16 * 30 + n);
    await page.waitForSelector('.wb-latest-count[data-pending="true"]');
    assert.match(await page.$eval(dialog, el => el.innerText), /12\.75 L\/min/);
    await page.keyboard.press("Escape");
    await page.click(row);
    await page.waitForSelector(dialog);
    assert.match(await page.$eval(dialog, el => el.innerText), /보관 범위/);
    assert.equal(await page.$(".wb-origin canvas"), null);
    await page.click(".wb-origin button");
    await click(page, "Show latest packets");
    await page.waitForFunction(() => {
      const table = document.querySelector(".wb-table-scroll");
      return table.scrollHeight - table.clientHeight - table.scrollTop < 2 &&
        document.querySelector('.wb-latest-count[data-pending="false"]');
    });
    send(141, Date.now());
    await page.waitForSelector('.wb-module[data-level="normal"]');
    if (mobile) await click(page, "Toggle workbench sidebar");
    await page.click(".wb-modules summary");
    await page.$eval(".wb-modules", el => el.scrollIntoView({block: "nearest"}));
    await capture("modules");
    await page.click('.wb-module[data-level="normal"]');
    await page.waitForFunction(() => document.querySelector(".wb-signal-range")?.textContent.includes("기준 미설정"));
    assert.match(await page.$eval(".wb-signal-heading", el => el.textContent), /Module-01/);
    await click(page, "Pause live stream");
    assert.equal(await page.$(".wb-module[data-level='normal']"), null);
    await click(page, "Resume live stream");
    send(142, Date.now());
    await page.waitForSelector(".wb-module[data-level='normal'][aria-pressed='true']");
    await page.waitForFunction(() => !document.querySelector(".wb-module[data-level='normal']"));
    assert.equal(await page.$eval(".wb-signal-context .wb-level", el => el.textContent), "주의");
    assert.deepEqual(errors, []);
    return {profile, ...stats, origin: "packet, chart, keyboard, expired, selection"};
  } catch (error) {
    await capture("error");
    throw error;
  } finally {
    await page.close();
  }
}
