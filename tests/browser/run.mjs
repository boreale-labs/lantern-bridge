// The admin pages in a real browser, at a desktop and a phone width: what the HTML tests cannot see.
// Usage: node tests/browser/run.mjs   (needs `playwright`; starts tests/browser/serve.py itself)
// ONLY="menu|tabs" runs the tests whose name matches; PORT lets two runs share a machine (each takes the ten that follow).
// SHARD="2/3" runs every third test from the second: the CI splits the run between machines. RESULTS=<file> writes
// what each test did and how long it took, as JSON, for the run's summary (tools/ci_summary.py).
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHmac } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, request } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const engines = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || "playwright");
const ENGINE = process.env.ENGINE || "chromium"; // or firefox, webkit
const PORT = process.env.PORT || "8765";
const BASE = `http://127.0.0.1:${PORT}/admin`;
const PASSWORD = "correct horse battery staple";
const BREWS = "homebrew/source/31a81670bab36e7a"; // Bivouac: the first 16 digits of the SHA-256 of its address

const server = spawn(process.env.PYTHON || "python", ["tests/browser/serve.py", PORT], { stdio: ["ignore", "pipe", "inherit"] });
await new Promise((resolve, reject) => {
  server.stdout.on("data", (chunk) => String(chunk).includes("ready") && setTimeout(resolve, 500));
  server.on("exit", (code) => reject(new Error(`the test server stopped (${code})`)));
});

// CHROME: a browser already on the machine (the CI runner's Chrome); without it Playwright's own Chromium
// `bridge.lan` is this machine too: a name of a local network, which a browser does not trust as it does 127.0.0.1
const args = ["--host-resolver-rules=MAP bridge.lan 127.0.0.1"];
const browser = await engines[ENGINE].launch({
  chromium: process.env.CHROME ? { executablePath: process.env.CHROME, args: [...args, "--no-sandbox"] } : { args },
  firefox: { firefoxUserPrefs: { "network.dns.localDomains": "bridge.lan" } },
  webkit: {},
}[ENGINE]);
// `?m=` names what was saved, and the page takes it out of the address at once: the address it came with is kept here
const bare = browser.newContext.bind(browser);
browser.newContext = async (options) => {
  const context = await bare(options);
  await context.addInitScript(() => { window.cameWith = location.href; });
  // the WebKit of Playwright on Linux has no push service behind it, and falls over as soon as it is asked
  if (ENGINE === "webkit") await context.addInitScript(() => { delete window.PushManager; });
  return context;
};
const landed = (page, address) =>
  page.waitForFunction((words) => {
    if (document.readyState !== "complete" || !new RegExp(words).test(window.cameWith)) return false;
    window.cameWith = ""; // the next wait is for another page
    return true;
  }, address.source);
// What an engine says of a page one leaves while it still loads or listens is no fault of the page: WebKit of its
// streams, Firefox of its fonts. And Firefox asks for /favicon.ico beside an answer that is no page.
const leaving = /^EventSource cannot load .* due to access control checks|downloadable font: download failed .* status=2152398850|FaviconLoader/;
const fault = (error) => !leaving.test(String(error).replace(/^\[?(JavaScript )?Error: "?/, ""));
let failed = 0;
const only = new RegExp(process.env.ONLY || "");
const [shard, shards] = (process.env.SHARD || "1/1").split("/").map(Number);
assert.ok(shard >= 1 && shard <= shards, `SHARD=${process.env.SHARD} names no shard`);
const results = [];
let seen = 0;
const test = async (name, size, body, chromiumOnly = false) => {
  if (!only.test(name)) return;
  if (seen++ % shards !== shard - 1) return;
  if (chromiumOnly && ENGINE !== "chromium") return console.log(`skip ${name}: it is driven by Chromium's own protocol`);
  const context = await browser.newContext({ viewport: size });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (error) => fault(error) && errors.push(String(error)));
  const started = Date.now();
  const done = (failure) => results.push({ name, seconds: (Date.now() - started) / 1000, ...(failure && { failure }) });
  try {
    await page.goto(`${BASE}/login`);
    await page.fill("input[name=name]", "boss");
    await page.fill("input[name=password]", PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.waitForURL(`${BASE}/`);
    await body(page);
    assert.deepEqual(errors, [], "no script error");
    console.log(`ok   ${name}`);
    done();
  } catch (error) {
    failed++;
    done(error.message);
    console.log(`FAIL ${name}\n     ${error.message}`);
  } finally {
    await context.close();
  }
};
const noSideScroll = (page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

// the editor of messages: what is typed in its box, and the marks it gives to the bridge
const write = async (page, words) => { await page.getByRole("textbox", { name: "Message" }).click(); await page.keyboard.type(words); };
const marked = (page) => page.evaluate(() => document.querySelector("[name=body]").value);

// a message that was sent leaves once the seconds to cancel it are over (three of them here: serve.py)
const left = async (page) => {
  await page.locator("[data-leaving]").waitFor();
  await page.locator("[data-leaving]").waitFor({ state: "detached" });
  await page.locator("#toasts").getByText("Message sent.").waitFor();
};

const topics = ["services", "general", "about", "speed", "networks", "limits", "queue", "cache", "inbox", "atlas", "notifications", "mail", "integrations", "api", "webhooks", "webhooks/new", "feeds", "access", "sites", "two-factor", "messages", "requests", "pickups", "offline", "app-backups", "telemetry", "rankings", "backup", "transfer"].map((key) => `config/${key}`);
const since = ["statistics", "statistics/fleet", "statistics/play", "statistics/games"].map((path) => `${path}?since=0100AAAA00000000%3A0`);

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: every page fits the width`, size, async (page) => {
    for (const path of ["", "library", "library/arrivals", "activity", "developer", "logs", "pairings", "config", ...topics, "connections", "connections/recipes", "config/api/new", "operators", "me", "me/feed", "sessions", "status", "maintenance", "diagnostic", "messages", "messages/new", "messages/with/noah", "messages/consoles", "messages/sent", "messages/outbox", "requests", "requests?kind=declined", "accounts", "accounts/noah", "accounts/noah/requests", "accounts/noah/access", "accounts?kind=mail", "devices", "activity/traffic", "activity/network", "activity/queue", "activity?kind=bridge", "invitations", "invitations/new", "invitations/new?user=noah", "homebrew", BREWS, `${BREWS}/amber-clock`, `${BREWS}/tidewatch`, `${BREWS}/old-lagoon`, `${BREWS}/root-kit-bag`, "sources", "mirrors", "standby", "bridges", "bridges/new", "bridges/to/holiday-home", "statistics/messages", "app-backups", "telemetry", "statistics", "statistics/play", "statistics/play?weeks=12", "statistics/play?weeks=52", "statistics?days=365", "statistics/fleet", "statistics/fleet?days=90&field=firmware&op=ge&value=23.0.1", "statistics/play?compare=1", "statistics/games", "statistics/consoles", "statistics/rankings", ...since]) {
      await page.goto(`${BASE}/${path}`);
      assert.ok(await noSideScroll(page), `${path || "overview"} scrolls sideways`);
      const wide = await page.evaluate(() => [...document.querySelectorAll(".scroll:has(>table.list)")].filter((el) => el.scrollWidth > el.clientWidth + 1).length);
      assert.equal(wide, 0, `a list of ${path || "overview"} scrolls sideways`);
      const tall = await page.evaluate(() => Math.max(0, ...[...document.querySelectorAll("table.list tbody tr")].map((el) => el.offsetHeight)));
      assert.ok(tall < 400, `a row of ${path || "overview"} is ${tall} px high`);
    }
  });

  await test(`${label}: an operator makes the feed of what needs attention, and ends it from the settings`, size, async (page) => {
    await page.goto(`${BASE}/me/feed`);
    await page.getByRole("button", { name: "Create the feed" }).click();
    const address = await page.locator(".given code").innerText();
    assert.match(address, /\/feeds\/[\w-]{43}\.atom$/);
    assert.ok(await noSideScroll(page), "the address scrolls sideways");
    const read = await page.request.get(address);
    assert.equal(read.status(), 200);
    assert.match(await read.text(), /Needs attention on/);
    await page.goto(`${BASE}/config/feeds`);
    assert.ok(!(await page.content()).includes(address), "the list never gives an address");
    assert.ok(await noSideScroll(page), "the list scrolls sideways");
    await page.locator("#feeds").getByRole("button", { name: "Delete the feed of boss" }).click();
    await page.locator("dialog[open]").getByRole("button", { name: "Delete" }).click();
    await page.locator("#toasts").getByText("The feed is deleted").waitFor();
    assert.equal((await page.request.get(address)).status(), 404);
  });

  await test(`${label}: a token of the API is made, asked twice when it can do harm, shown once and revoked`, size, async (page) => {
    const name = `Nightly ${label}`;
    await page.goto(`${BASE}/config/api`);
    await page.getByRole("link", { name: "Create a token" }).click();
    await page.getByLabel("Name", { exact: true }).fill(name);
    const box = page.getByRole("checkbox", { name: /^Delete game files/ });
    assert.ok(await box.isHidden(), "the rights are there for Custom only");
    await page.getByRole("radio", { name: /^Custom/ }).check();
    await box.check();
    assert.ok(await noSideScroll(page), "the rights scroll sideways");
    await page.getByRole("button", { name: "Create the token" }).click();
    await page.getByText("It can erase game files from the disk, for good.").waitFor();
    assert.equal(await page.locator("code.secret").count(), 0, "nothing is made before the answer");
    await page.getByRole("button", { name: "Change the token" }).click();
    assert.ok(await box.isChecked(), "the form comes back as it was");
    await page.getByRole("button", { name: "Create the token" }).click();
    await page.getByRole("button", { name: "Create it anyway" }).click();
    const secret = await page.locator("code.secret").innerText();
    assert.match(secret, /^lbr_/);
    assert.ok(await noSideScroll(page), "the token scrolls sideways");
    const ask = () => fetch(`${new URL(BASE).origin}/api/bridge/v1/token`, { headers: { Authorization: `Bearer ${secret}` } });
    assert.deepEqual((await (await ask()).json()).rights, ["files.delete"]);
    await page.getByRole("link", { name: "See the tokens" }).click();
    assert.ok(!(await page.content()).includes(secret), "the token is shown again");
    await page.locator("table.tokens").getByRole("link", { name }).click();
    await page.getByRole("heading", { name: "Narrow it" }).waitFor();
    assert.ok(await noSideScroll(page), "the card of the token scrolls sideways");
    await page.goto(`${BASE}/config/api`);
    await page.getByRole("button", { name: `Revoke ${name}` }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Revoke" }).click();
    await landed(page, /m=token_revoked$/);
    assert.equal((await ask()).status, 401, "a revoked token still opens something");
  });

  await test(`${label}: a console's page has its landscape, its lists and its access, within the width`, size, async (page) => {
    await page.goto(`${BASE}/devices`);
    await page.locator("table.fleet tbody tr", { hasText: "The console of the big living room" }).first().locator("a[href^='/admin/devices/']").first().click();
    await page.waitForURL(/\/admin\/devices\/[^/]+$/);
    const where = page.url().split("?")[0];
    assert.equal(await page.locator(".shore svg:visible").count(), 1, "one drawing of the landscape at a time");
    const list = await page.locator(".played").boundingBox();
    assert.ok(list && list.width > 200 && list.height > 40, "the games of the console are not on the page");
    for (const path of ["", "?view=homebrew", "?view=history", "?history=all", "/access"]) {
      await page.goto(`${where}${path}`);
      const folded = page.locator("main details:not([open]) > summary:visible");
      while (await folded.count()) await folded.first().click();
      assert.ok(await noSideScroll(page), `the console's page ${path} scrolls sideways`);
    }
    await page.goto(where);
    await page.getByRole("link", { name: "Change the access" }).click();
    await page.waitForURL(`${where}/access`);
  });

  await test(`${label}: the home page counts what the consoles that share it downloaded`, size, async (page) => {
    await page.locator("ol li", { hasText: "Kite Race" }).waitFor();
    await page.locator("a[href='/admin/statistics/games?days=7']").click();
    await page.waitForURL(/\/statistics\/games\?days=7$/);
  });

  await test(`${label}: a filter of the statistics is added, kept from page to page and removed`, size, async (page) => {
    await page.goto(`${BASE}/statistics/fleet?days=7`);
    await page.locator(".filters summary").click();
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    const form = page.locator(".choices form", { has: page.locator("input[value=received]") });
    await form.getByRole("spinbutton").fill("12");
    await form.getByRole("button", { name: "Add" }).click();
    await page.waitForURL(/\/statistics\/fleet\?days=7&filter=/);
    await page.locator(".tabs").getByRole("link", { name: "Consoles", exact: true }).click();
    await page.waitForURL(/\/statistics\/consoles\?days=7&filter=/);
    assert.ok(await noSideScroll(page), "the filters scroll sideways");
    await page.getByRole("link", { name: "Remove this filter: Received: in the last 12 days" }).click();
    await page.waitForURL(/\/statistics\/consoles\?days=7$/);
  });

  await test(`${label}: the downloads answer before anything is chosen, and the period is one button`, size, async (page) => {
    await page.goto(`${BASE}/statistics`);
    const first = await page.locator(".answer").boundingBox();
    assert.ok(first && first.y + first.height < size.height, "the first figure is below the first screen");
    for (const name of ["Who downloads", "What they take", "When", "From where", "What is missing"]) {
      assert.ok(await page.getByRole("region", { name, exact: true }).isVisible(), `no answer to: ${name}`);
    }
    const ends = await page.locator(".plot .tick:visible").evaluateAll((all) => all.map((one) => one.getBoundingClientRect()).map(({ left, right }) => [left, right]));
    ends.slice(1).forEach(([left], n) => assert.ok(left > ends[n][1], "two dates touch under the chart"));
    assert.equal(await page.locator(".heat tbody td").count(), 7 * 12);
    const panel = page.locator(".drop .panel");
    assert.ok(!(await panel.isVisible()));
    await page.locator(".drop > summary").click();
    assert.ok((await panel.isVisible()) && (await noSideScroll(page)), "the period scrolls the page sideways");
    await page.keyboard.press("Escape");
    assert.ok(!(await panel.isVisible()), "Escape leaves the period open");
    await page.locator(".drop > summary").click();
    await page.getByRole("link", { name: "365 days", exact: true }).click();
    await page.waitForURL(/\/statistics\?days=365$/);
    assert.ok((await page.locator(".plot .gap").count()) > 0, "the weeks before the bridge are not a gap");
  });

  await test(`${label}: with a filter, the chart is of the consoles with a history`, size, async (page) => {
    await page.goto(`${BASE}/statistics/fleet?field=firmware&op=ge&value=23.0.1`);
    await page.getByText("Drawn from the consoles that have a history: 1 of the 1 chosen.").waitFor();
    assert.ok((await page.locator(".plot .gap").count()) > 0, "the days before the history are not drawn as a gap");
    assert.ok((await page.locator(".plot .older").count()) > 0 && (await page.locator(".plot .newest").count()) > 0);
    await page.locator(".viewbar > .drop > summary").click();
    await page.getByRole("link", { name: "7 days", exact: true }).click();
    await page.waitForURL(/\/statistics\/fleet\?days=7&filter=/);
    assert.equal(await page.locator(".plot .day").count(), 7, "the chart does not follow the period");
  });

  await test(`${label}: the statistics start from a version, and a filter asks who has not downloaded it`, size, async (page) => {
    await page.goto(`${BASE}/statistics/games`);
    await page.locator(".viewbar > .drop > summary").click();
    await page.locator("select[name=since]").selectOption({ index: 0 });
    await page.locator("form", { has: page.locator("select[name=since]") }).getByRole("button", { name: "Show" }).click();
    await page.waitForURL(/\/statistics\/games\?since=/);
    await page.locator(".filters summary").click();
    const form = page.locator(".choices form", { has: page.locator("select[data-when]") });
    const [days, start] = [form.locator("input[name=value]"), form.locator("input[name=start]")];
    assert.ok((await days.isVisible()) && !(await start.isVisible()), "only what the choice needs is shown");
    await form.locator("select[data-when]").selectOption("between");
    assert.ok(!(await days.isVisible()) && (await start.isVisible()), "two times are asked for");
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    await form.locator("select[data-when]").selectOption("arrived");
    await form.locator("select[name=op]").selectOption("not_done");
    await form.getByRole("button", { name: "Add" }).click();
    await page.waitForURL(/\/statistics\/games\?since=.*filter=/);
    assert.ok((await page.locator(".filters").innerText()).includes("not downloaded since"));
  });

  await test(`${label}: typing another number of accounts picks it`, size, async (page) => {
    await page.goto(`${BASE}/config/rankings`);
    assert.ok(await page.locator(".levels input[type=radio][value='1']").isChecked());
    await page.locator(".levels input[type=number]").fill("7");
    assert.ok(await page.locator("#rankings-other").isChecked(), "the number typed is not the one chosen");
    assert.ok(await noSideScroll(page), "the setting scrolls sideways");
  });

  await test(`${label}: the library filters as you type`, size, async (page) => {
    await page.goto(`${BASE}/library`);
    await page.fill("#q", "harbor");
    await page.waitForURL(/q=harbor/);
    const text = await page.locator("main").innerText();
    assert.ok(text.includes("Night Harbor") && !text.includes("Aurora Quest"));
  });

  await test(`${label}: the QR code of a device leads to its approval, through the sign-in`, size, async (page) => {
    const origin = new URL(BASE).origin;
    const asked = await (await fetch(`${origin}/api/lantern/v1/pairing`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ schema: 1, device: "Living room", scopes: ["library"] }),
    })).json();
    const poll = () => fetch(new URL(asked.poll, origin));
    await page.context().clearCookies(); // the phone that scans the code is signed in nowhere
    await page.goto(asked.verify_complete);
    assert.ok((await page.locator("main").innerText()).includes("3F9A 1C07 B2E4 55D0"), "the key, before any password");
    await page.getByRole("link", { name: "I run this server" }).click();
    await page.fill("input[name=name]", "boss");
    await page.fill("input[name=password]", PASSWORD);
    await page.locator("main").getByRole("button", { name: "Sign in" }).click();
    const text = await page.locator("main").innerText(); // the device's name is on the followed pairing, above its card
    assert.ok(text.includes("Living room") && text.includes(asked.code) && text.includes("3F9A 1C07 B2E4 55D0"), text);
    assert.equal(await page.locator("[data-pairing]").getAttribute("data-state"), "seen", "the device is told somebody looks");
    assert.ok(await noSideScroll(page), "the page scrolls sideways");
    assert.ok(await page.locator(".compare").evaluate((el) => el.scrollWidth <= el.clientWidth), "the key is cut");
    assert.equal((await poll()).status, 202, "looking approves nothing");
    await page.getByRole("button", { name: "Approve" }).click();
    await page.waitForURL(/\/pair\?.*after=/); // the page stays on this pairing and follows it
    const stage = page.locator("[data-pairing]");
    assert.equal(await stage.getAttribute("data-state"), "approved");
    assert.ok(await noSideScroll(page), "the followed pairing scrolls sideways");
    await new Promise((resolve) => setTimeout(resolve, asked.interval * 1000));
    const token = await poll();
    assert.equal(token.status, 200);
    assert.deepEqual((await token.json()).scopes, ["library"]);
    await page.waitForFunction(() => document.querySelector("[data-pairing]").dataset.state === "taken", null, { timeout: 8000 });
  });

  await test(`${label}: the code of a device is written as the device shows it, and read from its QR code`, size, async (page) => {
    await page.goto(`${BASE}/pair`);
    const field = page.locator("input[name=code]");
    await field.pressSequentially("kq4m");
    assert.equal(await field.inputValue(), "KQ4M-");
    await page.keyboard.press("Backspace");
    assert.equal(await field.inputValue(), "KQ4", "erasing the dash erases what is before it");
    await field.pressSequentially("m7txd99");
    assert.equal(await field.inputValue(), "KQ4M-7TXD", "two groups of four and no more");
    await field.fill(" kq4m 7txd ");
    assert.equal(await field.inputValue(), "KQ4M-7TXD");
    assert.ok(await noSideScroll(page));
    // a picture drawn here stands for the camera
    await page.evaluate(async (text) => {
      const { encodeQR } = await import("/admin/static/qr-code.js");
      const bits = encodeQR(text, "raw"), cell = 8, canvas = document.createElement("canvas");
      canvas.width = canvas.height = (bits.length + 8) * cell;
      const pen = canvas.getContext("2d");
      const draw = () => {
        pen.fillStyle = "#fff";
        pen.fillRect(0, 0, canvas.width, canvas.height);
        pen.fillStyle = "#000";
        bits.forEach((row, y) => row.forEach((on, x) => on && pen.fillRect((x + 4) * cell, (y + 4) * cell, cell, cell)));
      };
      navigator.mediaDevices.getUserMedia = async () => {
        const stream = canvas.captureStream(15);
        window.tracks = stream.getTracks();
        draw();
        setInterval(draw, 60);
        return stream;
      };
    }, `${new URL(BASE).origin}/pair?code=AAAA2222`);
    await page.getByRole("button", { name: "Scan the QR code" }).click();
    await page.waitForSelector("[data-say=read]:not([hidden])", { timeout: 15000 });
    assert.equal(await field.inputValue(), "AAAA-2222");
    assert.ok(await page.evaluate(() => window.tracks.every((track) => track.readyState === "ended")), "the camera is off");
  }, true);

  await test(`${label}: a title page opens from the shelf`, size, async (page) => {
    await page.goto(`${BASE}/library`);
    await page.getByText("Kite Race").first().click();
    await page.waitForURL(/library\/0100CCCC00000000/);
    assert.ok((await page.locator("main").innerText()).includes("Kite Race"));
  });

  await test(`${label}: the activity block follows the server by a stream`, size, async (page) => {
    await page.goto(`${BASE}/activity`);
    const got = page.waitForResponse((r) => r.url().includes("/admin/live") && r.headers()["content-type"].startsWith("text/event-stream"));
    await page.reload();
    await got;
    // the first message of the stream is the block's content: the page stores it when it applies it
    await page.waitForFunction(() => document.querySelector("[data-live]").dataset.html !== undefined, null, { timeout: 4000 });
  });

  await test(`${label}: without EventSource the block is asked again every two seconds`, size, async (page) => {
    await page.addInitScript(() => { Object.defineProperty(window, "EventSource", { value: undefined }); });
    await page.goto(`${BASE}/activity`);
    const live = page.locator("#now");
    await live.evaluate((el) => { el.innerHTML = "<p id=stale>stale</p>"; });
    await page.waitForSelector("#stale", { state: "detached", timeout: 6000 });
  });
}

