/**
 * Silent, scripted screen recording of the console for the product demo (85 s).
 *
 *   PW=<path to the playwright package> node scripts/record_demo.ts <out dir>
 *
 * How to run it (from the repo root, mock provider, no keys):
 *   make reset
 *   LLM_PROVIDER=mock CORS_ORIGINS=http://localhost:3130 make backend      # API on :8000
 *   cd frontend && npm run build && npx next start -p 3130                 # console
 *   PW=$(npm root -g)/playwright node scripts/record_demo.ts demo/raw      # Node 24
 * demo/ is gitignored; trim raw.webm with the T0 offset from timeline.json.
 *
 * Needs the API (LLM_PROVIDER=mock) and a production console build running, with
 * T-1102 in status "new". Writes <out dir>/raw.webm and <out dir>/timeline.json: every
 * scheduled event with its actual time in seconds from T0 (the first frame of the ticket
 * queue) and T0's offset inside the raw video, for trimming.
 *
 * Node 24 runs this file directly (type stripping); playwright is loaded from $PW so
 * nothing has to be installed into the repo.
 */
import { createRequire } from "node:module";
import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PW ?? "playwright");

const CONSOLE = process.env.CONSOLE_URL ?? "http://localhost:3130";
const README = "https://github.com/magic-peach/erp-incident-copilot#readme";
const OUT = process.argv[2] ?? "demo/raw";
const W = 1920;
const H = 1080;

