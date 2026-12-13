// Verify the published file offline. Only a new output directory receives assets.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { parseArgs } from "node:util";

const { values } = parseArgs({
  options: {
    "lighthouse-dir": { type: "string", default: process.env.LIGHTHOUSE_DIR },
    chrome: { type: "string", default: process.env.CHROME_PATH },
    output: { type: "string" },
    help: { type: "boolean" },
  },
});
if (values.help || !values.chrome || !values["lighthouse-dir"] || !values.output) {
  console.log(
    "node scripts/check_stageshow_demo.mjs --lighthouse-dir <installed lighthouse folder> --chrome <executable> --output <parent folder>",
  );
  process.exit(values.help ? 0 : 1);
}

const demo = new URL("../docs/demo/aegis-insight-demo.html", import.meta.url);
const html = readFileSync(demo, "utf8");
for (const key of ["data-step", "data-module", "data-audit", "data-integrity"]) {
  assert.ok(html.includes(key), `Missing demo control or evidence: ${key}`);
}
const manifest = path.resolve(values["lighthouse-dir"], "package.json");
const { default: puppeteer } = createRequire(manifest)("puppeteer-core");
const parent = path.resolve(values.output);
mkdirSync(parent, { recursive: true });
const out = mkdtempSync(path.join(parent, "stageshow-"));
console.log("Local output:", out);
process.env.TEMP = process.env.TMP = process.env.TMPDIR = out;
const beats = ["live", "alert", "packet", "review", "hex", "chain"];
const errors = [];

async function verify(browser, width, height) {
  const page = await browser.newPage();
  page.setDefaultTimeout(60000);
  await page.setViewport({ width, height, deviceScaleFactor: 1 });
  await page.setRequestInterception(true);
  page.on("request", (req) => {
    if (req.url() === demo.href || req.url().startsWith("data:")) {
      void req.continue();
    } else {
      errors.push(`External resource: ${req.resourceType()}`);
      void req.abort();
    }
  });
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });

  const scene = (beat, still = false) => page.waitForSelector(
    `.aegis-stage ${still ? "[data-still]" : ":not([data-still]).ss-stage"} .demo-scene[data-beat="${beat}"]`,
    { visible: true },
  );
  const click = async (label) => {
    await page.evaluate((text) => {
      const button = Array.from(document.querySelectorAll("button")).find(
        (el) => el.textContent.trim() === text && !el.disabled,
      );
      if (!button) throw Error(`No enabled button: ${text}`);
      button.click();
    }, label);
  };

  await page.emulateMediaFeatures([{ name: "prefers-reduced-motion", value: "no-preference" }]);
  await page.goto(demo.href);
  await page.waitForSelector("[data-step]");
  await click("결과 보기");
  await scene("chain", true);
  await click("다시 재생");
  for (const beat of beats) await scene(beat);

  const mobile = width < 720;
  for (const [index, beat] of beats.entries()) {
    await page.click(`button[data-step="${beat}"]:enabled`);
    const panel = await scene(beat, true);
    // The canvas is resized after its new stage has been placed. A screenshot
    // of the initial 300 px backing store would stretch the chart in the GIF.
    await page.waitForFunction(() => {
      const canvas = document.querySelector(".demo-scene canvas");
      return canvas && canvas.clientWidth > 0 && Math.abs(canvas.width - canvas.clientWidth) <= 1
        && Math.abs(canvas.height - canvas.clientHeight) <= 1;
    });
    const check = await panel.evaluate(async (el) => {
      await document.fonts.ready;
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const bottom = el.querySelector(".caption").getBoundingClientRect().top;
      const hiddenRows = [...el.querySelectorAll(".packets tr:last-child, .diagnosis-note, .next-read, .chain dd, .dump p, .module-info dl")]
        .filter(row => row.getClientRects().length && row.getBoundingClientRect().bottom > bottom + 1)
        .map(row => row.tagName);
      return {
        hiddenRows,
        verticalOverflow: el.scrollHeight - el.clientHeight,
        pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
        sceneOverflow: el.scrollWidth - el.clientWidth,
        modules: Array.from(el.querySelectorAll("[data-module]"), (node) => node.dataset.module),
        match: !!el.querySelector('[data-audit="MATCH"]'),
        highlights: el.querySelectorAll('[data-highlight="true"]').length,
        valid: !!el.querySelector('[data-integrity="VALID"]'),
      };
    });
    const state = `${width}px ${beat}`;
    assert.deepEqual(check.hiddenRows, [], `${state} evidence hidden behind caption`);
    assert.ok(check.verticalOverflow <= 1, `${state} vertical overflow`);
    assert.ok(check.pageOverflow <= 1 && check.sceneOverflow <= 1, `${state} overflow ${JSON.stringify(check)}`);
    if (beat === "live") {
      for (const id of ["MOD-01", "MOD-02"]) assert.ok(check.modules.includes(id), `${state} missing ${id}`);
    }
    if (beat === "review") assert.ok(check.match, `${state} missing diagnosis`);
    if (beat === "hex") assert.equal(check.highlights, 2, `${state} HEX and ASCII`);
    if (beat === "chain") assert.ok(check.valid, `${state} missing integrity`);

    const file = mobile ? `mobile-${beat}.png` : `frame-${index}.png`;
    await panel.screenshot({ path: path.join(out, file) });
    if (!mobile && beat === "review") {
      copyFileSync(path.join(out, file), path.join(out, "aegis-insight-preview.png"));
    }
  }
  await page.emulateMediaFeatures([{ name: "prefers-reduced-motion", value: "reduce" }]);
  await page.reload();
  await scene("chain", true);
  await page.close();
  assert.deepEqual(errors, []);
  console.log(`${width}×${height} · jump, replay, ${beats.length} steps, reduced motion and offline checks passed`);
}

const browser = await puppeteer.launch({
  executablePath: path.resolve(values.chrome),
  headless: true,
  timeout: 120000,
  args: ["--disable-background-networking", "--no-first-run", "--disable-extensions"],
});
try {
  await verify(browser, 1440, 900);
  await verify(browser, 390, 844);
} finally {
  await browser.close();
}

// Each frame is one rendered step. Keep text sharp and share an indexed palette.
execFileSync("ffmpeg", [
  "-v", "error", "-nostdin", "-framerate", "2/5", "-i", "frame-%d.png",
  "-filter_complex", "split[a][b];[a]palettegen[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
  "-loop", "0", "-final_delay", "250", "aegis-insight-demo.gif",
], { cwd: out, stdio: "inherit", windowsHide: true });
console.log("Saved aegis-insight-preview.png and aegis-insight-demo.gif");