await test("phone: under a finger, no field is small enough for an iPhone to zoom in on it", { width: 390, height: 800 }, async (page) => {
  if (ENGINE === "firefox") return; // Playwright has no touch phone in Firefox
  const context = await browser.newContext({ viewport: { width: 390, height: 800 }, isMobile: true, hasTouch: true, storageState: await page.context().storageState() });
  try {
    const phone = await context.newPage();
    for (const path of ["library", "config", "accounts", "accounts/noah/access", "devices", "invitations/new", "messages/new", "messages/consoles", "requests", "statistics/play", "statistics/consoles", "bridges/new"]) {
      await phone.goto(`${BASE}/${path}`);
      const small = await phone.evaluate(() => [...document.querySelectorAll("input:not([type=checkbox],[type=radio],[type=hidden],[type=file],[type=color],[type=range]), select, textarea")].filter((el) => parseFloat(getComputedStyle(el).fontSize) < 16).map((el) => el.name || el.id));
      assert.deepEqual(small, [], `small fields on ${path}`);
      assert.ok(await noSideScroll(phone), `${path} scrolls sideways`);
    }
  } finally {
    await context.close();
  }
});

await test("phone: a table row becomes a labelled card", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/accounts`);
  assert.ok((await page.locator("td[data-label]").count()) > 0, "cells carry their column's name");
});

await test("what was saved is said once, and the address keeps nothing of it", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/accounts?m=saved&q=lea`);
  await page.locator(".toast").first().waitFor();
  assert.equal(new URL(page.url()).search, "?q=lea");
  await page.reload();
  assert.equal(await page.locator(".toast").count(), 0, "said again by the page loaded again");
});

await test("phone: every button of the lists is wide enough for a finger", { width: 390, height: 800 }, async (page) => {
  for (const path of ["statistics/rankings", "library", "sources", "mirrors", "standby", "bridges", "bridges/new", "bridges/to/holiday-home", "requests", "operators", "messages/outbox"]) {
    await page.goto(`${BASE}/${path}`);
    const small = await page.evaluate(() => [...document.querySelectorAll("main button:not(.peek)")].filter((el) => el.checkVisibility()).map((el) => [el.textContent.trim() || el.ariaLabel, Math.round(el.getBoundingClientRect().height)]).filter(([, height]) => height < 44));
    assert.deepEqual(small, [], `${path}: buttons under 44 px`);
  }
});

await test("a page that cannot be shown says so in the frame of the others", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/nowhere`);
  await page.getByRole("heading", { level: 1 }).waitFor();
  assert.ok(await noSideScroll(page));
  await page.locator("main").getByRole("link").last().click();
  await page.waitForURL(`${BASE}/`);
});

const focused = (page, selector) => page.locator(selector).evaluate((el) => el === document.activeElement);

await test("desktop: the menu stays at the side, the tabs lead to the other pages of an entry", { width: 1280, height: 800 }, async (page) => {
  const menu = page.locator("#menu");
  assert.ok(await menu.isVisible() && !(await page.locator(".tabbar").isVisible()) && !(await page.locator(".phonebar").isVisible()));
  await menu.getByRole("link", { name: "Settings" }).click();
  await page.waitForURL(/\/config$/);
  await menu.getByRole("link", { name: "Statistics" }).click();
  await page.waitForURL(/\/statistics$/);
  await page.locator(".tabs").getByRole("link", { name: "Play time" }).click();
  await page.waitForURL(/\/statistics\/play$/);
  assert.equal(await page.locator("h1").innerText(), "Statistics", "the title is the entry's");
  assert.equal(await page.locator(".tabs [aria-current=page]").innerText(), "Play time");
  assert.equal(await menu.locator("[aria-current]").count(), 1);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  const top = (await menu.boundingBox()).y;
  assert.ok(Math.abs(top) < 1, `the menu does not leave with the page (${top})`);
});

await test("desktop: the operator's box closes with Escape or a click elsewhere, and gives the focus back", { width: 1280, height: 800 }, async (page) => {
  const [button, box] = [page.locator(".side .operator"), page.locator("#me")];
  await button.focus();
  await page.keyboard.press("Enter");
  assert.ok(await box.getByRole("link", { name: "My account" }).isVisible());
  const at = await box.boundingBox();
  assert.ok(at.x >= 0 && at.y >= 0 && at.y + at.height <= 800, "the box is inside the screen");
  await page.keyboard.press("Escape");
  assert.ok(!(await box.isVisible()) && (await focused(page, ".side .operator")), "Escape closes it and gives the focus back");
  await button.click();
  await page.mouse.click(900, 20);
  assert.ok(!(await box.isVisible()), "a click elsewhere closes it");
  await button.click();
  await box.getByRole("button", { name: "Sign out" }).click();
  await page.waitForURL(/\/login/);
});

await test("phone: a bar at the bottom, whose Menu opens every page and gives the focus back", { width: 390, height: 800 }, async (page) => {
  const [bar, menu, button] = [page.locator(".tabbar"), page.locator("#menu"), page.locator(".tabbar button")];
  assert.deepEqual((await bar.locator("a > span:not(.dot), button > span:not(.dot)").allInnerTexts()), ["Home", "Library", "Messages", "Consoles", "Menu"]);
  assert.ok(!(await menu.isVisible()));
  await button.click();
  assert.ok(await menu.getByRole("link", { name: "Health and logs" }).isVisible());
  assert.ok(await noSideScroll(page));
  await page.keyboard.press("Escape");
  assert.ok(!(await menu.isVisible()) && (await focused(page, ".tabbar button")), "Escape closes it and gives the focus back");
  await button.click();
  await menu.getByRole("link", { name: "Accounts" }).click();
  await page.waitForURL(/\/accounts$/);
  assert.ok(await page.locator(".tabbar button[data-here]").count(), "the bar says the page is behind Menu");
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  const [end, top] = [await page.locator("footer").boundingBox(), await bar.boundingBox()];
  assert.ok(end.y + end.height <= top.y + 1, "the bar covers nothing at the end of the page");
});

await test("a homebrew that may damage a console is offered only once its risks are ticked", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/${BREWS}/amber-clock`);
  const [risks, offer] = [await page.locator(".risks").boundingBox(), await page.locator("#offer").boundingBox()];
  assert.ok(risks.y < offer.y, "the risks come before the button");
  await page.locator("#offer button.danger").click();
  assert.ok(page.url().endsWith("/amber-clock") && await page.locator("#offer .danger").isVisible(), "the browser asks for the box");
  await page.locator("#offer input[name=read]").check();
  await page.locator("#offer button.danger").click();
  await page.getByRole("button", { name: "Stop offering it" }).click();
  await page.locator("#offer input[name=read]").waitFor();
});

await test("the catalogue of a source is searched by author, and its icons have a letter without a picture", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/${BREWS}`);
  await page.locator("input[type=search]").fill("moss-lab");
  await page.waitForFunction(() => document.querySelectorAll(".brews .game").length === 4);
  assert.equal(await page.locator(".brews .cover").first().innerText(), "SL");
  const [icon, words] = [await page.locator(".brews .cover").first().boundingBox(), await page.locator(".brews .meta").first().boundingBox()];
  assert.ok(icon.width < 100 && icon.x + icon.width <= words.x, "the icon stays beside the words");
});

await test("phone: what the frame of the pages lets one touch is 44 px at least", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/accounts`);
  const small = () => page.evaluate(() => [...document.querySelectorAll(".phonebar button, .tabbar > *, .tabs a, .pagehead .do > *, .side a, .side button, .mebox a, .mebox button, .mebox summary")]
    .filter((el) => el.checkVisibility()).map((el) => [el.className || el.textContent.trim(), el.getBoundingClientRect()])
    .filter(([, r]) => r.width < 43.5 || r.height < 43.5).map(([name, r]) => `${name} ${r.width}x${r.height}`));
  assert.deepEqual(await small(), []);
  await page.locator(".tabbar button").click();
  assert.deepEqual(await small(), []);
  await page.keyboard.press("Escape");
  await page.locator(".phonebar [popovertarget=me]").click();
  await page.locator(".langmenu summary").click();
  assert.deepEqual(await small(), []);
});

for (const [label, size] of [["desktop", { width: 1280, height: 500 }], ["phone", { width: 390, height: 600 }]]) {
  await test(`${label}: the keyboard skips the menu, and the focus never hides behind a bar`, size, async (page) => {
    await page.goto(`${BASE}/config/telemetry`);
    await page.keyboard.press("Tab");
    assert.ok(await focused(page, ".skip"), "the first stop is the way past the menu");
    await page.keyboard.press("Enter");
    assert.ok(await focused(page, "main"));
    for (let n = 0; n < 60; n++) {
      await page.keyboard.press("Tab");
      const look = () => page.evaluate(() => {
        const el = document.activeElement;
        if (!el || !el.closest("main")) return null;
        const r = el.getBoundingClientRect();
        const bars = [...document.querySelectorAll(".phonebar, .tabbar")].filter((b) => b.checkVisibility()).map((b) => b.getBoundingClientRect());
        const [top, bottom] = [Math.max(0, ...bars.filter((b) => b.top <= 0).map((b) => b.bottom)), Math.min(innerHeight, ...bars.filter((b) => b.top > 0).map((b) => b.top))];
        return r.bottom > top + 4 && r.top < bottom - 4 ? "" : `${el.tagName} ${el.name || el.textContent.trim().slice(0, 30)}: ${r.top}-${r.bottom} (${top}-${bottom})`;
      });
      let seen = await look();
      for (let tries = 0; seen && tries < 10; tries++) { await page.waitForTimeout(50); seen = await look(); } // WebKit scrolls a moment later
      if (seen === null) break;
      assert.equal(seen, "", "hidden behind a bar");
    }
  });
}

await test("the menu, the tabs and the operator's box work without script", { width: 390, height: 800 }, async (page) => {
  const context = await browser.newContext({ viewport: { width: 390, height: 800 }, javaScriptEnabled: false, reducedMotion: "reduce", storageState: await page.context().storageState() });
  const bare = await context.newPage();
  await bare.goto(`${BASE}/`);
  await bare.locator(".tabbar button").click();
  await bare.locator("#menu").getByRole("link", { name: "Settings" }).click();
  await bare.waitForURL(/\/config$/);
  await bare.locator(".phonebar [popovertarget=me]").click();
  await bare.locator("#me").getByRole("button", { name: "Light" }).click();
  await bare.waitForURL(/\/config$/);
  assert.equal(await bare.locator("html").getAttribute("data-theme"), "light");
  await context.close();
});

await test("desktop: the search shortcut", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/library`);
  await page.keyboard.press("/");
  assert.equal(await page.evaluate(() => document.activeElement && document.activeElement.id), "q");
});

await test("light theme: the text of every page has an AA contrast", { width: 1200, height: 900 }, async (page) => {
  await page.context().addCookies([{ name: "lb_theme", value: "light", url: `${BASE}/` }]);
  for (const path of ["", "library", "library/arrivals", "library?view=list", "library/0100AAAA00000000", "activity", "activity/traffic", "activity/network", "activity/queue", "activity/network?period=quarter", "devices", "pairings", "config", ...topics, "connections", "connections/recipes", "config/api/new", "operators", "me", "me/feed", "sessions", "homebrew", BREWS, `${BREWS}/amber-clock`, `${BREWS}/tidewatch`, `${BREWS}/old-lagoon`, `${BREWS}/root-kit-bag`, "sources", "mirrors", "standby", "bridges", "bridges/new", "bridges/to/holiday-home", "logs", "diagnostic", "statistics", "statistics/play?weeks=12", "statistics/play?weeks=52", "statistics?days=365", "statistics/fleet", "statistics/fleet?days=90&field=firmware&op=ge&value=23.0.1", "statistics/play?compare=1", "statistics/games", "statistics/consoles", "statistics/rankings", ...since, "statistics/fleet?field=firmware&op=ge&value=23.0.1", "statistics/fleet?field=firmware&op=ge&value=no", "statistics/messages", "requests", "messages", "messages/sent", "messages/consoles", "messages/consoles?field=firmware&op=ge&value=20.0.0"]) {
    await page.goto(`${BASE}/${path}`);
    const bad = await page.evaluate(() => {
      const lum = (c) => { const a = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2]; };
      const parse = (s) => { const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; const v = m[1].split(/[ ,/]+/).filter(Boolean).map(Number); return { rgb: v.slice(0, 3), a: v.length > 3 ? v[3] : 1 }; };
      const background = (el) => {
        let base = [255, 255, 255];
        const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
        for (const e of chain.reverse()) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0) base = base.map((v, i) => Math.round(c.rgb[i] * c.a + v * (1 - c.a))); }
        return base;
      };
      const out = [];
      for (const el of document.querySelectorAll("body *")) {
        if (!([...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()))) continue;
        if (el.closest(".cover")) continue; // a title's initials sit on a gradient
        if (el.closest(".sr")) continue; // for a screen reader alone: never drawn
        const cs = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        if (cs.visibility === "hidden" || cs.display === "none" || !r.width || !r.height) continue;
        const fg = parse(cs.color);
        if (!fg || fg.a === 0) continue; // text filled by a gradient
        const bg = background(el);
        const mix = fg.rgb.map((v, i) => Math.round(v * fg.a + bg[i] * (1 - fg.a)));
        const hi = Math.max(lum(mix), lum(bg)), lo = Math.min(lum(mix), lum(bg));
        const big = parseFloat(cs.fontSize) >= 24 || (parseFloat(cs.fontSize) >= 18.66 && Number(cs.fontWeight) >= 700);
        const ratio = (hi + 0.05) / (lo + 0.05);
        if (ratio < (big ? 3 : 4.5)) out.push(`${el.tagName.toLowerCase()} "${el.textContent.trim().slice(0, 24)}" ${ratio.toFixed(2)}`);
      }
      return out;
    });
    assert.deepEqual(bad, [], `${path || "overview"}: too little contrast`);
  }
});

const save = (page) => page.locator("form[data-dirty] .savebar button");

// before the tests of the settings, each a line of the journal: its page holds 30, and a full one counts no new line
await test("the journal follows the server: a new line slides in by itself", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/activity`);
  await page.waitForFunction(() => document.querySelector("#live").dataset.html !== undefined, null, { timeout: 4000 });
  const before = await page.locator(".timeline .ev").count();
  const other = await page.context().newPage();
  await other.goto(`${BASE}/config/notifications`);
  await other.fill("input[name=notify]", `https://example.org/hook-${Date.now()}`);
  await save(other).click();
  await landed(other, /notifications\?m=/);
  await page.waitForFunction((n) => document.querySelectorAll(".timeline .ev").length > n, before, { timeout: 8000 });
  assert.ok((await page.locator(".timeline .ev").first().innerText()).includes("Settings saved"));
  // a line opened to read its files stays open when another one comes
  const files = page.locator(".timeline details summary").first();
  await files.click();
  await page.evaluate(() => document.activeElement.blur());
  const lines = await page.locator(".timeline .ev").count();
  await other.goto(`${BASE}/config/notifications`);
  await other.fill("input[name=notify]", `https://example.org/again-${Date.now()}`);
  await save(other).click();
  await landed(other, /notifications\?m=/);
  await page.waitForFunction((n) => document.querySelectorAll(".timeline .ev").length > n, lines, { timeout: 8000 });
  assert.ok(await page.locator(".timeline details[open] li").first().isVisible(), "the files are still read");
  await other.close();
});

