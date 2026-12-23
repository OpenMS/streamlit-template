// End-to-end test of the Electron app: drives the real app window with
// Playwright, the way a user would.
//   node scripts/e2e.js [--exe <installed app executable>] [--out <dir>] [--scenario <file.js>] ...
// Without --exe it starts the shell from this checkout (npx electron .).
//
// It first opens every page in the app's navigation and fails on any Python
// exception shown on a page. Each --scenario module then gets the helpers
// below to run app-specific steps, e.g. a workflow and its viewer:
//   module.exports = async (t) => { await t.open("Workflow"); ... }
//
// It times what a user waits for: the app window, every page until Streamlit
// has drawn it and its components (OpenMS-Insight, plots) have loaded, and
// whatever a scenario wraps in t.timed(). The times go to <out>/timings.json
// and, in GitHub Actions, to the job summary.
const fs = require("fs");
const path = require("path");

function loadPlaywright() {
  for (const name of ["playwright-core", "playwright"]) {
    try {
      return require(name);
    } catch (_) {}
  }
  throw new Error("Playwright is missing: run `npm ci` in electron/ (playwright-core is a devDependency)");
}

function parseArgs(argv) {
  const args = { scenarios: [], out: path.resolve("e2e-output") };
  for (let i = 0; i < argv.length; i++) {
    const key = argv[i];
    const value = argv[++i];
    if (key === "--exe") args.exe = path.resolve(value);
    else if (key === "--out") args.out = path.resolve(value);
    else if (key === "--scenario") args.scenarios.push(path.resolve(value));
    else throw new Error(`unknown argument ${key}`);
  }
  return args;
}

async function launch(_electron, exe) {
  const env = { ...process.env };
  // The installed app must not run its own smoke test or update dialog here.
  delete env.OPENMS_APP_SMOKE_TEST;
  env.OPENMS_APP_NO_UPDATE_CHECK = "1";
  const sandbox = process.platform === "linux" ? ["--no-sandbox"] : [];
  if (exe) return _electron.launch({ executablePath: exe, args: sandbox, env, timeout: 120000 });
  const electronDir = path.resolve(__dirname, "..");
  return _electron.launch({ executablePath: require("electron"), args: [...sandbox, electronDir], env, timeout: 120000 });
}

// Streamlit marks its root element with the script state; "notRunning" for a
// while means the page has finished rendering (fragments may still poll).
// Returns the milliseconds until the page went quiet (without the quiet time).
async function settle(page, { timeout = 120000, quiet = 1500 } = {}) {
  const started = Date.now();
  let idleSince = null;
  while (Date.now() - started < timeout) {
    const state = await page
      .locator('[data-testid="stApp"]')
      .first()
      .getAttribute("data-test-script-state")
      .catch(() => null);
    if (state === "notRunning") {
      idleSince = idleSince || Date.now();
      if (Date.now() - idleSince >= quiet) return idleSince - started;
    } else {
      idleSince = null;
    }
    await page.waitForTimeout(250);
  }
  throw new Error(`page did not finish running within ${timeout / 1000}s: ${page.url()}`);
}

async function exceptions(page) {
  return page.locator('[data-testid="stException"]').allInnerTexts();
}

// Times measured during the run, in seconds: [{ what, seconds }].
const timings = [];
function record(what, ms) {
  const seconds = Math.round(ms / 100) / 10;
  timings.push({ what, seconds });
  console.log(`   time: ${what}: ${seconds} s`);
}

// Waits until every custom component frame (OpenMS-Insight, Vue, plots) has
// loaded and drawn something; returns the milliseconds that took.
async function componentsReady(page, { timeout = 180000 } = {}) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const frames = page.frames().filter((f) => f !== page.mainFrame() && /\/component\//.test(f.url()));
    const drawn = await Promise.all(
      frames.map((f) =>
        f
          .evaluate(() => document.readyState === "complete" && document.body && document.body.innerText.trim().length + document.querySelectorAll("canvas, svg").length > 0)
          .catch(() => false)
      )
    );
    if (drawn.every(Boolean)) return { ms: Date.now() - started, frames: frames.length };
    await page.waitForTimeout(250);
  }
  return { ms: Date.now() - started, frames: -1 };
}

