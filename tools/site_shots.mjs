// The screenshots of the Bridge's site (site/assets/shots/), taken from tools/demo_serve.py's made-up library:
//
//   node tools/site_shots.mjs [--language fr]... [--only library]...
//
// For each language, each picture of SHOTS in both themes, whole and cut for a phone, as landscape.shot() takes them:
//
//   site/assets/shots/<the language's folder>/<name>{,-phone}-{light,dark}.webp   (English's folder is shots/ itself)
//
// Every picture is one element of a page, or what starts at it, and never the menu but in the library's: when the
// pages move, SHOTS is what changes, and this one command takes them all again (about four minutes).
// Needs `playwright`, and Pillow for the WebP; PYTHON= the venv's Python, CHROME= a browser already there, JOBS=
// languages at once (3).
import { spawn, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_MODULE || "playwright");
const PYTHON = process.env.PYTHON || "python";
const PORT = Number(process.env.PORT || "8771");
const PASSWORD = "correct horse battery staple";
const TEXTS = JSON.parse(readFileSync("tools/demo_texts.json", "utf8"));
const COVERS = "site/assets/covers";
const OUT = "site/assets/shots";

const GAP = 12;  // around them, less than what is between two cards; a fourth value is the one below and a fifth the one above, where something is closer

// `path`: the page, of the administration or, when it begins with a slash, of a person's own (noah's). For each cut, the window's width, the element the picture starts at (none: the top of the page) and
// the one it ends with, whole; `link`: the picture is of the page this link of `path` leads to; `open`: what is pressed first; its height is theirs, so it changes with the language, and the site reads it in the file. `more`: taken from a library that has other bridges (MORE), which the others do not.
const SHOTS = {
  library: { path: "library", wide: [1280, null, ".shelf li:nth-child(6)"], phone: [390, ".shelf", ".shelf li:nth-child(4)"] },
  player: { path: "/account/games", wide: [700, null, ".covers li:nth-child(8)"], phone: [390, ".covers", ".covers li:nth-child(6)"] },
  send: { path: "/account/game?platform=switch&title_id=0100ABCD00020000", open: ".chooser > summary", wide: [700, ".hero.picked", ".hero.picked"], phone: [390, ".sendto", ".sendto", 4] },
  sent: { path: "/account/sent", wide: [700, ".sends > li", ".sends > li:nth-child(2)"], phone: [390, ".sends > li", ".sends > li:nth-child(2)"] },
  invitation: { path: "invitations", link: "a[href^='/admin/invitations/i_']", wide: [700, ".give", ".give .qr"], phone: [390, ".give li", ".give code.code", 6] },
  roles: { more: true, path: "roles", open: ".people li:last-child summary", wide: [700, ".people", ".people li:last-child fieldset:nth-of-type(1)"], phone: [390, ".people li:last-child", ".people li:last-child fieldset:nth-of-type(1) label:nth-of-type(4)", 3] },
  mirrors: { more: true, path: "mirrors", wide: [700, ".sources > .mirror", ".sources > .mirror .deeds"], phone: [390, ".sources > .mirror h2", ".sources > .mirror .standing"] },
  going_on: { more: true, path: "bridges/to/holiday-home", wide: [700, "#going-on", "#going-on", 0, -2], phone: [390, "#going-on", "#going-on", 0, -2] },
  standby: { more: true, path: "standby", wide: [700, ".across", ".across"], phone: [390, ".across", ".across"] },
};
// What tools/demo_serve.py adds for the pictures with `more`: a role made here, mirrors, linked bridges, a standby that keeps copies.
const MORE = { DEMO_ROLE: "1", DEMO_BRIDGES: "1", DEMO_MIRRORS: "1", DEMO_STANDBY: "copies", DEMO_NETWORK: "quiet" };
const ADDRESS = "games.example.org";  // the server's, where a page says it

const wanted = (flag, all) => {
  const chosen = process.argv.flatMap((arg, at) => (arg === flag ? [process.argv[at + 1]] : []));
  for (const one of chosen) if (!all.includes(one)) throw new Error(`${flag}: ${one} is not one of ${all.join(", ")}`);
  return chosen.length ? chosen : all;
};
const languages = wanted("--language", Object.keys(TEXTS));
const names = wanted("--only", Object.keys(SHOTS));

const browser = await chromium.launch(process.env.CHROME ? { executablePath: process.env.CHROME, args: ["--no-sandbox"] } : {});
const work = mkdtempSync(join(tmpdir(), "site-shots-"));

/** The drawings of the site as the pictures the demo's library serves: a bridge takes no SVG. */
async function pictures() {
  const page = await browser.newPage();
  const draw = async (svg, file, width, height, position) => {
    await page.setViewportSize({ width, height });
    const markup = readFileSync(svg, "utf8").replace("<svg ", `<svg preserveAspectRatio="${position}" style="display:block;width:100vw;height:100vh" `);
    await page.setContent(`<body style="margin:0">${markup}`);
    await page.screenshot({ path: join(work, file) });
  };
  for (const file of readdirSync(COVERS)) await draw(join(COVERS, file), file.replace(".svg", ".png"), 480, 640, "xMidYMid slice");
  await draw(join(COVERS, "tidepool-racers.svg"), "race-night.png", 960, 540, "xMidYMax slice");
  await page.close();
}