// after the journal's: each step here is a line of it
await test("a token is narrowed on its card, once confirmed", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/config/api/new`);
  await page.getByLabel("Name", { exact: true }).fill("Narrowed");
  await page.getByRole("button", { name: "Create the token" }).click();
  const secret = await page.locator("code.secret").innerText();
  const ask = () => fetch(`${new URL(BASE).origin}/api/bridge/v1/token`, { headers: { Authorization: `Bearer ${secret}` } });
  await page.getByRole("link", { name: "See the tokens" }).click();
  await page.locator("table.tokens").getByRole("link", { name: "Narrowed" }).click();
  await page.getByLabel("Allowed addresses").fill("192.0.2.7");
  await page.getByRole("button", { name: "Narrow the token" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Narrow the token" }).click();
  await landed(page, /m=token_narrowed$/);
  assert.equal((await ask()).status, 403, "the token is taken from another address");
});

await test("settings: a box finds a setting on any page, and leads to it", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/config`);
  assert.equal(await page.locator(".subjects section").count(), 10, "ten subjects");
  assert.equal(await page.locator(".subjects li").count(), 33, "a page a topic, but for the kept games: no source is far");
  await page.fill("#q", "webhook");
  await page.waitForFunction(() => document.querySelectorAll("#results .topics li").length === 2); // the page, and the secret of Resend's
  assert.ok(await page.locator("#results a[href*='/config/mail']").isVisible(), "a setting of another page is found by its name");
  await page.locator("#results a[href$='/config/webhooks']").click();
  await page.waitForURL(/config\/webhooks$/);
  assert.equal(await page.locator("h1").innerText(), "Connections");
  assert.equal(await page.locator(".pane .tabs [aria-current=page]").innerText(), "Webhooks");
  await page.goto(`${BASE}/config`);
  await page.fill("#q", "zzzz");
  await page.locator("#results").getByText("No setting matches.").waitFor();
  await page.goto(`${BASE}/config/atlas`);
  await page.locator("#f-atlas").uncheck();
  assert.equal(await page.locator("#f-atlas_images").isVisible(), false, "what only counts with Atlas on steps aside");
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: settings: a choice that no longer applies steps aside for one that does`, size, async (page) => {
    await page.goto(`${BASE}/config/access`);
    if (!(await page.locator("#f-account_pages").isChecked())) await page.locator("#f-account_pages").check();
    await page.selectOption("#f-status_page", "accounts");
    await page.locator("#f-account_pages").uncheck();
    assert.equal(await page.inputValue("#f-status_page"), "admins", "nobody signs in to an account any more");
    await page.locator("#f-account_pages").check();
    await page.goto("about:blank").catch(() => {});
  });

  await test(`${label}: connections: what is connected is followed, a recipe opens and is copied`, size, async (page) => {
    await page.goto(`${BASE}/connections`);
    await page.locator(".unlinked a").first().waitFor();
    await page.waitForFunction(() => !document.querySelector("[data-livestate]")?.textContent.includes("reconnecting"));
    await page.goto(`${BASE}/connections/recipes`);
    await page.locator("#home-assistant summary").click();
    await page.locator("#home-assistant pre").waitFor();
    await page.locator("#uptime-kuma summary").click();
    await page.locator("#uptime-kuma pre").first().waitFor();
    await page.locator("#home-assistant pre").waitFor({ state: "hidden" }); // one at a time
    await page.locator("#uptime-kuma [data-copy-text]").first().click();
    assert.match(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth + ""), /^(0|-\d+)$/);
  });

  await test(`${label}: settings: a change that is not saved is not lost without a word`, size, async (page) => {
    await page.goto(`${BASE}/config/general`);
    const note = page.locator("[data-dirty-note]");
    assert.equal(await note.isVisible(), false);
    await page.fill("#f-motd", "Hello");
    assert.ok(await note.isVisible() && await page.locator("[data-discard]").isVisible());
    await page.fill("#f-motd", "");
    assert.equal(await note.isVisible(), false, "typed back as it was: nothing to save");
    await page.fill("#f-motd", "Hello");
    await page.locator(".crumb a").click();
    await page.getByRole("button", { name: "Stay" }).click();
    assert.ok(page.url().endsWith("/config/general") && (await page.inputValue("#f-motd")) === "Hello");
    const asked = new Promise((resolve) => page.once("dialog", (dialog) => { resolve(dialog.type()); void dialog.dismiss(); }));
    await page.evaluate(() => { setTimeout(() => location.reload(), 0); });
    assert.equal(await asked, "beforeunload", "the browser asks when the page itself goes away");
    await page.locator(".crumb a").click();
    await page.getByRole("button", { name: "Leave" }).click();
    await page.waitForURL(/\/config$/);
    await page.goto(`${BASE}/config/general`);
    assert.equal(await page.inputValue("#f-motd"), "", "nothing was saved");
  });
}

await test("settings: the recovery key is shown once, asked back, and opens the copy that is made", { width: 390, height: 844 }, async (page) => {
  await page.goto(`${BASE}/config/backup`);
  await page.getByRole("button", { name: "Make my recovery key" }).click();
  const key = await page.locator(".given code").innerText();
  assert.match(key, /^AGE-SECRET-KEY-1[0-9A-Z]+$/);
  assert.ok(await noSideScroll(page), "the key scrolls sideways");
  await page.getByLabel("Paste it back").fill(`${key.slice(0, -1)}${key.endsWith("Q") ? "P" : "Q"}`);
  await page.getByRole("button", { name: "Use this key" }).click();
  await page.locator(".error").first().waitFor();
  assert.equal(await page.locator(".given code").innerText(), key, "a mistake keeps the key on the page");
  await page.getByLabel("Paste it back").fill(key);
  await page.getByRole("button", { name: "Use this key" }).click();
  await landed(page, /backup\?m=copy_key/);
  assert.equal(await page.getByText(key).count(), 0, "the key is not shown again");
  for (let tries = 0; !(await page.getByText("by the bridge, right after writing it").count()); tries++) {
    assert.ok(tries < 40, "the first copy is not made");
    await page.waitForTimeout(250);
    await page.reload();
  }
  assert.ok(await noSideScroll(page), "what the copy holds scrolls sideways");
  await page.getByText("Try a restoration with my key").click();
  await page.getByLabel("Recovery key", { exact: true }).fill(key);
  await page.getByRole("button", { name: "Try it", exact: true }).click();
  await landed(page, /backup\?m=copy_opens/);
  assert.equal(await page.getByText("Not yet: try it once").count(), 0);
});

await test("settings: a refusal is beside its field, a saved change can be taken back there", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/config/integrations`);
  await page.fill("#f-host", "192.0.2.10");
  await page.fill("#f-user", "bridge");
  await save(page).click();
  await page.locator("#e-password_env").waitFor();
  assert.ok(await focused(page, "#f-password_env"), "the focus is where the mistake is");
  assert.equal(await page.inputValue("#f-user"), "bridge");
  for (const words of ["One", "Two"]) {
    await page.goto(`${BASE}/config/general`).catch(() => {});
    if (await page.locator("dialog[open]").count()) await page.getByRole("button", { name: "Leave" }).click();
    await page.fill("#f-motd", words);
    await save(page).click();
    await landed(page, /general\?m=saved/);
  }
  await page.locator(".undo button").click();
  await landed(page, /general\?m=undone/);
  assert.equal(await page.inputValue("#f-motd"), "One");
  await page.fill("#f-motd", "");
  await save(page).click();
  await landed(page, /general\?m=saved/);
});

await test("settings: what erases or opens something is asked first, by its name", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/config/access`);
  await page.locator("#f-public").check();
  await save(page).click();
  assert.ok((await page.locator("dialog[open]").innerText()).includes("read the whole library, without pairing"));
  await page.getByRole("button", { name: "Cancel" }).click();
  await page.goto("about:blank").catch(() => {});
  await page.goto(`${BASE}/config/telemetry`);
  await page.locator("[name=telemetry_play]").uncheck();
  await save(page).click();
  const said = await page.locator("dialog[open]").innerText();
  assert.ok(said.includes("Erased at once, for every console") && said.includes("Save anyway"), said);
  await page.getByRole("button", { name: "Cancel" }).click();
  assert.ok(page.url().endsWith("/config/telemetry"));
  await page.goto("about:blank").catch(() => {});
  await page.goto(`${BASE}/config/cache`);
  await page.fill("[name=cache_directory]", "/somewhere/else"); // another folder: what is kept in this one goes
  await save(page).click();
  assert.ok((await page.locator("dialog[open]").innerText()).includes("The games kept here are deleted"));
  await page.getByRole("button", { name: "Cancel" }).click();
});

await test("settings: the presentation comes filled in and is published in one press", { width: 390, height: 844 }, async (page) => {
  const said = () => page.evaluate(async () => (await (await fetch("/.well-known/lantern")).json()).about);
  await page.goto(`${BASE}/config/about`);
  assert.equal(await said(), undefined);
  const publish = page.getByRole("button", { name: "Publish this presentation" });
  await publish.click();
  await landed(page, /about\?m=/);
  assert.equal(await publish.count(), 0);
  assert.ok((await said()).icon && (await said()).text);
  await page.locator("input[name=icon][value=none]").check();
  for (const field of ["input[name=provider]", "textarea[name=text]"]) await page.fill(field, "");
  await save(page).click();
  await publish.waitFor(); // nothing published: suggested again
});

await test("settings: a wide picture becomes a square logo, shown, saved and served", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/config/about`);
  const wide = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [1400, 700];
    const pen = canvas.getContext("2d");
    const pixels = pen.createImageData(1400, 700); // noise: the PNG of 512 pixels is over 256 KiB, a smaller one is sent
    for (let i = 0; i < pixels.data.length; i++) pixels.data[i] = i % 4 === 3 ? 255 : (i * 2654435761) >>> 24;
    pen.putImageData(pixels, 0, 0);
    return canvas.toDataURL("image/png").split(",")[1];
  });
  await page.waitForFunction(() => [...document.querySelectorAll(".logo img")].every((img) => (img.scrollIntoView(), img.complete)));
  assert.ok(await page.evaluate(() => [...document.querySelectorAll(".logo img")].every((img) => img.naturalWidth > 0)), "every logo is drawn");
  await page.setInputFiles("input[data-logo]", { name: "notes.png", mimeType: "image/png", buffer: Buffer.from("not an image") });
  await page.locator("[data-logo-error]").waitFor();
  assert.equal(await page.locator("input[name=icon]:checked").inputValue(), "lantern", "the suggested logo stays");
  assert.equal(await page.inputValue("[data-logo-data]"), "", "what is not an image is not sent");
  await page.setInputFiles("input[data-logo]", { name: "wide.png", mimeType: "image/png", buffer: Buffer.from(wide, "base64") });
  await page.locator("[data-logo-new]").waitFor();
  assert.equal(await page.locator("input[name=icon]:checked").inputValue(), "new");
  assert.equal(await page.locator("[data-logo-error]").isVisible(), false);
  await page.fill("input[name=provider]", "Camille");
  await save(page).click();
  await landed(page, /about\?m=/);
  const shown = page.locator("[data-logo-now]");
  const [width, height] = await shown.evaluate(async (img) => { await img.decode(); return [img.naturalWidth, img.naturalHeight]; });
  assert.ok(width === height && width >= 64 && width <= 512, `a square within the limits (${width}x${height})`);
  await page.locator("input[name=icon][value=cat]").check();
  await save(page).click();
  await page.waitForFunction(() => !document.querySelector("[data-logo-now]"));
  assert.equal(await page.locator("input[name=icon]:checked").inputValue(), "cat");
  assert.equal(await page.inputValue("input[name=provider]"), "Camille");
});

for (const [scheme, expected] of [["light", "light"], ["dark", "dark"]]) {
  await test(`automatic theme follows a ${scheme} browser`, { width: 1200, height: 800 }, async (page) => {
    await page.emulateMedia({ colorScheme: scheme });
    await page.goto(`${BASE}/`);
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), expected);
    const other = scheme === "light" ? "dark" : "light";
    await page.emulateMedia({ colorScheme: other });
    await page.waitForFunction((t) => document.documentElement.dataset.theme === t, other); // and when it changes
    await page.locator(".side .operator").click();
    await page.locator("#me").getByRole("button", { name: other === "light" ? "Light" : "Dark" }).click();
    await page.waitForLoadState();
    await page.emulateMedia({ colorScheme: scheme });
    assert.equal(await page.evaluate(() => document.documentElement.dataset.theme), other, "a choice wins over the browser");
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: the language menu lists fifteen languages with their flags and switches the page`, size, async (page) => {
    await page.goto(`${BASE}/config`);
    await page.locator("[popovertarget=me]:visible").click();
    await page.locator(".langmenu summary").click();
    assert.equal(await page.locator(".langs button").count(), 15);
    const box = await page.locator(".langs").boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= size.width, "the menu stays inside the screen");
    assert.ok(await noSideScroll(page), "the open menu does not scroll the page sideways");
    await page.keyboard.press("Escape");
    assert.equal(await page.locator(".langs").isVisible(), false, "Escape closes the list");
    assert.ok(await page.locator("#me").isVisible(), "and only the list");
    await page.locator(".langmenu summary").click();
    await page.getByRole("button", { name: "Deutsch" }).click();
    await page.waitForURL(/config/);
    assert.equal(await page.evaluate(() => document.documentElement.lang), "de");
    assert.ok(await page.locator("h1").innerText().then((t) => t !== "Settings"), "the page is translated");
    assert.ok(await noSideScroll(page));
  });
}

await test("the flags are drawn by the bundled font", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/`);
  await page.locator(".side .operator").click();
  await page.locator(".langmenu summary").click();
  const family = await page.locator(".langs .flag").first().evaluate((el) => getComputedStyle(el).fontFamily);
  assert.match(family, /^"?Twemoji Flags/);
  const loaded = await page.evaluate(async () => { await document.fonts.ready; return document.fonts.check('16px "Twemoji Flags"', "\u{1F1EB}\u{1F1F7}"); });
  assert.ok(loaded, "the font is loaded");
});

await test("the live block shows a server event at once, not at the next tick", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/activity/traffic`);
  await page.waitForFunction(() => document.querySelector("[data-live]").dataset.html !== undefined, null, { timeout: 4000 });
  await page.waitForTimeout(1500); // the stream is idle now: it waits for a change, or five seconds
  const before = await page.locator("[data-live]").first().evaluate((el) => el.dataset.html);
  const began = Date.now();
  await page.request.get(`${BASE.replace("/admin", "")}/api/lantern/v1/apps`); // a request the library counts
  await page.waitForFunction((old) => document.querySelector("[data-live]").dataset.html !== old, before, { timeout: 4000 });
  assert.ok(Date.now() - began < 1800, "the block changed well before the idle wait of five seconds");
});

await test("a changed figure of a live block lights up once, and the menu says the pages are live", { width: 1200, height: 800 }, async (page) => {
  await page.request.get(`${BASE.replace("/admin", "")}/api/lantern/v1/apps`); // a machine is known already: its row changes, none is added
  await page.goto(`${BASE}/activity/traffic`);
  await page.waitForSelector(".side [data-livestate]:not([hidden]):not(.down)", { timeout: 4000 });
  assert.equal((await page.locator(".side [data-livestate]").innerText()).trim(), "live");
  await page.waitForFunction(() => document.querySelector("[data-live]").dataset.html !== undefined, null, { timeout: 4000 });
  await page.waitForTimeout(1500);
  await page.request.get(`${BASE.replace("/admin", "")}/api/lantern/v1/apps`); // the counters of the tiles change
  await page.waitForSelector("[data-live] .flash, [data-live] .pop", { timeout: 4000 });
  await page.context().setOffline(true);
  await page.waitForSelector(".side [data-livestate].down", { timeout: 4000 });
  assert.equal((await page.locator(".side [data-livestate]").getAttribute("aria-label")), "reconnecting…");
  await page.context().setOffline(false);
  await page.waitForSelector(".side [data-livestate]:not(.down)", { timeout: 8000 });
});

await test("the rates are drawn under their tiles, and the tab says when something needs a look", { width: 1200, height: 800 }, async (page) => {
  const refused = [];
  page.on("console", (line) => line.type() === "error" && refused.push(line.text()));
  await page.goto(`${BASE}/activity/traffic`);
  await page.waitForFunction(() => document.querySelector("svg[data-spark] .line")?.getAttribute("d"), null, { timeout: 4000 });
  await page.goto(`${BASE}/`);
  await page.waitForSelector("[data-badge]", { state: "attached" });
  await page.waitForTimeout(800);
  const badges = await page.evaluate(() => fetch("/admin/api/badges").then((r) => r.json()));
  const look = Object.entries(badges).filter(([, b]) => b.level !== "info").reduce((n, [, b]) => n + b.n, 0);
  const title = await page.title();
  assert.equal(/^\(\d+\) /.test(title) ? Number(title.match(/^\((\d+)\)/)[1]) : 0, look, `the title counts what needs a look (${title})`);
  const levels = Object.entries(badges).map(([, b]) => b.level);
  const level = ["bad", "wait", "info"].find((l) => levels.includes(l));
  const icon = await page.locator("link[rel=icon]").getAttribute("href");
  assert.ok(icon.endsWith(level ? `/admin/static/bridge-${level}.svg` : "/admin/static/bridge.svg"), `the icon has its dot (${icon})`);
  assert.deepEqual(refused, [], "the pages' policy refuses nothing");
});

await test("Ctrl+K opens the command box: filter, go to a page, open a game", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/`);
  await page.keyboard.press("Control+k");
  await page.locator("dialog.palette[open] input").waitFor();
  const box = page.locator("dialog.palette");
  assert.ok((await box.getByRole("option").count()) >= 4, "the pages are listed");
  assert.ok(await box.getByRole("option", { name: "Invite someone" }).count(), "and what one does often");
  await page.fill("dialog.palette input", "activ");
  assert.match(await box.getByRole("option").first().innerText(), /^Activity\b/);
  assert.equal(await box.getByRole("option", { selected: true }).count(), 1, "one answer is chosen, and said to be");
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/admin\/activity/);
  await page.keyboard.press("Control+k");
  await page.fill("dialog.palette input", "harbor");
  await box.getByRole("option", { name: "Night Harbor" }).first().click();
  await page.waitForURL(/library\/0100BBBB00000000/);
  await page.keyboard.press("Control+k");
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("dialog.palette[open]").count(), 0);
});

await test("the library: a title's sheet opens in a panel, and the chosen view is remembered", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/library`);
  await page.locator("li:has-text('Night Harbor') [data-peek]").first().click();
  await page.locator("dialog.peekpanel[open] .hero h1").waitFor();
  assert.equal((await page.locator("dialog.peekpanel h1").innerText()).trim(), "Night Harbor");
  assert.match(await page.locator("dialog.peekpanel .peekbar a").getAttribute("href"), /\/admin\/library\/0100BBBB00000000$/);
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("dialog.peekpanel[open]").count(), 0);
  await page.locator(".views a", { hasText: "List" }).click();
  await page.waitForURL(/view=list/);
  await page.goto(`${BASE}/library`); // no view in the address: the list comes back by itself
  await page.waitForURL(/view=list/);
  await page.locator(".views a", { hasText: "Grid" }).click();
  await page.waitForURL(/view=grid/);
  await page.goto(`${BASE}/library`);
  await page.waitForTimeout(400);
  assert.ok(!page.url().includes("view="), "the grid is the default: no redirect");
});

await test("the command box finds titles by name, and the live blocks look old when the server is lost", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/`);
  await page.keyboard.press("Control+k");
  await page.fill("dialog.palette input", "harbor");
  await page.waitForSelector("dialog.palette [role=option]:has-text('Night Harbor')");
  await page.locator("dialog.palette [role=option]:has-text('Night Harbor')").click();
  await page.waitForURL(/library\/0100BBBB00000000/);
  await page.goto(`${BASE}/activity`);
  await page.waitForSelector(".side [data-livestate]:not([hidden]):not(.down)", { timeout: 4000 });
  await page.context().setOffline(true);
  await page.waitForSelector("body[data-down]", { timeout: 4000 });
  await page.waitForFunction(() => Number(getComputedStyle(document.querySelector("[data-live]")).opacity) < 1); // it fades
  await page.context().setOffline(false);
  await page.waitForSelector("body:not([data-down])", { timeout: 8000 });
});

await test("the library: the page of a game walks the shelf one came from, by its links and by the arrows", { width: 1200, height: 800 }, async (page) => {
  // no slide here: a key pressed while the cover is still sliding makes Chromium report the dropped transition
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(`${BASE}/library?sort=name&dir=desc`);
  const games = await page.locator("#results a.game").evaluateAll((all) => all.map((a) => a.getAttribute("href")));
  await page.locator("#results a.game").first().click();
  await page.waitForURL(`**${games[0]}`);
  assert.equal(await page.locator("[data-steps] [rel=prev]").isVisible(), false);
  assert.equal(await page.locator("[data-steps] [rel=next]").getAttribute("href"), games[1]);
  assert.equal(await page.locator("[data-back]").getAttribute("href"), "/admin/library?sort=name&dir=desc");
  await page.keyboard.press("ArrowRight");
  await page.waitForURL(`**${games[1]}`);
  await page.keyboard.press("ArrowLeft");
  await page.waitForURL(`**${games[0]}`);
});

await test("the library: on a wide screen, the title under the pointer is told beside the shelf", { width: 2200, height: 1200 }, async (page) => {
  await page.goto(`${BASE}/library`);
  await page.locator(".glance h2").waitFor(); // the first of the shelf, without a gesture
  await page.locator("li:has-text('Night Harbor') a.game").hover();
  await page.waitForFunction(() => document.querySelector(".glance h2")?.textContent.trim() === "Night Harbor");
  assert.match(await page.locator(".glance .open a").getAttribute("href"), /\/admin\/library\/0100BBBB00000000$/);
  await page.fill("#q", "aurora"); // the filters redraw the shelf in place, and the panel follows
  await page.waitForFunction(() => document.querySelector(".glance h2")?.textContent.trim() === "Aurora Quest");
  assert.equal(await page.evaluate(() => document.activeElement.id), "q");
  assert.ok(await noSideScroll(page), "the shelf and its panel scroll sideways");
});