// A visible cursor: Playwright videos don't draw the mouse. Built with the CSSOM and the
// Web Animations API only, so a page's Content-Security-Policy (GitHub's) doesn't block it.
const CURSOR = `(() => {
  const make = () => {
    if (document.getElementById("__demo_cursor") || !document.body) return;
    const dot = document.createElement("div");
    dot.id = "__demo_cursor";
    const s = dot.style;
    s.setProperty("position", "fixed");
    s.setProperty("left", "0px");
    s.setProperty("top", "0px");
    s.setProperty("width", "20px");
    s.setProperty("height", "20px");
    s.setProperty("margin", "-10px 0 0 -10px");
    s.setProperty("border-radius", "50%");
    s.setProperty("background", "rgba(15, 23, 42, 0.85)");
    s.setProperty("box-shadow", "0 0 0 2px rgba(255, 255, 255, 0.9)");
    s.setProperty("pointer-events", "none");
    s.setProperty("z-index", "2147483647");
    s.setProperty("display", "none");
    document.body.appendChild(dot);
    const pos = window.__demo_pos;
    if (pos) { s.left = pos[0] + "px"; s.top = pos[1] + "px"; s.display = "block"; }
  };
  window.addEventListener("mousemove", (e) => {
    make();
    const dot = document.getElementById("__demo_cursor");
    if (!dot) return;
    dot.style.left = e.clientX + "px";
    dot.style.top = e.clientY + "px";
    dot.style.display = "block";
  }, true);
  window.addEventListener("mousedown", (e) => {
    make();
    const ring = document.createElement("div");
    const s = ring.style;
    s.setProperty("position", "fixed");
    s.setProperty("left", e.clientX + "px");
    s.setProperty("top", e.clientY + "px");
    s.setProperty("width", "20px");
    s.setProperty("height", "20px");
    s.setProperty("margin", "-10px 0 0 -10px");
    s.setProperty("border-radius", "50%");
    s.setProperty("border", "2px solid rgba(79, 70, 229, 0.9)");
    s.setProperty("pointer-events", "none");
    s.setProperty("z-index", "2147483646");
    document.body.appendChild(ring);
    ring.animate(
      [{ transform: "scale(1)", opacity: 0.9 }, { transform: "scale(2.8)", opacity: 0 }],
      { duration: 650, easing: "ease-out" },
    ).onfinish = () => ring.remove();
  }, true);
  document.addEventListener("DOMContentLoaded", make);
})();`;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function main() {
  mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: W, height: H },
    deviceScaleFactor: 1,
    colorScheme: "light",
    locale: "en-US",
    recordVideo: { dir: OUT, size: { width: W, height: H } },
  });
  await context.addInitScript(CURSOR);
  const pageCreated = Date.now();
  const page = await context.newPage();

  // Rest in the empty right margin, clear of the table text.
  let mx = 1720;
  let my = 420;
  let T0 = 0;
  const events: { t: number; event: string }[] = [];
  const now = () => (Date.now() - T0) / 1000;
  const mark = (event: string) => {
    events.push({ t: Number(now().toFixed(3)), event });
    console.log(`${now().toFixed(2).padStart(6)}  ${event}`);
  };
  const at = async (t: number) => {
    const wait = T0 + t * 1000 - Date.now();
    if (wait > 0) await sleep(wait);
    else if (wait < -250) console.log(`        (late by ${(-wait / 1000).toFixed(2)} s for ${t})`);
  };

  // Smooth cursor travel: 30 small page.mouse.move steps, eased, timed against a deadline
  // so slow round trips on a busy machine don't stretch the move.
  const glide = async (x: number, y: number, ms = 900, steps = 30) => {
    const sx = mx;
    const sy = my;
    const start = Date.now();
    for (let i = 1; i <= steps; i++) {
      const k = i / steps;
      const e = k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
      await page.mouse.move(sx + (x - sx) * e, sy + (y - sy) * e);
      const wait = start + k * ms - Date.now();
      if (wait > 0) await sleep(wait);
    }
    mx = x;
    my = y;
    await page.evaluate(([px, py]) => ((window as any).__demo_pos = [px, py]), [x, y]);
  };
  const center = async (loc: any) => {
    const b = await loc.boundingBox();
    if (!b) throw new Error("element not visible");
    return [b.x + b.width / 2, b.y + b.height / 2] as const;
  };
  const glideTo = async (loc: any, ms = 900, dx = 0, dy = 0) => {
    const [x, y] = await center(loc);
    await glide(x + dx, y + dy, ms);
  };
  const click = async () => {
    await page.mouse.down();
    await sleep(70);
    await page.mouse.up();
  };
  // Smooth scroll: a window.scrollBy({behavior: 'smooth'}) step every 40 ms for `ms`, run
  // inside the page. Each step aims at where an eased scroll should be at that moment, so
  // smooth scrolls that interrupt each other don't lose distance; it ends on the target.
  const scroll = async (dy: number, ms: number) => {
    await page.evaluate(
      ([dy0, dur]) =>
        new Promise<void>((resolve) => {
          const from = window.scrollY;
          const max = document.documentElement.scrollHeight - window.innerHeight;
          const d = Math.max(0, Math.min(from + dy0, max)) - from;
          const begin = performance.now();
          const ease = (k: number) => (k < 0.5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2);
          const id = setInterval(() => {
            const k = Math.min(1, (performance.now() - begin) / dur);
            const want = from + d * ease(k);
            window.scrollBy({ top: want - window.scrollY, behavior: "smooth" });
            if (k >= 1) {
              clearInterval(id);
              const settle = performance.now();
              const check = setInterval(() => {
                const left = from + d - window.scrollY;
                if (Math.abs(left) < 2 || performance.now() - settle > 900) {
                  clearInterval(check);
                  resolve();
                } else window.scrollBy({ top: left, behavior: "smooth" });
              }, 60);
            }
          }, 40);
        }),
      [dy, ms],
    );
  };

  // ------------------------------------------------------------------ 0:00-0:10 queue
  await page.goto(CONSOLE + "/");
  const row = page.getByRole("link", { name: /Goods receipt failing in new plant 1100/ });
  await row.waitFor();
  await page.getByText("Synthetic data · no real SAP system").waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.mouse.move(mx, my);
  await sleep(300);
  T0 = Date.now();
  mark("S1 start: ticket queue");
  await at(8.0);
  mark("cursor moves toward T-1102");
  await glideTo(row, 1600, -120, 0);

  // ------------------------------------------------------------------ 0:10-0:25 investigate
  await at(10.0);
  mark("S2 start: click T-1102");
  await click();
  const runBtn = page.getByRole("button", { name: "Run investigation" });
  await runBtn.waitFor();
  await sleep(600);
  mark("ticket page shown");
  await at(13.0);
  await glideTo(runBtn, 900);
  await at(14.0);
  mark("click Run investigation");
  await click();
  await page.getByText("Root cause", { exact: true }).waitFor();
  mark("root cause and citations shown");
  await sleep(600);
  // Hold on the tool-call trace: walk the cursor down it.
  const trace = page.locator("section", { has: page.getByRole("heading", { name: "Investigation" }) });
  const steps = trace.locator("ol > li");
  for (let i = 0; i < (await steps.count()); i++) {
    await glideTo(steps.nth(i), 1100, -60, -8);
    await sleep(1400);
  }
  await glideTo(trace.getByRole("heading", { name: "Model calls" }), 1000, 0, 40);
  mark("holding on the tool-call trace");

  // ------------------------------------------------------------------ 0:25-0:40 citations
  await at(25.0);
  mark("S3 start: move to first citation");
  const rc = page.locator("section", { has: page.getByRole("heading", { name: "Root cause" }) });
  const chips = rc.locator("p.leading-7 button");
  await glideTo(chips.nth(0), 1100);
  await at(26.4);
  mark(`click citation 1: ${await chips.nth(0).textContent()}`);
  await click();
  const close = page.getByRole("button", { name: "Close" });
  await close.waitFor();
  await sleep(600);
  await glide(1500, 400, 1200);
  await at(30.9);
  await glideTo(close, 700);
  mark("close citation 1");
  await click();
  await sleep(600);
  await glideTo(chips.nth(1), 1000);
  await at(33.6);
  mark(`click citation 2: ${await chips.nth(1).textContent()}`);
  await click();
  await close.waitFor();
  await sleep(600);
  await glide(1500, 420, 1000);
  await at(36.9);
  await glideTo(close, 700);
  mark("close citation 2");
  await click();
  await sleep(600);
  await glide(1260, 560, 1200);

  // ------------------------------------------------------------------ 0:40-0:52 diff, confidence
  await at(40.0);
  mark("S4 start: scroll to the proposed fix");
  await scroll(250, 2000);
  const changed = page.locator("tr.bg-amber-50\\/40").first();
  await glideTo(changed, 900, 200, 0);
  mark("hover the changed diff row");
  await at(46.0);
  const confidence = rc.locator("span", { hasText: /^\d+%$/ }).first();
  await glideTo(confidence, 900);
  mark("hover the confidence badge");
  await at(49.5);
  const comment = page.getByPlaceholder("Comment (why you approve or reject)");
  await glideTo(comment, 1300, -200, 0);

  // ------------------------------------------------------------------ 0:52-1:05 approve, roll back
  await at(52.0);
  mark("S5 start: comment and approve");
  await click();
  await sleep(300);
  await page.keyboard.type("Approved for demo", { delay: 55 });
  await sleep(400);
  const approve = page.getByRole("button", { name: "Approve and apply" });
  await glideTo(approve, 900);
  mark("click Approve and apply");
  await click();
  const rollback = page.getByRole("button", { name: "Roll back" });
  await rollback.waitFor();
  mark("applied state shown");
  await sleep(600);
  await glide(mx + 260, my - 140, 1000);
  await at(Math.max(now() + 0.1, 58.6));
  await glideTo(rollback, 900);
  mark("click Roll back");
  await click();
  await page.getByText(/Rolled back by/).waitFor();
  mark("rolled-back state shown");
  await sleep(600);
  await at(62.4);
  await scroll(-250, 1000);
  const auditNav = page.getByRole("link", { name: "Audit log" });
  await glideTo(auditNav, 700);

  // ------------------------------------------------------------------ 1:05-1:12 audit log
  await at(65.0);
  mark("S6 start: click Audit log");
  await click();
  await page.waitForURL("**/audit");
  await page.getByRole("heading", { name: "Audit log" }).waitFor();
  await sleep(600);
  const auditRows = page.locator("tbody tr");
  const n = await auditRows.count();
  mark(`audit log shown (${n} entries)`);
  await glideTo(auditRows.nth(0), 900, 300, 0);
  await glideTo(auditRows.nth(n - 1), 2200, 300, 0);
  await glideTo(auditRows.nth(Math.floor(n / 2)), 1100, 300, 0);

  // ------------------------------------------------------------------ 1:12-1:25 README
  await at(72.0);
  mark("S7 start: open the README on GitHub");
  await page.goto(README, { waitUntil: "domcontentloaded" });
  for (const name of [/^Reject/i, /^Accept/i, /^Dismiss/i]) {
    const btn = page.getByRole("button", { name });
    if (await btn.first().isVisible().catch(() => false)) {
      await btn.first().click();
      mark(`closed a banner (${name})`);
      break;
    }
  }
  const heading = page.locator("article h2", { hasText: /^Evaluation$/ });
  await heading.waitFor();
  await page.mouse.move(mx, my);
  await page.evaluate(([px, py]) => ((window as any).__demo_pos = [px, py]), [mx, my]);
  mark("README loaded");
  await at(73.5);
  await glide(1600, 520, 600);
  const dist = await heading.evaluate((h: Element) => h.getBoundingClientRect().top - 110);
  mark(`scroll ${Math.round(dist)} px to the Evaluation heading`);
  await scroll(dist, 4200);
  // Interrupted smooth scrolls can stop short: correct the last few pixels.
  const rest = await heading.evaluate((h: Element) => h.getBoundingClientRect().top - 110);
  if (Math.abs(rest) > 8) await scroll(rest, 400);
  mark("holding on the Evaluation section");
  const para = page.locator("article h2", { hasText: /^Evaluation$/ }).locator("xpath=../following-sibling::p[1]");
  // Rest the cursor in the margin left of the paragraph, not on its text.
  const pb = await para.boundingBox();
  if (pb) await glide(pb.x - 36, pb.y + pb.height / 2, 1400);
  await at(82.8);
  mark("stillness");
  await at(85.0);
  mark("end");

  await page.close();
  const video = page.video();
  const raw = await video.path();
  await context.close();
  await browser.close();
  renameSync(raw, join(OUT, "raw.webm"));
  const t0Offset = (T0 - pageCreated) / 1000;
  writeFileSync(join(OUT, "timeline.json"), JSON.stringify({ t0Offset, events }, null, 1) + "\n");
  console.log(`raw video: ${join(OUT, "raw.webm")}; T0 at ${t0Offset.toFixed(3)} s into it`);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