function webp(png, file) {
  const code = "import sys; from PIL import Image; Image.open(sys.argv[1]).convert('RGB').save(sys.argv[2], quality=76, method=6)";
  const done = spawnSync("python3", ["-c", code, png, file], { stdio: "inherit" });
  if (done.status !== 0) throw new Error(`${file}: not written`);
}

async function take(language, port, more, names) {
  const admin = `http://127.0.0.1:${port}/admin`;
  const server = spawn(PYTHON, ["tools/demo_serve.py", String(port)], {
    stdio: ["ignore", "pipe", "inherit"],
    env: { ...process.env, DEMO_LANGUAGE: language, DEMO_PICTURES: work, ...(more ? MORE : {}) },
  });
  try {
    await new Promise((resolve, reject) => {
      server.stdout.on("data", (chunk) => String(chunk).includes("ready") && setTimeout(resolve, 200));
      server.on("exit", (code) => reject(new Error(`the demo server stopped (${code})`)));
    });
    const folder = language === "en-US" ? OUT : join(OUT, language.toLowerCase());
    mkdirSync(folder, { recursive: true });
    for (const cut of ["wide", "phone"]) {
      // One session a browser: maya's for the administration, noah's for the pages of a person.
      const made = () => browser.newContext({ deviceScaleFactor: cut === "phone" ? 2 : 1.5, reducedMotion: "reduce" });
      const [context, theirs] = [await made(), await made()];
      for (const one of [context, theirs]) await one.addCookies([{ name: "lb_lang", value: language === "en-US" ? "en" : language, url: admin }]);
      // An invitation says the server's address, which is the one its page is asked at: a proxy's, in HTTPS.
      await context.route(/\/admin\/invitations\/i_[^/?]+$/, async (route) => {
        const headers = { ...route.request().headers(), host: ADDRESS, "x-forwarded-proto": "https" };
        await route.fulfill({ response: await route.fetch({ headers }) });
      });
      const [desk, own] = [await context.newPage(), await theirs.newPage()];
      await desk.goto(`${admin}/login`);
      await desk.fill("input[name=name]", "maya");
      await desk.fill("input[name=password]", PASSWORD);
      await desk.press("input[name=password]", "Enter");
      await desk.waitForURL(`${admin}/`);
      await own.goto(new URL("/account/login", admin).href);
      await own.fill("input[name=name]", "noah");
      await own.fill("input[name=password]", PASSWORD);
      await own.press("input[name=password]", "Enter");
      await own.waitForURL(/\/account$/);
      for (const name of names) {
        const shot = SHOTS[name];
        const page = shot.path.startsWith("/") ? own : desk;
        const [width, from, to, below = GAP, above = GAP] = shot[cut];
        for (const theme of ["light", "dark"]) {
          await page.setViewportSize({ width, height: 900 });
          await page.emulateMedia({ colorScheme: theme });
          await page.goto(shot.path.startsWith("/") ? new URL(shot.path, admin).href : `${admin}/${shot.path}`);
          if (shot.link) await page.goto(new URL(await page.locator(shot.link).first().getAttribute("href"), admin).href);
          // The menu stands beside the page on all but a phone: a picture of an element is taken of a window wider by
          // it, and cut past it.
          const menu = () => page.evaluate(() => Math.round(document.querySelector("main").getBoundingClientRect().left));
          let left = from ? await menu() : 0;
          if (left) {
            await page.setViewportSize({ width: width + left, height: 900 });
            left = await menu();
          }
          if (shot.open) await page.locator(shot.open).first().click();
          await page.evaluate(() => document.fonts.ready);
          await page.waitForTimeout(400);
          // What stays on the screen while the page scrolls (the phone's bars) would be drawn across an element's picture.
          if (from || shot.path.startsWith("/")) await page.evaluate(() => document.querySelectorAll(".phonebar, .tabbar").forEach((bar) => bar.remove()));
          const edge = (selector, side) => page.locator(selector).first().evaluate((e, s) => e.getBoundingClientRect()[s] + window.scrollY, side);
          const top = from ? Math.floor(await edge(from, "top")) - above : 0;
          const height = Math.ceil(await edge(to, "bottom")) + below - top;
          const png = join(work, `${language}-${name}-${cut}-${theme}.png`);
          await page.screenshot({ path: png, fullPage: true, clip: { x: left, y: top, width, height } });
          webp(png, join(folder, `${name}${cut === "phone" ? "-phone" : ""}-${theme}.webp`));
        }
      }
      await context.close();
      await theirs.close();
    }
    console.log(`site_shots: ${language}: ${names.join(", ")}`);
  } finally {
    server.kill();
  }
}

try {
  await pictures();
  const queue = languages
    .flatMap((language) => [false, true].map((more) => [language, more, names.filter((name) => Boolean(SHOTS[name].more) === more)]))
    .filter(([, , some]) => some.length)
    .map(([language, more, some], at) => [language, PORT + at, more, some]);
  await Promise.all(Array.from({ length: Number(process.env.JOBS || "3") }, async () => {
    for (let next = queue.shift(); next; next = queue.shift()) await take(...next);
  }));
} finally {
  await browser.close();
  rmSync(work, { recursive: true, force: true });
}