await test("the library: j and k walk the shelf, Space looks at a title, the arrows go to the next, ? lists the keys", { width: 1200, height: 800 }, async (page) => {
  await page.goto(`${BASE}/library`);
  await page.keyboard.press("j");
  const first = await page.evaluate(() => document.activeElement.getAttribute("href"));
  assert.match(first, /\/admin\/library\/0100/);
  await page.keyboard.press("j");
  const second = await page.evaluate(() => document.activeElement.getAttribute("href"));
  assert.notEqual(first, second);
  await page.keyboard.press("k");
  assert.equal(await page.evaluate(() => document.activeElement.getAttribute("href")), first);
  await page.keyboard.press(" ");
  await page.locator("dialog.peekpanel[open] .hero h1").waitFor();
  const name = (await page.locator("dialog.peekpanel h1").innerText()).trim();
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction((old) => document.querySelector("dialog.peekpanel .hero h1")?.textContent.trim() !== old, name);
  await page.keyboard.press("ArrowLeft");
  await page.waitForFunction((old) => document.querySelector("dialog.peekpanel .hero h1")?.textContent.trim() === old, name);
  await page.keyboard.press("Escape");
  await page.keyboard.press("?");
  assert.ok((await page.locator("dialog.helpbox[open] dt").count()) >= 5);
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("dialog.helpbox[open]").count(), 0);
  await page.fill("#q", "j"); // typing is left alone
  assert.equal(await page.inputValue("#q"), "j");
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: activity: a line when nothing goes on, the six families whole, a search in place`, size, async (page) => {
    await page.goto(`${BASE}/activity`);
    await page.getByText("Nothing is happening right now.").waitFor();
    assert.equal(await page.locator(".tvonly").isVisible(), false, "the figures are for the full screen");
    const cut = await page.evaluate(() => [...document.querySelectorAll(".chips a")].filter((a) => { const r = a.getBoundingClientRect(); return r.right > innerWidth || r.left < 0 || a.scrollWidth > a.clientWidth + 1; }).length);
    assert.equal(cut, 0, "no filter is cut");
    assert.ok((await page.locator(".chips a").count()) <= 7, "all, and six families");
    await page.locator(".chips").getByRole("link", { name: /^Bridge/ }).click();
    await page.waitForURL(/kind=bridge/);
    assert.equal(await page.locator(".timeline .ev:not(.started, .settings, .update, .restored, .backup_done, .backup_failed)").count(), 0);
    await page.getByRole("searchbox", { name: "Search" }).fill("nothing has this name");
    await page.getByRole("link", { name: "Show everything" }).click();
    await page.waitForURL((url) => !url.search);
    assert.ok(await page.locator(".timeline .ev").count() > 0);
  });
}

await test("the activity page as a screen across the room: only the big figures, and a way out", { width: 1280, height: 720 }, async (page) => {
  await page.request.get(`${BASE.replace("/admin", "")}/api/lantern/v1/apps`); // the last day has something to draw
  await page.goto(`${BASE}/activity`);
  assert.ok(await page.locator("body:not(.tv) .side").isVisible());
  await page.locator("[data-tv]").click();
  await page.waitForSelector("body.tv");
  assert.ok(!(await page.locator(".side").isVisible()) && !(await page.locator("footer").isVisible()), "the menu and the footer are gone");
  assert.ok(await page.locator(".tile").first().isVisible() && await page.locator(".daychart").isVisible());
  assert.ok(!(await page.locator(".notv").first().isVisible()), "the journal is left out");
  const size = await page.locator(".tile .n").first().evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
  assert.ok(size >= 48, `the figures are big (${size}px)`);
  assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= window.innerHeight + 400), "the figures and the day fit a screen, the transfers may go below");
  assert.ok(await page.locator("[data-tv-exit]").isVisible());
  assert.ok(await page.locator("[data-tv-exit]").evaluate((el) => el === document.activeElement), "the way out has the focus");
  await page.locator("[data-tv-exit]").click();
  await page.waitForSelector("body:not(.tv)");
  assert.ok(await page.locator("[data-tv]").evaluate((el) => el === document.activeElement), "and gives it back");
  assert.ok(await page.locator(".side").isVisible());
  await page.goto(`${BASE}/activity?tv=1`); // a screen that opens the address by itself
  await page.waitForSelector("body.tv");
  await page.keyboard.press("Escape");
  await page.waitForSelector("body:not(.tv)");
});

await test("push: the service worker shows what the bridge sends, and leads only to the pages", { width: 1200, height: 800 }, async (page) => {
  // The headless browser never grants notifications, so the worker's call to show one is replaced by a spy: the push
  // event is a real one (delivered through the browser's own protocol), what the worker decides to show is read back.
  const context = page.context();
  await page.goto(`${BASE}/notifications`);
  await page.evaluate(() => navigator.serviceWorker.ready);
  assert.equal(await page.locator("[data-push] [data-when]:visible").count(), 1, "one thing is said of this device");
  assert.equal((await page.request.get(`${BASE}/static/icon-192.png`)).status(), 200);
  assert.equal((await page.request.get(`${BASE.replace("/admin", "/account")}/static/icon-192.png`)).status(), 200);
  const cdp = await context.newCDPSession(page);
  const registrations = [];
  cdp.on("ServiceWorker.workerRegistrationUpdated", (e) => registrations.push(...e.registrations));
  await cdp.send("ServiceWorker.enable");
  await new Promise((resolve) => setTimeout(resolve, 300));
  const registration = registrations.find((r) => r.scopeURL.endsWith("/admin/"));
  assert.ok(registration, "the worker of the pages is registered");
  const worker = context.serviceWorkers()[0];
  await worker.evaluate(() => {
    self.__shown = [];
    self.registration.showNotification = (title, options) => { self.__shown.push({ title, body: options.body, tag: options.tag, url: options.data.url }); return Promise.resolve(); };
  });
  const shown = () => worker.evaluate(() => self.__shown);
  const deliver = (data) => cdp.send("ServiceWorker.deliverPushMessage", { origin: new URL(BASE).origin, registrationId: registration.registrationId, data: typeof data === "string" ? data : JSON.stringify(data) });
  const said = (more) => ({ web_push: 8030, notification: { title: "Test shelf", body: "A source stopped answering.", tag: "source_down", navigate: "/admin/sources", ...more } });
  await deliver(said()); // a page is open: a push is shown all the same, or the browser takes the subscription back
  await deliver(said({ tag: "update", navigate: "https://evil.example/" })); // not a page of the bridge: not followed
  await deliver(said({ tag: "message", navigate: "/account" })); // nor the other side of the bridge
  await deliver("not json at all"); // a message that is not ours still shows something
  for (let i = 0; i < 30 && (await shown()).length < 4; i++) await new Promise((resolve) => setTimeout(resolve, 150));
  assert.deepEqual(await shown(), [
    { title: "Test shelf", body: "A source stopped answering.", tag: "source_down", url: "/admin/sources" },
    { title: "Test shelf", body: "A source stopped answering.", tag: "update", url: "/admin/" },
    { title: "Test shelf", body: "A source stopped answering.", tag: "message", url: "/admin/" },
    { title: "Lantern Bridge", body: "", tag: undefined, url: "/admin/" },
  ]);
}, true);

// a phone whose letters are twice as big holds as many of them as one half as wide
for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone, letters twice as big", { width: 195, height: 400 }]]) {
  await test(`${label}: nothing is over another, nor beside the screen`, size, async (page) => {
    for (const path of ["/", "/mirrors", "/sources", "/homebrew", "/standby", "/devices", "/statistics", "/config/networks", "/notifications"]) {
      await page.goto(BASE + path);
      const wide = await page.evaluate(() => {
        const edge = document.documentElement.clientWidth + 1;
        if (document.documentElement.scrollWidth <= edge) return "";
        return [...document.querySelectorAll("body *")].filter((one) => one.getBoundingClientRect().right > edge).slice(-3).map((one) => one.outerHTML.slice(0, 120)).join(" | ");
      });
      assert.equal(wide, "", `${path} is wider than the screen`);
      const wrong = await page.evaluate(() => {
        const box = (one) => one.getBoundingClientRect();
        const over = [...document.querySelectorAll("dl.standing")].some((list) => {
          const all = [...list.children].map(box);
          return all.some((a, i) => all.slice(i + 1).some((b) => a.right > b.left + 1 && b.right > a.left + 1 && a.bottom > b.top + 1 && b.bottom > a.top + 1));
        });
        const thin = [...document.querySelectorAll(".todo .what")].some((one) => box(one).width < 100);
        return `${over ? "figures over each other" : ""}${thin ? "a word a line" : ""}`;
      });
      assert.equal(wrong, "", path);
    }
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a mirror is accepted at the address the page shows, paused, and refused once that is confirmed`, size, async (page) => {
    await page.goto(`${BASE}/mirrors`);
    const card = page.locator(".mirror", { hasText: "Mirror at the club" });
    if (await card.getByRole("button", { name: /^Accept/ }).count()) {
      assert.ok((await card.innerText()).includes("https://mirror0.example.org"));
      await card.getByRole("button", { name: /^Accept/ }).click();
      await landed(page, /m=mirror_on/);
    }
    await card.locator("details.plan > summary").click();
    await card.getByLabel("What its line can send, in Mb/s").fill("300");
    await card.locator("h2").click(); // the keyboard leaves the form: what was typed stays while the page follows
    await page.waitForTimeout(1200);
    assert.equal(await card.getByLabel("What its line can send, in Mb/s").inputValue(), "300");
    await card.locator("details.plan").getByRole("button", { name: "Save" }).click();
    await landed(page, /m=mirror_planned/);
    await card.locator("details.plan > summary").click();
    assert.equal(await card.getByLabel("What its line can send, in Mb/s").inputValue(), "300");
    await card.getByRole("button", { name: /^Pause/ }).click();
    await landed(page, /m=mirror_paused/);
    await card.getByRole("button", { name: /^Refuse/ }).click();
    assert.ok((await page.locator("dialog[open]").innerText()).includes("It erases its copies"));
    await page.locator("dialog[open] button.danger, dialog[open] button[value=yes]").first().click();
    await landed(page, /m=mirror_refused/);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: the standby shows whose copies are here, and a bridge that answers is not started by surprise`, size, async (page) => {
    await page.goto(`${BASE}/standby`);
    await page.locator(".across svg").waitFor();
    assert.deepEqual(await page.locator(".across figcaption strong").allInnerTexts(), ["Bridge of a friend", "Browser tests"]);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the page is wider than the screen");
    await page.getByRole("link", { name: /^Start it here/ }).click();
    await page.getByLabel(/^Recovery key/).fill("not a key");
    await page.getByRole("button", { name: "Start it here" }).click();
    assert.ok(page.url().includes("/standby/take/") && !(await page.locator("input[name=insist]").evaluate((el) => el.checkValidity())), "it has to be told so");
    await page.locator("input[name=insist]").check();
    await page.getByRole("button", { name: "Start it here" }).click();
    await page.getByRole("alert").getByText("This key does not open the copies of this bridge.").waitFor();
    assert.equal(await page.getByLabel(/^Recovery key/).inputValue(), "", "a key is never sent back");
    await page.getByRole("link", { name: "Cancel" }).click();
    await page.getByRole("button", { name: /^Refuse/ }).click();
    assert.ok((await page.locator("dialog[open]").innerText()).includes("Those that are here are erased"));
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a bridge is linked, given a game found by its name, then cut once that is confirmed`, size, async (page) => {
    const name = `Lake house ${label}`;
    await page.goto(`${BASE}/bridges`);
    await page.locator("main").getByRole("link", { name: /Link a bridge/ }).first().click();
    const give = page.locator("form", { has: page.getByRole("heading", { name: "Give it games of mine" }) });
    await give.getByLabel("Name of this bridge, for you").fill(name);
    await give.getByRole("button", { name: "Make the invitation" }).click();
    await page.getByRole("heading", { level: 1, name }).waitFor();
    const code = await page.locator(".given code").first().innerText();
    assert.ok(code.trim().length > 6, "there is an invitation to send");
    assert.ok(await page.locator("input[name=what][value=nothing]").isChecked(), "it sees nothing at first");
    await page.locator("input[name=what][value=games]").check();
    await page.locator("form[action$='/choice']").getByRole("button", { name: "Save" }).click();
    await landed(page, /m=bridge_choice/);
    await page.getByLabel("Find a game to share").fill("harbor");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: "Share Night Harbor" }).click();
    await page.getByRole("button", { name: "Remove Night Harbor" }).waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the page is wider than the screen");
    await page.goto(`${BASE}/bridges`);
    await page.locator("main").getByRole("link", { name: new RegExp(name) }).first().click();
    await page.getByRole("button", { name: "Cut the link" }).click();
    assert.ok((await page.locator("dialog[open]").innerText()).includes(`Cut the link with ${name}?`));
    await page.locator("dialog[open] button.danger, dialog[open] button[value=yes]").first().click();
    await landed(page, /m=bridge_cut/);
    assert.equal(await page.locator("main").getByText(name).count(), 0);
  });
}

await test("phone: a game another bridge asked for is shared from its line, from the keyboard", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/requests`);
  const line = page.locator(".asks li", { hasText: "Kite Race" });
  assert.ok((await line.innerText()).includes("You have this game and do not share it. Holiday home is not told."));
  assert.equal(await line.getByRole("button", { name: /^(Write|Mark as added)/ }).count(), 0, "a bridge is no person to write to");
  await line.getByRole("button", { name: /^Share/ }).focus();
  await page.keyboard.press("Enter");
  await landed(page, /m=bridge_lent/);
  assert.equal(await line.count(), 0, "a game it sees now is no longer to decide");
  assert.ok(await noSideScroll(page));
  await page.goto(`${BASE}/bridges/to/holiday-home`);
  await page.getByRole("button", { name: "Remove Kite Race" }).waitFor();
});

await test("notifications: a choice and the quiet hours are kept, and a phone shows them whole", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/notifications`);
  const box = page.locator(".wants input[type=checkbox]").first();
  assert.equal(await box.isChecked(), false, "nothing is on at first");
  assert.ok(await box.evaluate((el) => (el.getAttribute("aria-labelledby") || "").split(" ").every((id) => document.getElementById(id)?.textContent.trim())), "a box says what it is for");
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "the page is wider than the phone");
  await box.check();
  await page.locator(".wants").getByRole("button", { name: "Save" }).click();
  await landed(page, /m=/);
  assert.equal(await page.locator(".wants input[type=checkbox]").first().isChecked(), true);
  await page.locator(".wants input[type=checkbox]").first().uncheck();
  await page.locator(".wants").getByRole("button", { name: "Save" }).click();
  await landed(page, /m=/);
});

await test("nothing moves for who asked for less motion", { width: 1200, height: 800 }, async (page) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto(`${BASE}/`);
  const moving = await page.evaluate(() => [...document.querySelectorAll("main *, .livestate")].filter((el) => getComputedStyle(el).animationName !== "none").length);
  assert.equal(moving, 0);
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a list is searched in place, the typing goes on and the address follows`, size, async (page) => {
    await page.goto(`${BASE}/accounts`);
    await page.evaluate(() => { window.same = true; });
    assert.equal(await page.locator("#results tbody tr").count(), 25);
    await page.getByRole("status").filter({ hasText: "1 to 25 of 34" }).first().waitFor();
    await page.keyboard.press("/");
    await page.keyboard.type("travel", { delay: 90 }); // a console of guest07: the account is found by it
    await page.waitForURL(`${BASE}/accounts?q=travel`);
    assert.equal(await page.locator("#results tbody tr").count(), 1);
    await page.keyboard.type("x");
    await page.waitForURL(`${BASE}/accounts?q=travelx`);
    assert.equal(await page.evaluate(() => document.activeElement.id), "q", "the search lost the focus");
    assert.ok(await page.evaluate(() => window.same), "the page was loaded again");
    assert.match(await page.locator("p.unseen[role=status]").textContent(), /^Nothing matches “travelx”/);
    await page.goBack(); // one step back is the list before the search, however much was typed
    await page.waitForURL(`${BASE}/accounts`);
    await page.locator("#results tbody tr").nth(24).waitFor();
    assert.equal(await page.inputValue("#q"), "", "the box keeps a search the list no longer has");
    await page.goForward();
    await page.locator("p[role=status], #results").filter({ hasText: "Nothing matches “travelx”" }).first().waitFor();
    await page.locator("#q").press("End");
    await page.context().setOffline(true);
    await page.keyboard.type("y");
    await page.locator(".toast.bad", { hasText: "the list has not changed" }).waitFor();
    assert.equal(await page.inputValue("#q"), "travelxy", "the server away took what was typed");
    await page.context().setOffline(false);
    await page.getByRole("link", { name: "Show everything" }).click();
    await page.waitForURL(`${BASE}/accounts`);
    if (label === "phone") {
      await page.getByLabel("Sort").selectOption({ label: "Last seen" });
      await page.waitForURL(`${BASE}/accounts?sort=-last`);
    } else await page.locator("th").getByRole("link", { name: "Last seen" }).click();
    await page.waitForURL(/sort=-last/);
    await page.getByRole("link", { name: "Next" }).click();
    await page.waitForURL(/page=2/);
    assert.equal(await page.locator("#results tbody tr").count(), 9);
  });
}

await test("phone: a row of a list is a few lines, and opens wherever it is touched", { width: 390, height: 800 }, async (page) => {
  await page.goto(`${BASE}/accounts`);
  const row = page.locator("#results tbody tr").first(), box = await row.boundingBox();
  assert.ok(box.height >= 44 && box.height < 100, `a row is ${box.height} px high`);
  await page.mouse.click(box.x + box.width - 12, box.y + box.height - 8);
  await page.waitForURL(/\/accounts\/boss$/);
});

await test("moments are the reader's, and the server's say their zone without script", { width: 1280, height: 800 }, async (page) => {
  const state = await page.context().storageState();
  const read = async (options) => {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, storageState: state, ...options });
    const own = await context.newPage();
    await own.clock.install({ time: new Date(Date.now() + 40 * 86400000) }); // long ago for the reader: a date and a time
    await own.goto(`${BASE}/activity`);
    const said = await own.locator(".timeline .ev time").first().textContent();
    const at = await own.locator(".timeline .ev time").first().getAttribute("datetime");
    const day = await own.locator(".timeline .day h3").first().textContent();
    await own.goto(`${BASE}/devices`);
    const paired = await own.locator("td time").first().textContent();
    const pairedAt = await own.locator("td time").first().getAttribute("datetime"); // its own moment: midnight can pass between the two
    await context.close();
    return { said, at, day, paired, pairedAt };
  };
  for (const zone of ["Asia/Tokyo", "America/Los_Angeles"]) {
    const { said, at, day, paired, pairedAt } = await read({ timezoneId: zone });
    const text = (options, moment = at) => new Intl.DateTimeFormat("en", { timeZone: zone, ...options }).format(new Date(moment));
    assert.equal(said, text({ hour: "numeric", minute: "2-digit" }), zone);
    assert.ok(day.includes(text({ month: "long", day: "numeric" })), `${zone}: ${day}`);
    assert.ok(paired.includes(text({ month: "short", day: "numeric" }, pairedAt)), `${zone}: ${paired}`);
  }
  assert.match((await read({ javaScriptEnabled: false })).paired, /^\d{4}-\d\d-\d\d \d\d:\d\d UTC/);
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: the library list can be ticked, and the bar follows`, size, async (page) => {
    await page.goto(`${BASE}/library?view=list`);
    assert.equal(await page.locator("[data-bulk]").isVisible(), false, "no bar before a tick");
    const boxes = page.locator("input[data-pick]");
    const n = await boxes.count();
    assert.ok(n >= 2, "the list has rows");
    await boxes.first().check();
    assert.equal(await page.locator("[data-bulk]").isVisible(), true, "the bar shows after a tick");
    assert.equal(await page.locator("[data-n]").innerText(), "1");
    const href = await page.locator("[data-export]").getAttribute("href");
    assert.ok(href.includes("ids="), "the export link names the ticked titles");
    if (label === "desktop") {
      await page.locator("[data-pick-all]").check();
      assert.equal(await page.locator("[data-n]").innerText(), String(n));
    }
    assert.ok(await noSideScroll(page), "the bar fits the screen");
    await page.locator("[data-clear]").click();
    assert.equal(await page.locator("[data-bulk]").isVisible(), false, "cleared");
    if (label === "desktop") { // a phone shows the rows as cards, with no header to sort by
      assert.equal(await page.locator("th[aria-sort] a").count(), 1, "one column is the sort");
      await page.getByRole("link", { name: /^Size/i }).click();
      await page.waitForURL(/sort=size/);
      assert.match(await page.locator("th[aria-sort] a").innerText(), /size/i, "the clicked column is the sort");
    }
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: every account a search finds is frozen, then thawed, from one bar`, size, async (page) => {
    const bar = page.locator("[data-bulk]");
    const count = () => page.locator("[data-n]").innerText();
    await page.goto(`${BASE}/accounts`);
    await page.locator("input[data-pick]").first().check();
    assert.equal(await count(), "1");
    await page.fill("#q", "guest"); // the list changes in place: the ticks go with its rows, and the new bar works
    await page.waitForURL(`${BASE}/accounts?q=guest`);
    await bar.waitFor({ state: "hidden" });
    await page.locator("input[data-pick]").first().check();
    await page.getByRole("button", { name: "Select all 30" }).click();
    assert.equal(await count(), "30", "those of the next page too");
    assert.equal(await page.locator("[data-everything]").isVisible(), false);
    assert.ok(await noSideScroll(page), "the bar fits the screen");
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/accounts-${label}.png` });
    await page.locator("input[data-pick]").nth(1).uncheck();
    assert.equal(await count(), "24", "one taken away: only those ticked on this page");
    await page.getByRole("button", { name: "Select all 30" }).click();
    await bar.getByRole("button", { name: "Freeze" }).click();
    assert.match(await page.locator("dialog[open]").innerText(), /\(30\)/);
    await page.getByRole("dialog").getByRole("button", { name: "Freeze" }).click();
    await landed(page, /accounts\?q=guest&m=accounts_changed/);
    assert.equal(await page.locator("table .pill", { hasText: "frozen" }).count(), 25);
    await page.locator("input[data-pick]").first().check();
    await page.getByRole("button", { name: "Select all 30" }).click();
    await bar.getByRole("button", { name: "Thaw" }).click();
    await landed(page, /accounts\?q=guest&m=accounts_changed/);
    assert.equal(await page.locator("table .pill", { hasText: "frozen" }).count(), 0);
  });
}