function writeTimings(out) {
  fs.writeFileSync(path.join(out, "timings.json"), JSON.stringify(timings, null, 2));
  const summary = process.env.GITHUB_STEP_SUMMARY;
  if (!summary || !timings.length) return;
  const os = { win32: "Windows", darwin: "macOS", linux: "Linux" }[process.platform] || process.platform;
  const rows = timings.map((r) => `| ${r.what} | ${r.seconds} |`).join("\n");
  fs.appendFileSync(summary, `### Load times in the app window (${os})\n\n| What | Seconds |\n|---|---|\n${rows}\n\n`);
}

function makeHelpers(app, page, baseUrl, out) {
  let shots = 0;
  const t = {
    app,
    page,
    baseUrl,
    out,
    log: (...msg) => console.log("  ", ...msg),
    settle: (opts) => settle(page, opts),

    // Open a page by its URL path ("FLASHDeconvWorkflow") or by a title from
    // the navigation ("Workflow"); a title shared by several sections needs
    // the URL path. A page that does heavy work on its first draw can pass a
    // longer { timeout } for settling.
    // Records how long the page took to draw, and its components to load.
    async open(target, opts) {
      const link = page.locator(`[data-testid="stSidebarNav"] a[href$="/${target}"]`);
      const started = Date.now();
      if ((await link.count()) === 1) await link.click();
      else await page.locator('[data-testid="stSidebarNav"] a', { hasText: target }).first().click();
      await settle(page, opts);
      const drawn = Date.now() - started - 1500;
      const comps = await componentsReady(page);
      record(`page ${target || "home"}`, drawn);
      if (comps.frames > 0) record(`page ${target || "home"}: ${comps.frames} components loaded`, drawn + comps.ms);
      else if (comps.frames < 0) t.log(`components of ${target} did not finish loading`);
    },

    // Runs `fn` and records how long it took as `what`.
    async timed(what, fn) {
      const started = Date.now();
      const result = await fn();
      record(what, Date.now() - started);
      return result;
    },
    record,

    async clickTab(name) {
      await page.getByRole("tab", { name }).first().click();
      await settle(page);
    },

    async clickButton(name) {
      await page.getByRole("button", { name }).first().click();
      await settle(page);
    },

    // Picks an option in the st.multiselect or st.selectbox with this label.
    async choose(label, option) {
      const widget = page
        .locator('[data-testid="stMultiSelect"], [data-testid="stSelectbox"]')
        .filter({ has: page.locator('[data-testid="stWidgetLabel"]', { hasText: label }) })
        .first();
      const multi = (await widget.getAttribute("data-testid")) === "stMultiSelect";
      // The text field of the widget: a combobox from Streamlit 1.68 on, a
      // BaseWeb select before.
      const input = widget.locator('input[role="combobox"], [data-baseweb="select"] input').first();
      await input.click();
      // Type the option first: the dropdown lists only the options that fit
      // the window (none at all in a small one, such as xvfb's 640x480).
      await input.fill(option);
      await page.getByRole("option", { name: option }).first().click();
      // A multiselect stays open after a pick. Escape on a selectbox would
      // clear the value just chosen.
      if (multi) await page.keyboard.press("Escape");
      await settle(page);
    },

    // Waits until a custom component frame matches `selector`; returns it.
    async waitForComponent(selector, { timeout = 180000 } = {}) {
      const started = Date.now();
      while (Date.now() - started < timeout) {
        for (const frame of t.componentFrames()) {
          if ((await frame.locator(selector).count().catch(() => 0)) > 0) return frame;
        }
        await t.assertNoException();
        await page.waitForTimeout(1000);
      }
      throw new Error(`no component frame shows ${selector} within ${timeout / 1000}s`);
    },

    // Waits for text anywhere on the page, failing early on an exception.
    async waitForText(text, { timeout = 600000, failOn = [] } = {}) {
      const started = Date.now();
      while (Date.now() - started < timeout) {
        const body = await page.locator("body").innerText().catch(() => "");
        const bad = failOn.find((f) => body.includes(f));
        if (bad) throw new Error(`"${bad}" shown while waiting for "${text}"`);
        const exc = await exceptions(page);
        if (exc.length) throw new Error(`exception while waiting for "${text}":\n${exc.join("\n")}`);
        if (body.includes(text)) return;
        await page.waitForTimeout(1000);
      }
      throw new Error(`"${text}" did not appear within ${timeout / 1000}s`);
    },

    async assertNoException(where) {
      const exc = await exceptions(page);
      if (exc.length) throw new Error(`exception on ${where || page.url()}:\n${exc.join("\n")}`);
    },

    // Frames of Streamlit custom components (Vue component, OpenMS-Insight, ...).
    componentFrames() {
      return page.frames().filter((f) => f !== page.mainFrame() && /\/component\//.test(f.url()));
    },

    async shot(name) {
      const file = path.join(out, `${String(++shots).padStart(2, "0")}-${name.replace(/[^\w.-]+/g, "_")}.png`);
      await page.screenshot({ path: file, fullPage: true });
      return file;
    },
  };
  return t;
}

// Quits the app; kills it when it does not quit, so a stuck window cannot keep
// the test (and the CI job) running until its timeout.
async function close(app) {
  const proc = app.process();
  let timer;
  const quit = app.close().then(() => true, () => true);
  const late = new Promise((resolve) => (timer = setTimeout(resolve, 60000, false)));
  const quitInTime = await Promise.race([quit, late]);
  clearTimeout(timer);
  if (!quitInTime) {
    console.error("The app did not quit within 60s; killing it.");
    // On Windows Playwright starts Electron through a shell, so kill the tree.
    if (process.platform === "win32") {
      require("child_process").spawnSync("taskkill", ["/pid", String(proc.pid), "/T", "/F"]);
    } else {
      proc.kill("SIGKILL");
    }
  }
}

async function navTargets(page) {
  // A long navigation is collapsed behind "View more".
  const more = page.locator('[data-testid="stSidebarNavViewButton"]');
  if ((await more.count()) && /more/i.test(await more.first().innerText())) {
    await more.first().click();
    await settle(page);
  }
  // Pages an app hides from the menu (display: none) are opened from
  // elsewhere, so only visible entries are targets.
  const hrefs = await page
    .locator('[data-testid="stSidebarNav"] a')
    .evaluateAll((as) => as.filter((a) => a.offsetParent !== null).map((a) => a.getAttribute("href")));
  return [...new Set(hrefs.map((h) => new URL(h, "http://x").pathname.replace(/^\//, "")))];
}

// On a first start the app window shows the license agreement before the app.
// Accepts it (with a screenshot), or returns once the app page is there.
async function acceptLicense(page, out) {
  const accept = page.locator("a.primary", { hasText: "I accept" });
  const started = Date.now();
  while (Date.now() - started < 120000) {
    if (/^http:\/\/127\.0\.0\.1:\d+\//.test(page.url())) return;
    if ((await accept.count().catch(() => 0)) > 0) {
      await page.screenshot({ path: path.join(out, "00-license-agreement.png") });
      await accept.click();
      console.log("ok: license agreement accepted");
      return;
    }
    await page.waitForTimeout(250);
  }
  throw new Error("neither the license agreement nor the app appeared within 120s");
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  fs.mkdirSync(args.out, { recursive: true });
  const { _electron } = loadPlaywright();
  const launched = Date.now();
  const app = await launch(_electron, args.exe);
  let failed = false;
  try {
    const page = await app.firstWindow();
    page.on("console", (m) => {
      if (m.type() === "error") console.log(`   [console] ${m.text()}`);
    });
    await acceptLicense(page, args.out);
    await page.waitForURL(/^http:\/\/127\.0\.0\.1:\d+\//, { timeout: 300000 });
    const baseUrl = new URL(page.url()).origin;
    console.log(`App is up at ${baseUrl}`);
    record("app window shows the app", Date.now() - launched);
    await settle(page);
    record("first page drawn", Date.now() - launched - 1500);
    const t = makeHelpers(app, page, baseUrl, args.out);

    const pages = await navTargets(page);
    console.log(`Opening ${pages.length} pages`);
    for (const target of pages) {
      await t.open(target);
      await t.shot(`page-${target || "home"}`);
      await t.assertNoException(target || "home");
      console.log(`ok: page ${target || "home"}`);
    }

    for (const scenario of args.scenarios) {
      console.log(`Scenario ${path.basename(scenario)}`);
      try {
        await require(scenario)(t);
        await t.assertNoException(path.basename(scenario));
        console.log(`ok: scenario ${path.basename(scenario)}`);
      } catch (err) {
        failed = true;
        await t.shot(`failed-${path.basename(scenario)}`).catch(() => {});
        console.error(`FAILED: scenario ${path.basename(scenario)}: ${err.stack || err}`);
      }
    }
  } finally {
    await close(app);
    writeTimings(args.out);
  }
  if (failed) throw new Error("one or more scenarios failed");
}

main().then(
  () => process.exit(0),
  (err) => {
    console.error(err.stack || err.message);
    process.exit(1);
  }
);
