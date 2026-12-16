#!/usr/bin/env node
// Film an animation page into a silent mp4, one frame at a time.
//
//   node render_html.mjs page.html out.mp4 --width 1080 --height 960 --fps 30 --duration 42.5
//
// The page's clock is virtual: performance.now, Date.now, requestAnimationFrame,
// timers and CSS/Web Animations all advance exactly 1/fps per frame, and
// window.__seek(t) is called when the page defines it. Frames go to ffmpeg as
// JPEGs over a pipe, so nothing piles up on disk.

import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

function parse(argv) {
  const opts = { width: 1080, height: 1920, fps: 30, duration: 10, timeout: 30 };
  const pos = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      opts[a.slice(2)] = Number(argv[++i]);
    } else {
      pos.push(a);
    }
  }
  if (pos.length !== 2) {
    console.error("usage: render_html.mjs page.html out.mp4 [--width W --height H --fps N --duration S]");
    process.exit(2);
  }
  return { page: path.resolve(pos[0]), out: path.resolve(pos[1]), ...opts };
}

// Runs in the page before any of its scripts.
const CLOCK = `(() => {
  let now = 0;
  const epoch = 1767225600000; // fixed wall clock: 2026-01-01
  let rafId = 0, timerId = 0;
  let rafs = new Map();
  const timers = new Map();
  performance.now = () => now;
  const RealDate = Date;
  class FakeDate extends RealDate {
    constructor(...a) { if (a.length) super(...a); else super(epoch + now); }
    static now() { return epoch + now; }
  }
  window.Date = FakeDate;
  window.requestAnimationFrame = (cb) => { rafs.set(++rafId, cb); return rafId; };
  window.cancelAnimationFrame = (id) => { rafs.delete(id); };
  window.setTimeout = (cb, ms = 0, ...args) => {
    timers.set(++timerId, { at: now + Math.max(0, ms), cb, args, every: 0 });
    return timerId;
  };
  window.setInterval = (cb, ms = 0, ...args) => {
    const every = Math.max(1, ms);
    timers.set(++timerId, { at: now + every, cb, args, every });
    return timerId;
  };
  window.clearTimeout = window.clearInterval = (id) => { timers.delete(id); };
  let seeded = 0x9e3779b9;
  Math.random = () => {
    seeded ^= seeded << 13; seeded ^= seeded >>> 17; seeded ^= seeded << 5;
    return ((seeded >>> 0) % 1e9) / 1e9;
  };
  window.__advance = (ms) => {
    const target = now + ms;
    for (let guard = 0; guard < 10000; guard++) {
      let next = null;
      for (const [id, t] of timers) if (t.at <= target && (!next || t.at < next[1].at)) next = [id, t];
      if (!next) break;
      const [id, t] = next;
      now = Math.max(now, t.at);
      if (t.every) t.at += t.every; else timers.delete(id);
      try { typeof t.cb === "function" ? t.cb(...t.args) : eval(t.cb); } catch (e) { console.error(e); }
    }
    now = target;
    const due = rafs; rafs = new Map();
    for (const cb of due.values()) { try { cb(now); } catch (e) { console.error(e); } }
  };
})();`;

async function main() {
  const o = parse(process.argv.slice(2));
  if (!existsSync(o.page)) throw new Error(`no page at ${o.page}`);
  const frames = Math.max(1, Math.round(o.duration * o.fps));
  const browser = await chromium.launch({
    args: ["--autoplay-policy=no-user-gesture-required", "--enable-unsafe-swiftshader", "--use-angle=swiftshader"],
  });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: o.width, height: o.height }, deviceScaleFactor: 1 });
    page.on("pageerror", (e) => errors.push(String(e && e.message ? e.message : e)));
    page.on("console", (m) => { if (m.type() === "error") console.error(`  page console: ${m.text().slice(0, 200)}`); });
    await page.addInitScript(CLOCK);
    await page.goto(pathToFileURL(o.page).href, { waitUntil: "load", timeout: o.timeout * 1000 });
    await page.waitForFunction(
      () => window.__ready === true || document.readyState === "complete",
      null,
      { timeout: o.timeout * 1000 },
    );
    // Give pages that set __ready late a moment of virtual time.
    await page.evaluate(() => window.__advance(0));
    const hasSeek = await page.evaluate(() => typeof window.__seek === "function");
    if (!hasSeek) console.error("note: page has no window.__seek; filming on the virtual clock only");
    if (errors.length) throw new Error(`page errors while loading:\n${errors.join("\n")}`);

    const ff = spawn("ffmpeg", [
      "-y", "-loglevel", "error",
      "-f", "image2pipe", "-framerate", String(o.fps), "-c:v", "mjpeg", "-i", "-",
      "-frames:v", String(frames),
      "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
      o.out,
    ], { stdio: ["pipe", "inherit", "inherit"] });
    const done = new Promise((res, rej) => ff.on("close", (c) => (c === 0 ? res() : rej(new Error(`ffmpeg exited ${c}`)))));

    const step = 1000 / o.fps;
    for (let i = 0; i < frames; i++) {
      const t = i / o.fps;
      await page.evaluate(async ({ t, step, first }) => {
        if (!first) window.__advance(step);
        for (const a of document.getAnimations()) { a.pause(); a.currentTime = t * 1000; }
        if (typeof window.__seek === "function") await window.__seek(t);
      }, { t, step, first: i === 0 });
      const jpg = await page.screenshot({ type: "jpeg", quality: 90 });
      if (!ff.stdin.write(jpg)) await new Promise((r) => ff.stdin.once("drain", r));
      if (errors.length) throw new Error(`page error at ${t.toFixed(2)}s:\n${errors.join("\n")}`);
      if (i % Math.round(o.fps * 5) === 0) process.stdout.write(`  frame ${i}/${frames}\n`);
    }
    ff.stdin.end();
    await done;
  } finally {
    await browser.close();
  }
}

main().catch((e) => {
  console.error(String(e && e.stack ? e.stack : e).slice(0, 3000));
  process.exit(1);
});