await test("signed out, the header's buttons are the same size", { width: 1280, height: 800 }, async (page) => {
  await page.context().clearCookies();
  await page.goto(`${BASE}/login`);
  const heights = await page.evaluate(() => [".langmenu summary", ".cycle"].map((s) => document.querySelector(s).getBoundingClientRect().height));
  assert.ok(Math.abs(heights[0] - heights[1]) < 4, `the header's buttons are as tall as each other (${heights})`);
});

await test("the command box reaches the tabs, and says where they are", { width: 1200, height: 800 }, async (page) => {
  await page.locator(".side [data-palette-open]").click();
  await page.fill("dialog.palette input", "sessions");
  const row = page.locator("dialog.palette [role=option]", { hasText: "Sessions" }).first();
  assert.ok((await row.innerText()).includes("Settings"), "the entry that holds it");
  await row.click();
  await page.waitForURL(/\/sessions$/);
});

await test("Convert…: the expected size follows the level and the mode", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/library/0100AAAA00000000`);
  await page.locator("details.convert summary").first().click();
  const text = page.locator("[data-estimate]").first();
  const before = await text.innerText();
  assert.match(before, /%/, "an expected size, with the change in percent");
  await page.locator("details.convert select[name=level]").first().selectOption("3");
  const fast = await text.innerText();
  await page.locator("details.convert select[name=level]").first().selectOption("22");
  const small = await text.innerText();
  assert.ok(fast !== small, `the level changes the figure (${fast} / ${small})`);
  await page.locator("details.convert select[name=mode]").first().selectOption("block");
  assert.ok((await text.innerText()) !== small, "so does the mode");
});

await test("a conversion that fails lights a dot in the menu, readable in both themes", { width: 1280, height: 800 }, async (page) => {
  await page.goto(`${BASE}/library/0100AAAA00000000`);
  await page.locator("details.convert summary").first().click();
  await page.locator("details.convert form button").last().click();
  await page.waitForURL(/tasks/);
  await page.waitForSelector(".side [data-badge=\"sources bridges mirrors standby tasks\"]:not([hidden])", { timeout: 6000 });
  await page.waitForSelector(".side [data-badge=\"sources bridges mirrors standby tasks\"].bad", { timeout: 6000 }); // queued, then failed: info turns red
  assert.equal((await page.locator(".tabs [data-badge=tasks]").first().innerText()).trim(), "1");
  for (const theme of ["dark", "light"]) {
    await page.evaluate((t) => { document.documentElement.dataset.mode = t; document.documentElement.dataset.theme = t; }, theme);
    const ratio = await page.locator(".tabs [data-badge=tasks]").first().evaluate((el) => {
      const parse = (c) => c.match(/[\d.]+/g).slice(0, 3).map(Number);
      const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }).reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
      const cs = getComputedStyle(el);
      const a = lum(parse(cs.color)), b = lum(parse(cs.backgroundColor));
      return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    });
    assert.ok(ratio >= 4.5, `the dot is readable in the ${theme} theme (${ratio.toFixed(2)})`);
  }
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a forgotten password is asked for by e-mail, and its link asks for a new one`, size, async (page) => {
    const origin = new URL(BASE).origin, code = "abcd-efgh-ijkl0123456789";
    await page.context().clearCookies();
    await page.goto(`${origin}/account/login`);
    await page.getByRole("link", { name: "Forgotten password?" }).click();
    await page.waitForURL(/\/account\/forgot$/);
    assert.ok(await noSideScroll(page), "the page scrolls sideways");
    await page.getByLabel("Account or address").fill("nobody here");
    await page.keyboard.press("Enter");
    await page.getByRole("status").getByText("If this account has a confirmed address").waitFor();
    for (const [path, button] of [["reset", "Save"], ["email", "Confirm this address"]]) {
      await page.goto(`${origin}/account/${path}#${code}`);
      assert.equal(await page.inputValue("input[name=code]"), code, `the code of the link is in the form of ${path}`);
      assert.ok(!page.url().includes(code), "and no longer in the address");
      assert.ok(await page.getByRole("button", { name: button }).isVisible(), `${path} has its button`);
      assert.ok(await noSideScroll(page), `${path} scrolls sideways`);
    }
  });
}

for (const [label, size, name] of [["desktop", { width: 1280, height: 800 }, "guest10"], ["phone", { width: 390, height: 800 }, "guest11"]]) {
  await test(`${label}: an operator finds the accounts whose e-mails stopped, and writes there again`, size, async (page) => {
    await page.goto(`${BASE}/config/mail`);
    await page.locator("#stopped").getByRole("link", { name: "See these accounts" }).click();
    await page.waitForURL(`${BASE}/accounts?kind=mail`);
    assert.ok(await page.getByRole("link", { name, exact: true }).isVisible(), "the account is in the list");
    assert.equal(await page.getByRole("link", { name: "guest00", exact: true }).count(), 0, "the others are not");
    assert.ok(await noSideScroll(page), "the list scrolls sideways");
    await page.goto(`${BASE}/accounts/${name}/access`);
    assert.ok(await noSideScroll(page), "the account scrolls sideways");
    await page.getByRole("button", { name: "Write there again" }).click();
    await page.getByRole("status").getByText("Messages go to this address again.").waitFor();
    assert.equal(await page.getByRole("button", { name: "Write there again" }).count(), 0, "nothing is stopped any more");
  });
}

// Last: once somebody can sign in to their account, a device's QR code offers it first.
for (const [label, size, name] of [["desktop", { width: 1280, height: 800 }, "noah"], ["phone", { width: 390, height: 800 }, "mia"]]) {
  await test(`${label}: a person opens their account with a link, approves their device, and signs out`, size, async (page) => {
    const origin = new URL(BASE).origin, word = "a long enough word";
    await page.goto(`${BASE}/accounts/${name}/access`);
    await page.getByRole("button", { name: "Make a link" }).click();
    const code = await page.locator("#access code").innerText();
    const context = await browser.newContext({ viewport: size }); // the person's own browser
    const own = await context.newPage();
    const errors = [];
    own.on("pageerror", (error) => fault(error) && errors.push(String(error)));
    own.on("console", (line) => line.type() === "error" && fault(line.text()) && errors.push(`${line.text()} ${line.location().url}`));
    try {
      await own.goto(`${origin}/account/first#${code}`);
      assert.equal(await own.inputValue("input[name=code]"), code, "the code of the link is in the form");
      assert.ok(!own.url().includes(code), "and no longer in the address");
      await own.fill("input[name=password]", word);
      await own.fill("input[name=again]", word);
      await own.getByRole("button", { name: "Save" }).click();
      await landed(own, /\/account\?m=welcome$/);
      await own.goto(`${origin}/account/me`);
      await own.getByRole("button", { name: "Sign out" }).click();
      await own.waitForURL(/\/account\/login\?out=1$/);
      const asked = await (await fetch(`${origin}/api/lantern/v1/pairing`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ schema: 1, device: `${name}'s console`, scopes: ["library", "saves", "pickups"] }),
      })).json();
      await own.goto(asked.verify_complete);
      await own.getByRole("link", { name: "Sign in with my account" }).click();
      await own.fill("input[name=name]", name);
      await own.fill("input[name=password]", word);
      await own.locator("main").getByRole("button", { name: "Sign in" }).click();
      const text = await own.locator("article.pairing").innerText();
      assert.ok(text.includes(asked.code) && text.includes("3F9A 1C07 B2E4 55D0"), text);
      await own.getByLabel("Back up and restore saves").uncheck();
      await own.getByRole("button", { name: "Approve" }).click();
      await landed(own, /\/pair\?m=paired&after=/); // the page stays on the pairing and follows it
      assert.equal(await own.locator("[data-pairing]").getAttribute("data-state"), "approved");
      await new Promise((resolve) => setTimeout(resolve, asked.interval * 1000));
      const token = await (await fetch(new URL(asked.poll, origin))).json();
      assert.deepEqual(token.scopes, ["library", "pickups"]);
      for (const path of ["", "/games", "/games?q=harbor", "/me", "/activity", "/wishes", "/follows", "/sent", "/requests", "/messages", "/app-backups", "/telemetry", "/security", "/pair", "/status"]) {
        await own.goto(`${origin}/account${path}`);
        assert.ok(await own.evaluate(() => Number(getComputedStyle(document.querySelector(".sky")).zIndex) < 0), `/account${path}: the page stands over the landscape`);
        assert.equal(await own.locator("nav a[aria-current]:visible").first().count(), 1, `/account${path}: the place one is in is marked`);
        assert.ok(await noSideScroll(own), `/account${path} scrolls sideways`);
      }
      // the search box is here too: it finds their own consoles, and leads to nothing of the administration
      await own.goto(`${origin}/account/games`);
      await own.keyboard.press("Control+k");
      const box = own.locator("dialog.palette");
      await box.getByRole("option").first().waitFor();
      assert.equal(await box.locator("a[href^='/admin']").count(), 0, "it leads where they may not go");
      await own.fill("dialog.palette input", "console");
      const theirs = box.getByRole("option", { name: `${name}'s console` });
      await theirs.waitFor();
      assert.ok(await noSideScroll(own), "the search box scrolls sideways");
      await theirs.click();
      await own.waitForURL(/\/account#device-/);
      // a game chosen on another site: the visit has no session, the page of our own that leads on has it
      const link = `${origin}/.well-known/lantern-title?platform=switch&title_id=0100ABCD000F0000`;
      const site = "https://games.example.org/";
      await context.route(site, (route) => route.fulfill({ contentType: "text/html", body: `<a href="${link.replace("&", "&amp;")}">Moss</a>` }));
      await own.goto(site);
      const visit = own.waitForRequest((request) => request.url() === link);
      await own.getByRole("link").click();
      assert.ok(!((await (await visit).allHeaders()).cookie ?? "").includes("lb_signed="), "the strict cookie stays out of a visit from another site");
      await own.waitForURL(/\/account\/game\?platform=switch&title_id=0100ABCD000F0000$/);
      const wish = own.getByRole("button", { name: "Add to my wishes" });
      assert.ok(await wish.isDisabled(), "a click begun on the page before does nothing");
      await own.waitForFunction(() => !document.querySelector("[data-wait]").disabled);
      assert.ok(await noSideScroll(own), "the page of a game scrolls sideways");
      await wish.click();
      await landed(own, /m=wish_added/);
      await own.getByRole("button", { name: "Remove from my wishes" }).waitFor();
      await own.goto(`${origin}/account/wishes`);
      await own.getByRole("button", { name: /^Remove .* from my wishes$/ }).click();
      await landed(own, /\/account\/wishes\?m=wish_removed/);
      await own.getByText("You have no wish yet.").waitFor();
      // a game is sent to the console, which takes it; the page of what was sent follows by itself
      const pickups = async (path, method = "GET", body = undefined) =>
        (await fetch(`${origin}/api/lantern/v1/pickups${path}`, {
          method,
          headers: { Authorization: `Bearer ${token.token}`, "Content-Type": "application/json", "Lantern-Platform": "switch" },
          body: body && JSON.stringify({ schema: 1, ...body }),
        })).json();
      assert.equal((await pickups("/consoles/current", "PUT", { accept: "ask" })).accept, "ask");
      await own.goto(`${origin}/account/game?platform=switch&title_id=0100BBBB00000000`);
      await own.waitForFunction(() => !document.querySelector(".sendto [data-wait]").disabled);
      assert.ok(await noSideScroll(own), "the way to a console scrolls sideways");
      await own.getByRole("button", { name: `Send to ${name}'s console` }).click();
      await landed(own, /\/account\/sent\?m=game_sent/);
      await own.getByText("Waits for the console").waitFor();
      assert.ok(await noSideScroll(own), "the page of what was sent scrolls sideways");
      const [waiting] = (await pickups("?console=current&state=open")).items;
      await pickups(`/${waiting.id}/state`, "PUT", { state: "seen" });
      await own.getByText("Shown on the console").waitFor();
      await own.getByRole("button", { name: /^Cancel: / }).click();
      await landed(own, /m=send_cancelled/);
      assert.equal((await pickups("?console=current&state=open")).items.length, 0, "the console still finds it");
      await own.getByText("You sent no game yet.").waitFor();
      // the list of games, sent to the site that asked: one message, to it alone, and the window closes
      const asks = `${origin}/.well-known/lantern-share?platform=switch&origin=https%3A%2F%2Fgames.example.org&state=n5Yw0Kq2Zr8Tb1Lx7cVd3f`;
      await context.unroute(site);
      await context.route(site, (route) => route.fulfill({ contentType: "text/html", body: `<button>Ask</button><script>
        window.got = []; addEventListener("message", (e) => got.push([e.origin, e.source === shelf, e.data]));
        document.querySelector("button").onclick = () => { window.shelf = open(${JSON.stringify(asks)}); };</script>` }));
      await own.goto(site);
      const opens = async () => { const [shelf] = await Promise.all([context.waitForEvent("page"), own.getByRole("button").click()]); await shelf.waitForURL(/\/account\/share\?/); return shelf; };
      const asking = await opens();
      await asking.getByText("games.example.org", { exact: true }).waitFor();
      assert.ok(await noSideScroll(asking), "the page that shares the list scrolls sideways");
      const send = asking.getByRole("button", { name: "Send my list" });
      assert.ok(await send.isDisabled(), "a click begun on the site does not send the list");
      assert.deepEqual(await own.evaluate(() => window.got), [], "opening the page sends nothing");
      await asking.waitForFunction(() => !document.querySelector("[data-send]").disabled);
      await Promise.all([asking.waitForEvent("close"), send.click()]);
      const [[from, same, list], ...more] = await own.evaluate(() => window.got);
      assert.deepEqual([from, same, more], [origin, true, []]);
      assert.deepEqual(Object.keys(list).sort(), ["complete", "lantern", "platform", "schema", "state", "title_ids"]);
      assert.ok(list.title_ids.length > 0 && list.title_ids.every((id) => /^[0-9A-F]{16}$/.test(id)) && list.state === "n5Yw0Kq2Zr8Tb1Lx7cVd3f");
      const other = await opens();
      await own.goto("about:blank");
      await own.goto(asks); // and a page nobody opened has nobody to send it to
      await own.getByText("The page that asked is no longer open.").waitFor();
      assert.equal(await own.locator("[data-send]:visible").count(), 0);
      await other.close();
      // the list a person made on the site, kept here: joined by the site, once the button is pressed (docs/site-lists.md)
      const keeps = `${origin}/account/site-list/open?origin=https%3A%2F%2Fgames.example.org&state=n5Yw0Kq2Zr8Tb1Lx7cVd3f`;
      await context.unroute(site);
      await context.route(site, (route) => route.fulfill({ contentType: "text/html", body: `<button>Ask</button><script>
        window.got = []; window.key = "u/Q1";
        addEventListener("message", (e) => {
          got.push(e.data);
          if (e.origin !== ${JSON.stringify(origin)} || e.source !== shelf || e.data.step !== "kept") return;
          const games = [...(e.data.list ? e.data.list.games : []), { key }];
          shelf.postMessage({ schema: 1, lantern: "site-list", state: "another", step: "stop" }, e.origin);
          shelf.postMessage({ schema: 1, lantern: "site-list", state: e.data.state, step: "keep", token: e.data.token, list: { schema: 1, format: "a-list", games } }, e.origin);
        });
        document.querySelector("button").onclick = () => { window.shelf = open(${JSON.stringify(keeps)}); };</script>` }));
      await own.goto(site);
      const joins = async () => {
        const [shelf] = await Promise.all([context.waitForEvent("page"), own.getByRole("button").click()]);
        await shelf.waitForURL(/\/account\/site-list\?/);
        await shelf.getByText("games.example.org", { exact: true }).waitFor();
        assert.ok(await noSideScroll(shelf), "the page that keeps a list scrolls sideways");
        await shelf.waitForFunction(() => !document.querySelector("[data-send]").disabled);
        return shelf;
      };
      const first = await joins();
      assert.deepEqual(await own.evaluate(() => window.got), [], "opening the page tells nothing");
      await Promise.all([first.waitForEvent("close"), first.getByRole("button", { name: "Join and keep my list" }).click()]);
      await own.waitForFunction(() => window.got.length === 2);
      const [none, kept] = await own.evaluate(() => window.got);
      assert.deepEqual([none.step, none.token, none.list, kept.step], ["kept", null, null, "done"]);
      await own.evaluate(() => { window.key = "u/Q2"; });
      const second = await joins();
      await Promise.all([second.waitForEvent("close"), second.getByRole("button", { name: "Join and keep my list" }).click()]);
      await own.waitForFunction(() => window.got.length === 4);
      const there = await own.evaluate(() => window.got[2]);
      assert.deepEqual([there.token, there.list.games], [kept.token, [{ key: "u/Q1" }]]);
      await own.goto(`${origin}/account/me`);
      await own.getByText("My lists from web sites").waitFor();
      assert.ok(await noSideScroll(own), "one's account with a list scrolls sideways");
      await own.getByRole("button", { name: "Erase the list of games.example.org" }).click();
      await landed(own, /m=list_erased/);
      assert.equal(await own.getByText("My lists from web sites").count(), 0);
      // a game is followed from its page, and left from the page of what one follows
      await own.goto(`${origin}/account/game?platform=switch&title_id=0100ABCD000F0000`);
      const bell = own.locator("form.follow button").first();
      assert.equal(await bell.getAttribute("aria-pressed"), "false");
      await own.waitForFunction(() => !document.querySelector("form.follow [data-wait]").disabled);
      await bell.click();
      await own.locator("form.follow button[aria-pressed=true]").first().waitFor();
      await own.goto(`${origin}/account/follows`);
      assert.ok(await noSideScroll(own), "the page of what one follows scrolls sideways");
      await own.getByRole("button", { name: /^Stop following / }).first().click();
      await own.getByText("You follow nothing yet.").waitFor();
      await own.goto(`${origin}/account/notifications`);
      await own.getByRole("link", { name: "Confirm it again" }).click(); // its e-mails stopped: the page says so, and where to go
      await own.locator("section[aria-labelledby='mail']").getByText(name === "mia" ? "This address refused a message" : "was reported as spam").waitFor();
      await own.goto(`${origin}/account/notifications`);
      const rhythm = own.getByLabel("The summary leaves");
      assert.ok(!(await rhythm.isVisible()), "nothing is asked of a summary nobody wants");
      await own.getByLabel("Messages from this server").last().selectOption("At once");
      await own.getByLabel("New games in the library").last().selectOption("In the summary");
      await rhythm.selectOption("Every day");
      await own.getByLabel("At what time").fill("18:30");
      assert.ok(await noSideScroll(own), "the choices of the e-mails scroll sideways");
      await own.locator(".wants").getByRole("button", { name: "Save" }).click();
      await landed(own, /m=notices_saved$/);
      assert.equal(await own.getByLabel("At what time").inputValue(), "18:30");
      await own.goto(`${origin}/account/unsubscribe/stop-${name}`);
      assert.ok(await noSideScroll(own), "the page that stops the e-mails scrolls sideways");
      await own.getByRole("button", { name: "Stop them all" }).click();
      await own.getByRole("heading", { name: "These messages are stopped" }).waitFor();
      await own.getByRole("link", { name: "Choose again" }).click();
      assert.equal(await own.locator("select[name='mail:message']").inputValue(), "", "it is off on the page too");
      await own.goto(`${origin}/account/me`);
      await own.locator("main").getByRole("link", { name: /RSS feeds/ }).click();
      await own.waitForURL(/\/account\/feeds$/);
      const given = async () => { await own.locator("#made").waitFor(); return own.locator("[data-copy-text]").getAttribute("data-copy-text"); };
      const sure = (name) => own.locator("dialog[open]").getByRole("button", { name }).click();
      await own.getByRole("button", { name: "Create the feed" }).first().click();
      const old = await given();
      assert.equal(await own.locator(".give code").innerText(), old, "the address is shown whole");
      assert.ok(await noSideScroll(own), "the address of a feed scrolls sideways");
      assert.match(await (await fetch(old)).text(), /^<\?xml .*<feed xmlns=/s);
      await own.locator("table.feeds").getByRole("button", { name: "New address" }).click();
      await sure("New address");
      await own.waitForFunction((was) => document.readyState === "complete" && document.querySelector("[data-copy-text]")?.dataset.copyText !== was, old);
      assert.deepEqual([(await fetch(old)).status, (await fetch(await given())).status], [404, 200], "the old address stopped");
      await own.getByRole("button", { name: "Delete the feed New in the library" }).click();
      await sure("Delete");
      await landed(own, /\/account\/feeds\?m=feed_deleted$/);
      await own.getByText("You have no feed yet.").waitFor();
      const long = `Kite${"o".repeat(200)} does not start`;
      await own.goto(`${origin}/account/messages`);
      await own.getByLabel("Message").fill(long);
      await own.getByRole("button", { name: "Send" }).click();
      await landed(own, /\/account\/messages\?m=message_sent$/);
      assert.ok(await noSideScroll(own), "a long word does not scroll the messages sideways");
      await page.goto(`${BASE}/messages`);
      assert.ok(await noSideScroll(page), "nor the list of the conversations");
      await page.locator("#live").getByRole("link", { name }).click();
      assert.ok((await page.locator(".talk").innerText()).includes(long));
      assert.ok(await noSideScroll(page), "nor the conversation");
      await page.getByLabel("Message").fill("Update it first.");
      await page.getByRole("button", { name: "Send" }).click();
      await landed(page, /m=message_sent$/);
      await own.goto(`${origin}/account`);
      assert.match(await own.locator("nav a[href='/account/messages']:visible").innerText(), /1/, "the menu says one is new");
      await own.goto(`${origin}/account/messages`);
      assert.ok((await own.locator(".talk").innerText()).includes("Update it first."));
      await page.reload();
      assert.ok((await page.locator("main").innerText()).includes("does not share which messages they saw"));
      await own.locator("#views").getByRole("button", { name: "Turn on" }).click();
      await landed(own, /m=views_on$/);
      await page.waitForTimeout(1100); // the agreement and the next message are not of the same second
      const tall = Array.from({ length: 70 }, (_, n) => `Line ${n}`).join("\n");
      await page.getByLabel("Message").fill(tall);
      await page.getByRole("button", { name: "Send" }).click();
      await landed(page, /m=message_sent$/);
      const said = [];
      own.on("request", (request) => request.url().endsWith("/messages/seen") && said.push(request.postData()));
      await own.goto(`${origin}/account/messages`);
      await own.locator("[data-seen]").first().evaluate((item) => item.scrollIntoView({ block: "start" }));
      await own.waitForTimeout(900);
      assert.deepEqual(said, [], "a text whose end was not on the screen is not seen");
      const told = own.waitForResponse((response) => response.url().endsWith("/messages/seen"));
      await own.locator("[data-seen]").first().evaluate((item) => item.scrollIntoView({ block: "end" }));
      assert.equal((await told).status(), 204);
      await page.reload();
      assert.match(await page.locator(".talk > li").first().innerText(), /· Seen/);
      await own.goto(`${origin}/account`);
      const device = own.locator("article").filter({ hasText: `${name}'s console` });
      await device.locator("summary", { hasText: "Manage" }).click();
      await device.getByRole("button", { name: "Sign this device out" }).click();
      await own.locator("dialog[open]").getByRole("button", { name: "Sign this device out" }).click();
      await landed(own, /\/account\?m=signed_out$/);
      assert.ok(!(await own.locator("main").innerText()).includes(`${name}'s console`));
      assert.deepEqual(errors, [], "no script error, nothing the policy refused");
    } finally {
      await context.close();
    }
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a message is written with its image and its buttons, previewed, and sent`, size, async (page) => {
    const refused = [];
    page.on("console", (line) => line.type() === "error" && line.text().includes("blob:") && refused.push(line.text()));
    await page.goto(`${BASE}/messages`);
    await page.getByRole("link", { name: "New message" }).click();
    await page.waitForURL(/messages\/new$/);
    const words = `Composer ${label}`;
    await page.fill("[name=title]", words);
    const text = page.getByRole("textbox", { name: "Message" });
    await text.click();
    await page.keyboard.type("Read this");
    await page.keyboard.press("Control+a");
    await page.getByRole("button", { name: "Bold" }).click();
    assert.equal(await marked(page), "**Read this**");
    // a photo larger than what a message holds: the page redraws it
    const photo = await page.evaluate(() => {
      const canvas = Object.assign(document.createElement("canvas"), { width: 3000, height: 1500 });
      const pen = canvas.getContext("2d");
      for (let x = 0; x < 3000; x += 10) (pen.fillStyle = `hsl(${x % 360} 60% 50%)`), pen.fillRect(x, 0, 10, 1500);
      return canvas.toDataURL("image/png").split(",")[1];
    });
    await page.locator("[data-image]").setInputFiles({ name: "photo.png", mimeType: "image/png", buffer: Buffer.from(photo, "base64") });
    await page.waitForFunction(() => document.querySelector("[data-image-data]").value.length > 100);
    await page.locator("[data-more]").click();
    await page.selectOption("[name=action1]", "answer");
    assert.ok(await page.locator("[name=action1_answer1]").isVisible() && !(await page.locator("[name=action1_link]").isVisible()));
    await page.fill("[name=action1_answer1]", "Done");
    await page.fill("[name=action1_answer2]", "Later");
    await page.check("[name=display][value=banner]");
    assert.equal(await page.locator("[name=days]:checked").inputValue(), "7", "a banner has an end from the start");
    const preview = page.locator("[data-preview]");
    await preview.locator(".banner canvas").waitFor();
    assert.match(await preview.locator(".banner .head-bar").innerText(), /^Pulka/);
    await preview.getByRole("button", { name: "PlayGuard" }).click();
    assert.match(await preview.locator(".banner .head-bar").innerText(), /^PlayGuard/, "the other app shows its own name");
    await preview.getByRole("button", { name: "List" }).click();
    await preview.locator(".list").getByText("Later").waitFor();
    assert.ok((await preview.innerText()).includes(words));
    assert.equal(await preview.locator(".list strong", { hasText: "Read this" }).count(), 1);
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    await page.getByRole("button", { name: /^Send to \d+ pe/ }).click();
    await page.waitForURL(/messages\/sent$/);
    await left(page);
    // The list of this page is live: a refresh may put another image in place of the one found, so it is looked for anew
    const drawn = await page.waitForFunction(() => {
      const image = document.querySelector("main img[src*='/messages/image/']");
      image?.scrollIntoView();
      return image?.naturalWidth ? [image.naturalWidth, image.naturalHeight] : null;
    });
    assert.deepEqual(await drawn.jsonValue(), [1280, 640]);
    await page.waitForFunction((said) => document.querySelector("main").innerText.includes(said), words); // likewise
    assert.ok(await noSideScroll(page), "the page scrolls sideways once it is sent");
    assert.deepEqual(refused, []);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a message to everyone goes by e-mail too, seen before it leaves, then stopped`, size, async (page) => {
    await page.goto(`${BASE}/messages/new`);
    const part = page.locator("#by-mail"), box = part.getByRole("checkbox");
    await part.getByText(/^3 people of \d+ get the e-mail\.$/).waitFor();
    assert.ok(!await box.isChecked(), "nothing goes by e-mail unless one asks");
    await page.getByLabel("One person").check({ force: true });
    assert.ok(await part.isHidden(), "it is there for one person");
    await page.getByLabel("Everyone").check({ force: true });
    await box.check();
    await write(page, `The server moves tonight, ${label}.`);
    await page.getByLabel("Quiet", { exact: true }).check({ force: true });
    await page.locator("[data-main]").click();
    await part.getByText("A quiet message tells nobody it is there").waitFor();
    await page.getByLabel("Normal", { exact: true }).check({ force: true });
    const [seen] = await Promise.all([page.context().waitForEvent("page"), part.getByRole("button", { name: "See the e-mail" }).click()]);
    await seen.getByText(`The server moves tonight, ${label}.`).waitFor();
    assert.ok(await noSideScroll(seen), "the e-mail scrolls sideways");
    await seen.close();
    assert.ok(await noSideScroll(page), "the editor scrolls sideways");
    await page.locator("[data-main]").click(); // the page is still there, and still sends
    await left(page);
    await page.goto(`${BASE}/messages/sent`);
    const going = page.locator("#leaving .going").filter({ hasText: label });
    await going.getByText("0 of 3 sent").waitFor(); // nobody listens where the tests write
    assert.ok(await noSideScroll(page), "what was sent scrolls sideways");
    await going.getByRole("button", { name: "Stop" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Stop" }).click();
    await page.locator("#toasts, [role=status]").getByText("nobody else gets the e-mail").first().waitFor();
    assert.equal(await going.count(), 0, "it still leaves");
    await page.locator("#by-mail").getByText("Left out: 3").waitFor();
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: the editor keeps what is written, says what is missing beside it, and works from the keyboard`, size, async (page) => {
    const refused = [];
    page.on("console", (line) => line.type() === "error" && refused.push(line.text()));
    const type = (text) => page.keyboard.type(text), press = async (...keys) => { for (const key of keys) await page.keyboard.press(key); };
    await page.goto(`${BASE}/messages/new`);
    const send = page.locator("[data-main]");
    // nothing is asked before what is missing is said, beside the field, with the focus on it
    await send.click();
    await page.locator("#fault-body").waitFor();
    assert.equal(await page.locator("dialog[open]").count(), 0);
    assert.equal(await page.evaluate(() => document.activeElement.id), "message-text");
    // headings and lists as in other editors, undone and done again
    await type("# Night");
    await press("Enter");
    await type("- one * two");
    await press("Enter");
    await type("three");
    await press("Enter", "Enter");
    await type("end");
    assert.equal(await marked(page), "# Night\n\n- one \\* two\n- three\n\nend");
    await page.locator("#fault-body").waitFor({ state: "hidden" });
    await press("Home", "Backspace");
    assert.equal(await marked(page), "# Night\n\n- one \\* two\n- threeend");
    await press("Control+z");
    assert.equal(await marked(page), "# Night\n\n- one \\* two\n- three\n\nend");
    await press("Control+a", "Delete");
    assert.equal(await marked(page), "");
    await press("Control+z", "Control+Shift+z", "Control+z");
    assert.match(await marked(page), /three/);
    // what comes from elsewhere keeps its bold, its headings and its lists, and nothing else
    await press("Control+a");
    await page.evaluate(() => {
      const data = new DataTransfer();
      data.setData("text/html", "<h1 style='color:red'>Big</h1><p>A <span style='font-weight:700'>b</span> <a href='https://example.org'>c</a><script>1</script></p><ol><li><p>x</p></li></ol><img src=x>");
      data.setData("text/plain", "Big A b c x");
      const paste = new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true });
      Object.defineProperty(paste, "clipboardData", { value: data }); // Firefox gives an event made here a clipboard of its own, empty
      document.querySelector("#message-text").dispatchEvent(paste);
    });
    assert.equal(await marked(page), "# Big\n\nA **b** c\n\n- x");
    assert.equal(await page.locator("#message-text :is(a,img,script,span,[style])").count(), 0);
    // the toolbar is one stop, its arrows go through it
    await press("Shift+Tab", "Shift+Tab");
    await press("ArrowRight");
    assert.equal(await page.evaluate(() => document.activeElement.dataset.do), "heading");
    // it is there again after leaving the page, its image and its buttons too
    await page.locator("[data-more]").click();
    await page.selectOption("[name=action1]", "link");
    await page.waitForURL(/new\?draft=/);
    await page.goto(`${BASE}/library`); // at once: what was typed last goes along
    await page.waitForTimeout(500);
    await page.goto(`${BASE}/messages/outbox`);
    assert.ok(await noSideScroll(page), "the drafts scroll sideways");
    await page.locator("main table").getByRole("link", { name: "Big" }).first().click();
    await page.waitForURL(/new\?draft=/);
    assert.equal(await marked(page), "# Big\n\nA **b** c\n\n- x");
    // a button that is not right says so in its own row
    await send.click();
    await page.locator("#fault-action1").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.name), "action1");
    await page.locator("[data-button=action1] [data-off]").click();
    // the preview in the whole window gives the focus back
    const larger = page.locator(label === "phone" ? "[data-see]" : "[data-larger]");
    await larger.click();
    await page.locator("dialog.larger[open]").waitFor();
    await press("Escape");
    // the event that gives it back comes after the window is closed, not with it
    await page.waitForFunction((el) => el === document.activeElement, await larger.elementHandle());
    // to one person: the button names them, nothing more is asked
    await page.check("[name=to][value=one]");
    await page.selectOption("[name=user]", "noah");
    assert.equal((await send.innerText()).trim(), "Send to noah");
    await send.click();
    await page.waitForURL(/with\/noah$/);
    await left(page);
    await page.locator(".talk").getByText("Big").first().waitFor(); // it came by itself
    // an answer begun in the conversation goes on in the editor, and is erased with the session
    await write(page, `Begun ${label}`);
    await page.getByRole("button", { name: "Add an image, buttons or an end" }).click();
    await page.waitForURL(/new\?draft=/);
    assert.equal(await marked(page), `Begun ${label}`);
    await page.locator("[data-forget]").click();
    await page.locator("dialog[open]").getByRole("button", { name: "Erase the draft" }).click();
    await landed(page, /outbox\?m=draft_erased/);
    assert.deepEqual(refused, []);
  });
}

await test("the preview of a message: what is too long scrolls, stays where it was as one types, and bold is the console's", { width: 1280, height: 900 }, async (page) => {
  await page.goto(`${BASE}/messages/new?template=question`);
  await page.fill("[name=title]", "Frostline Tales is here");
  await page.locator("#message-text").click();
  await page.keyboard.press("Control+a");
  for (let n = 0; n < 16; n++) { await page.keyboard.type(`Line ${n}`); await page.keyboard.press("Enter"); }
  await page.locator("[data-look=view] [value=poster]").click();
  const words = page.locator(".poster .words");
  await words.filter({ hasText: "Line 15" }).waitFor();
  assert.ok(await words.evaluate((x) => x.scrollHeight > x.clientHeight + 20), "a long text is cut");
  const screen = await page.locator(".poster").boundingBox(), pad = await page.locator(".poster .pad").last().boundingBox();
  assert.ok(pad.y + pad.height < screen.y + screen.height * 0.9, "the buttons left the screen");
  await words.evaluate((x) => { x.scrollTop = 30; });
  await page.keyboard.press("Tab");
  await page.fill("[name=title]", "Another title");
  await page.locator(".poster .title", { hasText: "Another title" }).waitFor();
  assert.ok(Math.abs(await words.evaluate((x) => x.scrollTop) - 30) <= 1, "the preview went back to its start");
  const weight = (selector) => page.locator(selector).first().evaluate((x) => getComputedStyle(x).fontWeight);
  assert.deepEqual([await weight(".poster .title"), await weight(".poster .pad")], ["700", "400"]);
  await page.fill("[name=title]", "雪山の物語");
  await page.locator(".poster .title", { hasText: "雪山" }).waitFor();
  assert.equal(await weight(".poster .title"), "400");
});

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a message is planned, stopped, and one just sent is cancelled`, size, async (page) => {
    await page.goto(`${BASE}/messages/new?template=question`);
    assert.equal(await page.inputValue("[name=title]"), "What do you think?");
    const words = `Planned ${label}`;
    await page.fill("[name=title]", words);
    const main = page.locator("[data-main]");
    await page.check("[name=leaves][value=later]");
    assert.equal((await main.innerText()).trim(), "Schedule");
    assert.ok(await page.inputValue("[name=when]"), "a time is offered at once");
    await page.fill("[name=when]", "2020-01-01T10:00");
    await main.click();
    await page.locator("#fault-when").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.name), "when");
    await page.locator("[data-quick] button").last().click();
    await page.locator("#fault-when").waitFor({ state: "hidden" });
    assert.match(await page.locator("[data-said]").innerText(), /^It leaves /);
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    await main.click();
    await landed(page, /outbox\?m=scheduled/);
    await page.getByRole("link", { name: words }).click();
    await page.waitForURL(/outbox\/[\w-]+$/);
    assert.ok(await noSideScroll(page), "the message that waits scrolls sideways");
    await page.getByRole("button", { name: "Stop it and change it" }).click();
    await landed(page, /draft=.*m=stopped/);
    assert.ok(await page.isChecked("[name=leaves][value=later]"));
    await page.check("[name=leaves][value=now]");
    await page.addInitScript(() => { const real = Date.now; Date.now = () => real() + 3600e3; }); // a clock an hour ahead
    await main.click();
    await page.waitForURL(/messages\/sent$/);
    assert.match(await page.locator("[data-left]").innerText(), /^[123]$/, "the seconds left are the bridge's own");
    await page.getByRole("button", { name: "Cancel the sending" }).click();
    await landed(page, /draft=.*m=stopped/);
    assert.equal(await page.inputValue("[name=title]"), words);
    await page.locator("[data-forget]").click();
    await page.locator("dialog[open]").getByRole("button", { name: "Erase the draft" }).click();
    await page.waitForURL(/draft_erased/);
  });

  await test(`${label}: the message just sent takes the place of the one before it, and its accounts have a page`, size, async (page) => {
    const send = async (words) => {
      await page.goto(`${BASE}/messages/new`);
      await page.fill("[name=title]", words);
      await write(page, `All of ${words}.`);
      await page.locator("[data-main]").click();
      await page.waitForURL(/messages\/sent$/);
      await left(page);
      await page.locator("#whole").getByText(`All of ${words}.`).waitFor();
    };
    await send(`First ${label}`);
    await send(`Second ${label}`); // the page came while the first one was the newest
    await page.locator("table.sent").getByRole("link", { name: `First ${label}` }).click();
    await page.locator("#whole").getByText(`All of First ${label}.`).waitFor();
    assert.equal(await page.locator("#whole table.list tbody tr").count(), 8);
    assert.ok(await noSideScroll(page), "the message scrolls sideways");
    await page.getByRole("link", { name: /^See every account \(\d+\)$/ }).click();
    await page.waitForURL(/messages\/sent\/[\w-]+$/);
    const rows = page.locator("#results tbody tr");
    assert.ok(await rows.count() > 8);
    assert.ok(await noSideScroll(page), "the accounts scroll sideways");
    await page.getByRole("searchbox").fill("noah");
    await page.waitForFunction(() => document.querySelectorAll("#results tbody tr").length === 1);
    assert.match(await rows.innerText(), /noah/);
    await page.goto(`${BASE}/messages/sent`);
    await page.locator("#whole").getByText(`All of Second ${label}.`).waitFor();
  });

  // the answers take their time, and come while the person presses the button
  const slow = (page) => page.route(/messages\/(preview|draft)$/, async (route) => { await new Promise((r) => setTimeout(r, 400)); await route.continue().catch(() => {}); });

  for (const [when, button, there] of [["now", "Send to", /messages\/sent$/], ["later", "Schedule", /outbox\?m=scheduled/]]) {
    await test(`${label}: a message that leaves ${when} goes at the first press, whatever the preview is doing`, size, async (page) => {
      await page.goto(`${BASE}/messages/new`);
      await page.check(`[name=leaves][value=${when}]`);
      await page.fill("[name=title]", "Pressed at once");
      await page.waitForTimeout(1200);
      await slow(page);
      const main = page.locator("[data-main]");
      assert.match(await main.innerText(), new RegExp(button));
      await write(page, "The last word.");
      await main.click(); // the preview of the last letter is asked a moment later
      await page.waitForURL(there, { timeout: 8000 });
      if (when === "now") { await page.getByRole("button", { name: "Cancel the sending" }).click(); await landed(page, /m=stopped/); assert.match(await marked(page), /The last word\./, "nothing typed is missing"); }
    });
  }

  await test(`${label}: a press is not lost when the image is still being read, nor when the page moves under it`, size, async (page) => {
    await page.goto(`${BASE}/messages/new`);
    await page.evaluate(() => { const real = window.createImageBitmap; window.createImageBitmap = async (...all) => { await new Promise((r) => setTimeout(r, 2000)); return real(...all); }; });
    await page.fill("[name=title]", "With its image");
    const png = await page.evaluate(() => { const c = document.createElement("canvas"); c.width = 320; c.height = 180; c.getContext("2d").fillRect(0, 0, 320, 180); return c.toDataURL("image/png").split(",")[1]; });
    await page.locator("input[type=file]").first().setInputFiles({ name: "race.png", mimeType: "image/png", buffer: Buffer.from(png, "base64") });
    await page.locator("[data-main]").click();
    await page.waitForURL(/messages\/sent$/, { timeout: 8000 });
    await page.getByRole("button", { name: "Cancel the sending" }).click();
    await landed(page, /m=stopped/);
    assert.ok(await page.inputValue("[name=image]"), "the image goes with it");

    let answer, held = false;
    const down = new Promise((go) => { answer = go; });
    await page.route(/messages\/preview$/, async (route) => { if (held) await down; await route.continue().catch(() => {}); }); // before the page: WebKit takes it up as it opens one
    await page.goto(`${BASE}/messages/new`);
    const seen = () => page.evaluate(() => document.querySelector("[data-seen]").innerText);
    held = true;
    const asked = page.waitForRequest(/messages\/preview$/);
    await page.fill("[name=title]", "Held down");
    await asked;
    await page.locator("[data-main]").hover();
    await page.mouse.down();
    const came = page.waitForResponse(/messages\/preview$/);
    answer();
    await came;
    await page.waitForTimeout(300);
    assert.doesNotMatch(await seen(), /Held down/, "the page waits for the button to be let go");
    await page.mouse.up();
    await page.waitForURL(/messages\/sent$/, { timeout: 8000 });
    await page.getByRole("button", { name: "Cancel the sending" }).click();
    await landed(page, /m=stopped/);
  });

  await test(`${label}: what was typed while a save was on its way goes along when one leaves`, size, async (page) => {
    await page.goto(`${BASE}/messages/new`);
    await page.evaluate(() => { // the bridge has the first save, the page never hears of it
      const real = window.fetch;
      window.fetch = (url, options) => {
        const answer = real(url, options);
        if (url !== "/admin/messages/draft") return answer;
        window.fetch = real;
        document.title = "held";
        return new Promise(() => {});
      };
    });
    await page.fill("[name=title]", `Going ${label}`);
    await page.waitForFunction(() => document.title === "held");
    await page.fill("[name=title]", `Gone ${label}`);
    await page.goto(`${BASE}/library`);
    await page.waitForTimeout(500);
    await page.goto(`${BASE}/messages/outbox`);
    await page.getByRole("link", { name: `Gone ${label}` }).click();
    await page.locator("[data-forget]").click();
    await page.locator("dialog[open]").getByRole("button", { name: "Erase the draft" }).click();
    await page.waitForURL(/draft_erased/);
  });

  await test(`${label}: the drafts a browser kept go to the bridge once`, size, async (page) => {
    await page.evaluate(() => localStorage.setItem("lb-draft:boss:new", JSON.stringify({ schema: 1, fields: { title: "Old one", body: "**Kept**", level: "info" }, html: "<p><strong>Kept</strong></p>", image: "" })));
    await page.goto(`${BASE}/library`);
    await page.waitForFunction(() => !localStorage.getItem("lb-draft:boss:new"));
    await page.goto(`${BASE}/messages/outbox`);
    await page.getByRole("link", { name: "Old one" }).click();
    await page.waitForURL(/new\?draft=/);
    assert.equal(await marked(page), "**Kept**");
    await page.locator("[data-forget]").click();
    await page.locator("dialog[open]").getByRole("button", { name: "Erase the draft" }).click();
    await page.waitForURL(/draft_erased/);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: consoles are chosen by a filter, then written to`, size, async (page) => {
    await page.goto(`${BASE}/messages/consoles`);
    assert.equal(await page.locator("main table").count(), 0, "nobody is chosen without a filter");
    await page.locator(".filters summary").click();
    const form = page.locator(".choices form", { has: page.locator("input[value=received]") });
    await form.getByRole("spinbutton").fill("12");
    await form.getByRole("button", { name: "Add" }).click();
    await page.waitForURL(/filter=/);
    assert.ok((await page.locator("main table").innerText()).includes("noah"));
    assert.ok(await noSideScroll(page), "the list scrolls sideways");
    await page.getByRole("link", { name: "Continue" }).click();
    await page.waitForURL(/step=write/);
    const words = `Chosen ${label}`;
    await page.getByRole("textbox", { name: "Message" }).click();
    await page.keyboard.press("Control+b");
    await page.keyboard.type(words);
    await page.locator("[data-preview] .list strong", { hasText: words }).waitFor({ state: "attached" });
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    await page.getByRole("button", { name: "Send to the accounts chosen (1)" }).click();
    await page.waitForURL(/messages\/sent$/);
    await left(page);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a message without an answer leads to a reminder, still to write`, size, async (page) => {
    const words = `Kart night ${label}?`;
    await page.goto(`${BASE}/messages/new`);
    await write(page, words);
    await page.locator("[data-more]").click();
    await page.locator("[name=action1]").selectOption("answer");
    await page.locator("[name=action1_answer1]").fill("Yes");
    await page.locator("[name=action1_answer2]").fill("No");
    await page.getByRole("button", { name: /^Send to \d+ pe/ }).click();
    await page.waitForURL(/messages\/sent$/);
    await left(page);
    await page.goto(`${BASE}/messages/sent`);
    assert.ok(await noSideScroll(page), "the buttons scroll the page sideways");
    await page.getByRole("link", { name: "Write to those who have not answered (1)" }).click();
    await page.waitForURL(/messages\/consoles\?filter=/);
    assert.ok((await page.locator(".filters").first().innerText()).includes(`${words}: not answered`));
    assert.ok((await page.locator("main table").innerText()).includes("noah"));
    assert.ok(await noSideScroll(page), "the list scrolls sideways");
    await page.getByRole("link", { name: "Continue" }).click();
    await page.waitForURL(/step=write/);
    assert.equal(await marked(page), "", "nothing is written in the person's place");
    await write(page, "Are you coming?");
    await page.getByRole("button", { name: "Send to the accounts chosen (1)" }).click();
    await page.waitForURL(/messages\/sent$/);
    await left(page);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a message goes on to the consoles that come later, until it is stopped`, size, async (page) => {
    const words = `Update night ${label}`;
    await page.addInitScript(() => {
      window.streams = [];
      window.EventSource = class extends EventSource { constructor(...of) { super(...of); window.streams.push(this); } };
    });
    await page.goto(`${BASE}/messages/consoles?filter=${encodeURIComponent(JSON.stringify({ schema: 1, match: "all", conditions: [{ field: "firmware", operator: "lt", value: "24.0.0" }] }))}`);
    await page.getByRole("link", { name: "Continue" }).click();
    await page.waitForURL(/step=write/);
    await write(page, words);
    await page.locator("[name=follow]").selectOption("7");
    assert.ok(await noSideScroll(page), "the form scrolls sideways");
    await page.getByRole("button", { name: "Send, and go on" }).click();
    await page.locator("dialog[open]").getByRole("button", { name: "Send, and go on" }).click();
    await page.waitForURL(/messages\/sent$/);
    await left(page);
    await page.reload();
    const card = page.locator("#going");
    assert.ok((await card.innerText()).includes(words));
    assert.ok((await card.innerText()).includes("Accounts it reached so far: 1"));
    assert.ok(await noSideScroll(page), "the card scrolls sideways");
    await card.getByRole("button", { name: "Stop" }).click();
    await page.evaluate(() => { // the list changes while the question is open: its button must still be there to answer
      const html = JSON.stringify(`${document.getElementById("live").innerHTML}<p></p>`);
      for (const stream of window.streams) stream.onmessage({ data: html });
    });
    await page.locator("dialog[open]").getByRole("button", { name: "Stop" }).click();
    await landed(page, /m=sending_stopped/);
    assert.equal(await page.locator("#going").count(), 0, "it is still said to go on");
    await page.getByRole("link", { name: words }).click();
    await page.waitForURL(/of=/);
    assert.ok((await page.locator("#became").innerText()).includes("What became of these consoles"));
    assert.ok(await noSideScroll(page), "the message scrolls sideways");
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 900 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a console that asks to connect comes to the home page by itself, and leaves it once dealt with`, size, async (page) => {
    await page.goto(`${BASE}/`);
    await page.waitForFunction(() => document.querySelector("[data-live]").dataset.html !== undefined, null, { timeout: 4000 });
    const device = `Attic console ${label}`;
    const asked = await page.request.post(`${BASE.replace("/admin", "")}/api/lantern/v1/pairing`, { data: { schema: 1, device, scopes: ["library"] } });
    assert.ok(asked.ok(), `the pairing was refused: ${asked.status()}`);
    const line = page.locator(".todo li", { hasText: `${device} asks to connect` });
    await line.waitFor({ timeout: 8000 });
    assert.ok(await noSideScroll(page), "the list scrolls sideways");
    await line.getByRole("link", { name: "Check the code" }).focus();
    await page.keyboard.press("Enter");
    await page.waitForURL(/\/pairings$/);
    await page.locator("button[value=refuse]").first().click();
    await landed(page, /pairings\?m=/);
    await page.goto(`${BASE}/`);
    assert.equal(await page.locator(".todo li", { hasText: device }).count(), 0, "it still waits");
  });
}

for (const [label, size, game] of [["desktop", { width: 1280, height: 800 }, "Lighthouse Letters"], ["phone", { width: 390, height: 800 }, "Gale Riders"]]) {
  await test(`${label}: a game somebody asked for is declined from the keyboard, with a word`, size, async (page) => {
    await page.goto(`${BASE}/requests`);
    const line = page.locator(".asks li", { hasText: game });
    const decline = line.getByRole("button", { name: "Decline" }).first();
    const heights = await line.locator(".act button").evaluateAll((all) => all.filter((b) => b.checkVisibility()).map((b) => b.getBoundingClientRect().height));
    if (label === "phone") assert.ok(Math.min(...heights) >= 43.5, `a target is ${Math.min(...heights)} px high`);
    await decline.focus();
    await page.keyboard.press("Enter");
    const box = page.locator(".askbox:popover-open");
    await box.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.name), "reason", "the word to explain is ready to be typed");
    await page.keyboard.press("Escape");
    await box.waitFor({ state: "detached" }).catch(() => assert.fail("Escape does not close it"));
    assert.equal((await page.evaluate(() => document.activeElement.textContent)).trim(), "Decline", "the focus comes back");
    await line.getByRole("button", { name: /^Mark as added/ }).click();
    for (let i = 0; i < 5; i++) await page.keyboard.press("Tab");
    assert.ok(await page.evaluate(() => document.activeElement.closest(".askbox")), "the keyboard left the box");
    await page.keyboard.press("Escape");
    await decline.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.type("It is not sold any more.");
    assert.ok(await noSideScroll(page));
    await box.getByRole("button", { name: "Decline" }).click();
    await page.waitForURL(/\/requests/);
    await page.locator("#toasts").getByText("declined").waitFor();
    assert.equal(await page.locator(".asks li", { hasText: game }).count(), 0, "it does not wait any more");
    assert.ok(await page.evaluate(() => document.activeElement.closest("#content")), "the reader goes on from the list");
    await page.getByRole("link", { name: "Games declined" }).click();
    assert.ok((await page.locator(".asks li", { hasText: game }).innerText()).includes("It is not sold any more."));
  });
}

await test("the forms work over http, at a name of the local network", { width: 1280, height: 800 }, async (page) => {
  const lan = `http://bridge.lan:${PORT}/admin`;
  await page.goto(`${lan}/login`);
  await page.fill("input[name=name]", "boss");
  await page.fill("input[name=password]", PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL(`${lan}/`);
});

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: someone is invited in one form, and the page follows their console`, size, async (page) => {
    const lan = `http://bridge.lan:${PORT}`, name = `new-${label}`;
    await page.goto(`${lan}/admin/login`); // the address a console uses: this machine's own is not given to anyone
    await page.fill("input[name=name]", "boss");
    await page.fill("input[name=password]", PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.waitForURL(`${lan}/admin/`);
    await page.goto(`${lan}/admin/accounts`);
    await page.getByRole("link", { name: "Invite someone" }).click();
    await page.getByLabel("Name").fill(name);
    const byHand = page.locator(".by-hand");
    assert.equal(await byHand.isVisible(), false, "the rights one by one are hidden");
    const ways = page.locator(".access input[type=radio]");
    await ways.nth(await ways.count() - 2).focus();
    await page.keyboard.press("ArrowDown"); // the last one: Custom
    assert.equal(await byHand.isVisible(), true, "Custom shows the rights one by one");
    await page.keyboard.press("ArrowDown");
    await page.getByRole("radio", { name: "Child" }).check();
    const targets = await page.evaluate(() => [...document.querySelectorAll(".invite .choice, .invite summary, .invite button, .invite input[name=name]")].map((el) => el.getBoundingClientRect().height));
    assert.ok(Math.min(...targets) >= 39.5, `a target is ${Math.min(...targets)} px high`);
    assert.equal(await page.getByRole("textbox", { name: "Age limit" }).getAttribute("placeholder"), "12", "what an empty box means for a child");
    await page.getByText("Options: how long").click();
    await page.getByLabel("Consoles that may use it").fill("50");
    await page.getByText("Options: how long").click();
    await page.getByRole("button", { name: "Create the invitation" }).click();
    await page.locator("details.more[open]").waitFor(); // what is wrong in it is shown
    await page.getByLabel("Consoles that may use it").fill("1");
    await page.getByRole("button", { name: "Create the invitation" }).click();
    await page.waitForURL(/\/invitations\/i[^/]*$/);
    assert.ok(await page.getByRole("img", { name: "QR code of the invitation" }).isVisible());
    assert.ok(await noSideScroll(page), "the invitation scrolls sideways");
    const button = page.locator(".given button").nth(1), words = await button.innerText();
    await button.click(); // over http a browser has no clipboard: the other way copies too
    await page.locator(".given button", { hasText: "Copied" }).waitFor();
    await page.waitForFunction((was) => document.querySelectorAll(".given button")[1].innerText === was, words);
    assert.equal(await button.locator("svg").count(), 1, "the icon is back");
    const link = await page.locator("[data-copy-text*='/pair?']").getAttribute("data-copy-text");
    const code = new URL(link).searchParams.get("invitation");
    assert.ok(link.startsWith(`${lan}/pair?`), link);
    const paired = await fetch(`http://127.0.0.1:${PORT}/api/lantern/v1/pairing`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ schema: 1, device: `${name}'s console`, scopes: ["library"], invitation: code }),
    });
    assert.ok(paired.ok, `pairing: ${paired.status}`);
    await page.locator(".fate.ok").waitFor({ timeout: 12000 }); // without reloading
    assert.equal(await page.locator(".give").isVisible(), false, "a code used up is not shown any more");
    await page.getByRole("link", { name: `${name}'s console` }).waitFor();
    await page.goto(`${lan}/admin/accounts/${name}`);
    await page.getByRole("link", { name: "Access", exact: true }).click();
    assert.equal(await page.getByRole("radio", { name: "Child" }).isChecked(), true);
  });
}

// A bridge of its own, brand new: from the setup code to a console that is connected. It is read through a proxy that names
// it as one that ends the TLS would: the guide shows the address of a console.
for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 844 }]]) {
  await test(`${label}: a new bridge, from the setup code to a connected console`, size, async (own) => {
    const home = mkdtempSync(join(tmpdir(), "lantern-start-")), games = join(home, "games"), port = Number(PORT) + 1;
    const proxy = createServer((asked, reply) => {
      const headers = { ...asked.headers, host: "bridge.lan", "x-forwarded-proto": "https" };
      const on = request({ port, host: "127.0.0.1", method: asked.method, path: asked.url, headers }, (got) => {
        // WebKit keeps a `Secure` cookie of 127.0.0.1 over https only: this proxy speaks http
        const cookies = got.headers["set-cookie"];
        if (cookies && ENGINE === "webkit") got.headers["set-cookie"] = cookies.map((one) => one.replace(/; *Secure/i, "").replace(/^__(Host|Secure)-/, ""));
        reply.writeHead(got.statusCode, got.headers);
        got.pipe(reply);
      });
      on.on("error", () => reply.destroy());
      reply.on("close", () => on.destroy());
      asked.pipe(on);
    }).listen(port + 1, "127.0.0.1");
    mkdirSync(games);
    writeFileSync(join(games, "Frost Garden [0100ABCD00010000][v0].nsp"), "x".repeat(4096));
    writeFileSync(join(home, "config.toml"), 'schema = 1\ntrusted_proxies = ["127.0.0.0/8"]\nannounce = false\natlas = false\nupdate_check = false\n');
    const fresh = spawn(process.env.PYTHON || "python", ["-m", "lantern_bridge", "serve", "--port", String(port), "--config", join(home, "config.toml")], { stdio: ["ignore", "pipe", "pipe"] });
    const context = await browser.newContext({ viewport: size });
    try {
      let said = "";
      const code = await new Promise((resolve, reject) => {
        const read = (chunk) => { said += chunk; const found = /setup code (\S+)/.exec(said); if (found && /running on/.test(said)) resolve(found[1]); };
        fresh.stdout.on("data", read);
        fresh.stderr.on("data", read);
        fresh.on("exit", () => reject(new Error(`the new bridge stopped: ${said}`)));
      });
      const page = await context.newPage(), base = `http://127.0.0.1:${port + 1}`;
      const step = () => page.locator("li[aria-current=step] h2").innerText();
      await page.goto(`${base}/admin/`);
      await page.getByLabel("Setup code").fill("WRONG");
      await page.getByLabel("Your name").fill("Sam");
      await page.getByLabel("Password").fill(PASSWORD);
      await page.getByRole("button", { name: "Create and continue" }).click();
      await page.getByText("That is not the setup code.").waitFor();
      assert.equal(await page.getByLabel("Your name").inputValue(), "Sam");
      assert.equal(await page.evaluate(() => document.activeElement.name), "code", "the focus is not on the wrong field");
      await page.getByLabel("Setup code").fill(code.toLowerCase());
      await page.getByLabel("Password").fill(PASSWORD);
      await page.keyboard.press("Enter");
      await page.waitForURL(/\/admin\/start$/); // signed in: no second password
      assert.equal(await step(), "What should this bridge do?");
      assert.ok(await noSideScroll(page), "the choice scrolls sideways");
      await page.getByRole("button", { name: "Continue" }).click(); // as it is ticked
      await page.getByRole("heading", { name: "Choose where your games are" }).and(page.locator("[aria-current] h2")).waitFor();
      const more = page.locator("details.more:not([open]) summary"); // closed when this machine shows folders of its own
      if (await more.count()) await more.click();
      const where = page.getByLabel("Folder, or address of the server");
      await where.fill(join(home, "gmaes"));
      await page.getByRole("button", { name: "Add", exact: true }).click();
      await page.getByText("Check the spelling.").waitFor();
      assert.equal(await step(), "Choose where your games are");
      assert.ok(await noSideScroll(page), "the first step scrolls sideways");
      await where.fill(games);
      await page.getByRole("button", { name: "Add", exact: true }).click();
      await landed(page, /m=added/);
      await page.getByRole("heading", { name: "Connect a console" }).and(page.locator("[aria-current] h2")).waitFor({ timeout: 15000 });
      await page.locator("svg.qr").waitFor();
      assert.ok(await noSideScroll(page), "the last step scrolls sideways");
      await page.getByRole("button", { name: "Copy" }).click(); // the focus stays on it: the request shows all the same
      const asked = await page.request.post(`${base}/api/lantern/v1/pairing`, { data: { schema: 1, device: "Attic console", scopes: ["library"] } });
      assert.ok(asked.ok(), `the pairing was refused: ${asked.status()}`);
      await page.locator("article.pairing").waitFor({ timeout: 8000 });
      assert.ok((await page.locator("[data-says]").textContent()).includes("Compare the code"), "a screen reader is told nothing");
      assert.equal(await page.locator(".toast", { hasText: "waiting to pair" }).count(), 0, "a toast says it again");
      // what is being typed is not taken away by another request, which shows once the field is left
      await page.locator("article.pairing [name=user]").fill("sam");
      await page.request.post(`${base}/api/lantern/v1/pairing`, { data: { schema: 1, device: "Second console", scopes: ["library"] } });
      await page.waitForTimeout(2500);
      assert.equal(await page.locator("article.pairing [name=user]").first().inputValue(), "sam");
      assert.equal(await page.locator("article.pairing").count(), 1);
      await page.locator("article.pairing button[value=approve]").first().click();
      await page.getByText("All set.", { exact: true }).waitFor();
      assert.ok(await page.getByRole("link", { name: "Another console asks to connect." }).isVisible());
      assert.equal(await step(), "Keep a backup");
      await page.getByRole("button", { name: "Turn on daily backups" }).click();
      await page.getByText("Backups are on.").waitFor({ timeout: 15000 });
      assert.ok(await noSideScroll(page), "the finished guide scrolls sideways");
    } finally {
      await context.close();
      proxy.close();
      proxy.closeAllConnections();
      fresh.removeAllListeners("exit");
      fresh.kill();
      await new Promise((resolve) => { fresh.exitCode !== null ? resolve() : fresh.once("exit", resolve); setTimeout(resolve, 5000).unref(); });
      rmSync(home, { recursive: true, force: true });
    }
  });
}

// two-factor sign-in, turned off again at the end: every other test signs in with the password alone
const code = (secret, ahead) => { // RFC 6238, as an app computes it
  const bits = [...secret].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000) + ahead));
  const hash = createHmac("sha1", Buffer.from(bits.match(/.{8}/g).map((byte) => parseInt(byte, 2)))).update(counter).digest();
  return String((hash.readUInt32BE(hash[19] & 15) & 0x7fffffff) % 1e6).padStart(6, "0");
};
for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: two-factor sign-in is turned on, asked for, replaced by a recovery code and turned off`, size, async (page) => {
    page.on("dialog", (dialog) => dialog.accept());
    await page.goto(BASE.replace(/\/admin$/, '/account/security'));
    await page.locator("#two-factor").getByRole("button", { name: "Turn on" }).click();
    await page.getByRole("img", { name: "QR code to add this account to an app" }).waitFor();
    assert.ok(await noSideScroll(page), "the setup scrolls sideways");
    const link = new URL(await page.getByRole("link", { name: "Open in an app on this device" }).getAttribute("href"));
    assert.equal(link.searchParams.get("issuer"), "Browser tests");
    const secret = link.searchParams.get("secret");
    const field = page.getByLabel("Type the six digits the app shows:");
    assert.ok(await field.evaluate((el) => el === document.activeElement), "the code is not where one types");
    await field.fill(code(secret, 0));
    await page.keyboard.press("Enter");
    await page.getByText("Two-factor sign-in is on.").waitFor();
    const codes = await page.locator(".codes li code").allTextContents();
    assert.equal(codes.length, 10);
    assert.ok(await noSideScroll(page), "the recovery codes scroll sideways");
    const signIn = async () => {
      await page.context().clearCookies();
      await page.goto(`${BASE}/login`);
      await page.fill("input[name=name]", "boss");
      await page.fill("input[name=password]", PASSWORD);
      await page.getByRole("button", { name: "Sign in" }).click();
      await page.waitForURL(`${BASE}/login/code`);
    };
    await signIn();
    assert.ok(await noSideScroll(page), "the code scrolls sideways");
    await page.getByLabel("Six-digit code").fill(code(secret, 1));
    await page.keyboard.press("Enter");
    await page.waitForURL(`${BASE}/`);
    await signIn();
    await page.getByText("I do not have my phone").click();
    await page.getByLabel("Recovery code", { exact: true }).fill(codes[0]);
    await page.getByRole("button", { name: "Use this code" }).click();
    await page.waitForURL(`${BASE}/`);
    await page.getByText("A recovery code opened your account").waitFor();
    assert.ok(await noSideScroll(page), "what is told scrolls sideways");
    await page.getByRole("button", { name: "I have read it" }).click();
    await page.getByText("A recovery code opened your account").waitFor({ state: "detached" });
    await page.goto(BASE.replace(/\/admin$/, '/account/security'));
    await page.getByText("9 recovery codes left.").waitFor();
    await page.locator("#two-factor").getByRole("button", { name: "Turn off" }).click();
    await page.locator("dialog[open] button").filter({ hasText: "Turn off" }).click();
    await page.getByText("Two-factor sign-in is off.").waitFor();
  });
}

// passkeys, kept by a password manager that is Chrome's own virtual authenticator; `localhost` is a name, where a
// browser takes them without https. All are removed at the end.
for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a passkey is made, offered in the field of the name, used from the button, renamed and removed`, size, async (page) => {
    const near = `http://localhost:${PORT}/admin`;
    const chrome = await page.context().newCDPSession(page);
    await chrome.send("WebAuthn.enable");
    const { authenticatorId } = await chrome.send("WebAuthn.addVirtualAuthenticator", {
      options: { protocol: "ctap2", ctap2Version: "ctap2_1", transport: "internal", hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true, defaultBackupEligibility: true, defaultBackupState: true },
    });
    const touches = (enabled) => chrome.send("WebAuthn.setAutomaticPresenceSimulation", { authenticatorId, enabled });
    const verified = (isUserVerified) => chrome.send("WebAuthn.setUserVerified", { authenticatorId, isUserVerified });
    const held = async () => (await chrome.send("WebAuthn.getCredentials", { authenticatorId })).credentials;
    const fits = async (what) => {
      assert.ok(await noSideScroll(page), `${what} scrolls sideways`);
      if (label !== "phone") return;
      const small = await page.evaluate(() => [...document.querySelectorAll("main :is(.passkey, #passkeys, #passkey-form) :is(button, a.button, summary)")].filter((el) => el.checkVisibility()).map((el) => [el.textContent.trim(), Math.round(el.getBoundingClientRect().height)]).filter(([, height]) => height < 44));
      assert.deepEqual(small, [], `${what}: under 44 px`);
    };
    const signedOut = async () => { await page.context().clearCookies(); await page.goto(`${near}/login`); };

    await page.goto(`${near}/login`);
    assert.equal(await page.locator("[data-passkey]").count(), 0, "a passkey is asked for and nobody has one");
    await page.fill("input[name=name]", "boss");
    await page.fill("input[name=password]", PASSWORD);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page.waitForURL(`${near}/`);
    await page.goto(near.replace(/\/admin$/, '/account/security'));
    const card = page.getByRole("region", { name: "Passkeys" });
    await card.getByRole("button", { name: "Add a passkey" }).click();
    const create = page.getByRole("button", { name: "Create the passkey" });
    assert.ok(await create.evaluate((el) => el === document.activeElement), "the keyboard is not on the button");
    await fits("the page that makes a passkey");
    await verified(false); // as when the person closes the window of the browser
    await page.keyboard.press("Enter");
    await page.getByRole("alert").getByText("No passkey was made.").waitFor();
    assert.ok(await create.evaluate((el) => el === document.activeElement), "the keyboard is lost after a refusal");
    await verified(true);
    await page.keyboard.press("Enter");
    await page.getByText("Passkey added. Next time, sign in with it.").waitFor();
    await fits("the list of passkeys");
    const [made] = await held();
    assert.ok(made.isResidentCredential && made.rpId === "localhost", "a manager could not offer it by itself");
    await card.getByRole("button", { name: "Add a passkey" }).click();
    await create.click();
    await page.getByRole("alert").getByText("already holds a passkey for you here").waitFor();

    await touches(false);
    await signedOut();
    const field = page.locator("input[name=name]");
    assert.equal(await field.getAttribute("autocomplete"), "username webauthn");
    await page.getByRole("button", { name: "Sign in with a passkey" }).waitFor();
    await fits("the sign-in");
    await touches(true);
    const other = page.getByRole("button", { name: "Sign in with a passkey" });
    await other.focus();
    await page.keyboard.press("Enter");
    await page.waitForURL(`${near}/`);
    await signedOut(); // offered in the field of the name, and picked there at once: nothing is pressed on the page
    await page.waitForURL(`${near}/`);
    assert.ok((await held())[0].signCount >= 2);

    await page.goto(near.replace(/\/admin$/, '/account/security'));
    await card.getByText("last used on").waitFor();
    await card.locator("summary").click();
    await fits("the new name of a passkey");
    await card.getByRole("textbox", { name: "Name" }).fill("Pocket");
    await card.getByRole("button", { name: "Save" }).click();
    await page.getByText("Passkey renamed.").waitFor();
    await card.getByRole("button", { name: "Remove Pocket" }).click();
    await page.locator("dialog[open]").getByText("Remove the passkey Pocket?").waitFor();
    await page.locator("dialog[open] button").filter({ hasText: "Remove" }).click();
    await page.getByText("Passkey removed: it opens nothing any more.").waitFor();
    assert.equal(await card.locator(".keys li").count(), 0);
    // the manager is told which are left: Chrome's own forgets the one that opens nothing
    for (let tries = 0; tries < 20 && (await held()).length; tries++) await page.waitForTimeout(100);
    assert.equal((await held()).length, 0, "the manager still offers a passkey that opens nothing");
    await signedOut();
    assert.equal(await page.locator("[data-passkey]").count(), 0);
  }, true);
}

// last: a change of settings swaps the server, and this one does not read its library again (run=False)
for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a game is removed from the rankings and put back`, size, async (page) => {
    await page.goto(`${BASE}/statistics`);
    await page.locator(".tabs").getByRole("link", { name: "Rankings", exact: true }).click();
    await page.waitForURL(/\/statistics\/rankings$/);
    const ranked = page.locator("div.ranked ol").first().locator("li");
    assert.equal(await ranked.count(), 3);
    assert.equal(await page.locator("div.ranked section").filter({ hasText: "Most downloaded" }).locator("li").count(), 3);
    await page.getByRole("button", { name: "Remove: Kite Race" }).first().click();
    await page.getByText("Removed: no list shows this game any more.").waitFor();
    assert.equal(await page.locator("div.ranked li").filter({ hasText: "Kite Race" }).count(), 0);
    assert.ok(await noSideScroll(page), "the page scrolls sideways");
    await page.getByRole("button", { name: "Put Kite Race back in the rankings" }).click();
    await page.getByText("Put back: the lists may show this game again.").waitFor();
    assert.equal(await ranked.count(), 3);
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: webhooks: added after a word on its address, tested, sent again, renewed, paused, deleted`, size, async (page) => {
    const calls = [];
    let answer = 500; // the first call fails for good: it is sent again by hand
    const receiver = createServer((asked, reply) => {
      let text = "";
      asked.on("data", (chunk) => (text += chunk));
      asked.on("end", () => { calls.push({ headers: asked.headers, body: JSON.parse(text) }); reply.writeHead(answer).end(); });
    });
    await new Promise((resolve) => receiver.listen(0, "127.0.0.1", resolve));
    const name = `Shelf lamp ${label}`;
    const fits = async (what) => {
      assert.ok(await noSideScroll(page), `${what} scrolls sideways`);
      if (label !== "phone") return;
      const small = await page.evaluate(() => [...document.querySelectorAll("main :is(button, a.button, label.check)")].filter((el) => el.checkVisibility()).map((el) => [el.textContent.trim(), Math.round(el.getBoundingClientRect().height)]).filter(([, height]) => height < 44));
      assert.deepEqual(small, [], `${what}: under 44 px`);
    };
    const confirm = () => page.locator("dialog[open] button[value=yes]").click();
    try {
      await page.goto(`${BASE}/config/webhooks`);
      await page.getByRole("link", { name: "Add a webhook" }).click();
      await page.getByLabel("Name", { exact: true }).fill(name);
      await page.getByLabel("Address to call").fill(`http://127.0.0.1:${receiver.address().port}/hook/very-secret`);
      const events = page.getByRole("group", { name: "Events" });
      assert.equal(await events.getByRole("checkbox").count(), 43, "every event can be chosen");
      assert.ok(await events.getByRole("group", { name: "Library" }).getByLabel("Files added").isChecked());
      await fits("the form");
      await page.getByRole("button", { name: "Add", exact: true }).click();
      const ask = page.getByRole("group", { name: "This address is on your network: 127.0.0.1" });
      await ask.waitFor();
      assert.ok(await ask.getByRole("checkbox", { name: "Allow 127.0.0.1 for this webhook" }).evaluate((el) => el === document.activeElement), "the keyboard is on the question");
      await fits("the question");
      await page.keyboard.press("Space");
      await page.getByRole("button", { name: "Add", exact: true }).click();
      const box = page.getByRole("region", { name: "The secret of this webhook" });
      const secret = (await box.locator("code").innerText()).trim();
      assert.match(secret, /^whsec_/);
      assert.equal(await page.locator("h1").innerText(), name);
      await fits("the page of a webhook");
      assert.ok(!(await page.content()).includes("very-secret"), "the address is not shown");
      await page.getByRole("button", { name: "Send a test" }).click();
      await page.getByText("It has a problem of its own: error 500.").first().waitFor(); // it follows the server by itself
      await page.locator("#live").getByText("Try 1 of 7").waitFor();
      await page.locator("#live").getByRole("button", { name: "Try now: Trial call" }).click();
      await page.locator("#live").getByText("Try 2 of 7").waitFor();
      await fits("a call that waits for its next try");
      assert.equal(await box.count(), 0, "the secret was shown once");
      assert.equal(calls[0].body.type, "webhook.test");
      assert.ok(calls[0].headers["webhook-signature"].startsWith("v1,"));
      await page.getByRole("button", { name: "Pause", exact: true }).click();
      await confirm();
      await page.getByRole("button", { name: "Resume" }).click();
      answer = 204;
      await page.getByRole("button", { name: "Send again: Trial call" }).click();
      await page.locator("#live").getByText("Taken", { exact: true }).waitFor();
      await page.locator("#live").getByText("The last call was taken.").waitFor();
      assert.equal(calls.at(-1).headers["webhook-id"], calls[0].headers["webhook-id"], "the same event");
      await fits("what was sent");
      await page.getByRole("button", { name: "Make a new secret" }).click();
      await confirm();
      await box.waitFor();
      assert.notEqual((await box.locator("code").innerText()).trim(), secret);
      await page.goto(`${BASE}/config/webhooks`);
      const line = page.locator(".topics li", { hasText: name });
      assert.ok((await line.innerText()).includes("The last call was taken."));
      await fits("the list");
      await line.getByRole("link", { name }).click();
      await page.getByRole("button", { name: "Delete this webhook" }).click();
      await confirm();
      await page.getByText("The webhook is deleted.").waitFor();
      assert.equal(await page.locator(".topics li", { hasText: name }).count(), 0);
    } finally {
      receiver.close();
    }
  });
}

for (const [label, size] of [["desktop", { width: 1280, height: 800 }], ["phone", { width: 390, height: 800 }]]) {
  await test(`${label}: a maintenance is planned, begun, said on every open page, made longer and ended`, size, async (page) => {
    const other = await page.context().newPage(); // another page, open all along
    await other.goto(`${BASE}/library`);
    const bar = (where) => where.locator(".works");
    const fits = async (where, what) => {
      assert.ok(await noSideScroll(where), `${what} scrolls sideways`);
      if (label !== "phone") return;
      const small = await where.evaluate(() => [...document.querySelectorAll(".works button, .go button")].filter((el) => el.checkVisibility() && el.getBoundingClientRect().height < 44).length);
      assert.equal(small, 0, `${what}: under 44 px`);
    };
    await page.goto(`${BASE}/maintenance`);
    assert.ok(await page.getByLabel("Day and time").isHidden(), "the hour is for later only");
    await page.getByRole("radio", { name: "Later" }).check();
    assert.match(await page.locator("[data-said]").innerText(), /^It starts .+\. .+/);
    await page.getByLabel("What the consoles show (optional)").fill("A larger disk.");
    const drawn = page.locator("[data-preview]");
    assert.equal(await drawn.locator("[data-words]").innerText(), "A larger disk.");
    assert.match(await drawn.locator("[data-back]").innerText(), /Back around .+/);
    await page.getByRole("radio", { name: "No end" }).check();
    assert.ok(await drawn.locator("[data-back]").isHidden(), "nobody knows when");
    await page.getByRole("radio", { name: "2 h" }).check();
    await fits(page, "the form");
    await page.getByRole("button", { name: "Plan the maintenance" }).click();
    await bar(page).getByText("Maintenance planned:").waitFor();
    assert.ok(await page.getByRole("radio", { name: "2 h" }).isChecked());

    await page.getByRole("radio", { name: "Now" }).check();
    await page.getByRole("button", { name: "Save" }).click();
    await bar(page).getByText("In maintenance: the consoles wait.").waitFor();
    await bar(other).getByText("In maintenance: the consoles wait.").waitFor(); // without loading it again
    await fits(page, "the page"), await fits(other, "the bar");

    await page.getByLabel("What the consoles show (optional)").fill("Nearly done.");
    await bar(other).getByRole("button", { name: "30 more minutes" }).click();
    await other.locator("#toasts").getByText("It lasts 30 minutes longer.").waitFor();
    assert.ok(new URL(other.url()).pathname.endsWith("/library"), "one stays where one was");
    await bar(other).getByRole("button", { name: "End it" }).click();
    await other.locator("dialog[open] button[value=yes]").click();
    await other.locator("#toasts").getByText("The maintenance is over: the consoles come back.").waitFor();
    assert.equal(await bar(other).count(), 0);
    await bar(page).waitFor({ state: "detached" });
    assert.equal(await page.getByLabel("What the consoles show (optional)").inputValue(), "Nearly done.", "what was typed stays");
    await other.close();
  });
}

// -- the living landscape (static/sky.js) and the frame at the widths between a phone and a wide screen ----------
const pictured = (page) => page.evaluate(() => document.querySelector(".sky canvas").toDataURL());
const later = (page) => page.waitForTimeout(600);
await test("the sky lives behind a page, holds still for less motion and stops with a hidden tab", { width: 1440, height: 900 }, async (page) => {
  await page.goto(`${BASE}/library`);
  const sky = page.locator(".sky.live");
  assert.equal(await sky.evaluate((el) => getComputedStyle(el).position), "fixed", "behind the whole window");
  assert.equal(await sky.evaluate((el) => el.clientHeight), 900);
  const first = await pictured(page);
  await later(page);
  assert.notEqual(await pictured(page), first, "it moves");
  await page.evaluate(() => { Object.defineProperty(document, "hidden", { configurable: true, get: () => true }); document.dispatchEvent(new Event("visibilitychange")); });
  const hidden = await pictured(page);
  await later(page);
  assert.equal(await pictured(page), hidden, "nothing is drawn while the tab is hidden");
  await page.evaluate(() => { delete document.hidden; document.dispatchEvent(new Event("visibilitychange")); });
  await later(page);
  assert.notEqual(await pictured(page), hidden, "and it goes on");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await later(page);
  const still = await pictured(page);
  await later(page);
  assert.equal(await pictured(page), still, "one still picture");
  await page.goto(`${BASE}/`);
  assert.equal(await page.locator(".sky.live.scene canvas").count(), 1, "a page with a scene keeps the lake under it");
  assert.ok(await noSideScroll(page));
});
for (const [width, side, bar] of [[390, 0, true], [900, 70, false], [1440, 248, false], [3440, 300, false]]) {
  await test(`the menu and the sky fit ${width} px`, { width, height: 900 }, async (page) => {
    await page.goto(`${BASE}/config`);
    assert.equal(await page.locator(".tabbar").isVisible(), bar);
    if (side) {
      const found = (await page.locator("nav.side").boundingBox()).width;
      assert.ok(found >= side * 0.95 && found <= side * 1.5, `menu ${found} px wide`);
      assert.equal(await page.locator(".side li a[aria-current]").getAttribute("title"), "Settings");
    }
    assert.ok(await noSideScroll(page));
  });
}

await browser.close();
server.kill();
if (process.env.RESULTS) writeFileSync(process.env.RESULTS, JSON.stringify(results));
process.exit(failed ? 1 : 0);
