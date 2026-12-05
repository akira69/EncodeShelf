import { test, expect, type Page } from "@playwright/test";

async function login(page: Page) {
  await page.goto("/");
  await page.getByLabel("Owner password").fill("fixture-only-passphrase");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Review Queue" })).toBeVisible();
}

test("owner reviews the exact version and controls both videos", async ({ page }, info) => {
  await login(page);
  const compare = page
    .locator(".job-row")
    .filter({ hasText: "Evening Reel" })
    .getByRole("button", { name: "Compare", exact: true });
  await compare.focus();
  await page.keyboard.press("Enter");
  const wipe = page.getByRole("slider", { name: "Comparison wipe" });
  await expect(wipe).toBeVisible();
  await wipe.focus();
  await page.keyboard.press("ArrowRight");
  await expect(wipe).toHaveValue("51");
  const stage = page.getByLabel("Comparison videos");
  const box = await stage.boundingBox();
  if (info.project.name === "phone" && box) {
    await page.touchscreen.tap(box.x + box.width * 0.75, box.y + box.height / 2);
    expect(Number(await wipe.inputValue())).toBeGreaterThan(65);
  }
  await expect(page.locator("video")).toHaveCount(2);
  await expect
    .poll(() =>
      page
        .locator("video")
        .evaluateAll((vs) => vs.every((v) => (v as HTMLVideoElement).readyState >= 2)),
    )
    .toBe(true);
  await page.getByRole("button", { name: "Play both videos" }).click();
  await expect
    .poll(() =>
      page
        .locator("video")
        .evaluateAll((vs) => vs.every((v) => (v as HTMLVideoElement).currentTime > 0)),
    )
    .toBe(true);
  await page.locator("video").first().dispatchEvent("waiting");
  await expect
    .poll(() =>
      page.locator("video").evaluateAll((vs) => vs.every((v) => (v as HTMLVideoElement).paused)),
    )
    .toBe(true);
  await page.locator("video").first().dispatchEvent("canplay");
  await expect
    .poll(() =>
      page.locator("video").evaluateAll((vs) => vs.every((v) => !(v as HTMLVideoElement).paused)),
    )
    .toBe(true);
  const diff = await page
    .locator("video")
    .evaluateAll((vs) =>
      Math.abs((vs[0] as HTMLVideoElement).currentTime - (vs[1] as HTMLVideoElement).currentTime),
    );
  expect(diff).toBeLessThan(0.25);
  await page.getByLabel("Preview from (seconds)").fill("1");
  await page.getByRole("button", { name: "Load segment" }).click();
  await expect(page.locator(".comparison .caption")).toContainText("00:01 – 00:02");
  await expect
    .poll(() =>
      page
        .locator("video")
        .evaluateAll(
          (vs) => vs.length === 2 && vs.every((v) => (v as HTMLVideoElement).readyState >= 2),
        ),
    )
    .toBe(true);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: info.outputPath("comparison.png"), fullPage: true });
  await page.getByRole("button", { name: "Resize comparison" }).focus();
  await page.keyboard.press("ArrowUp");
  await page.evaluate(() => {
    Element.prototype.requestFullscreen = () => Promise.reject(new Error("unsupported"));
  });
  await page.getByRole("button", { name: "Fullscreen comparison" }).click();
  await expect(page.getByRole("button", { name: "Exit fullscreen" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Replace original", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("Evening Reel");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
  await page.getByRole("button", { name: "Close comparison" }).click();
  await expect(compare).toBeFocused();
});

test("storage selections persist and owner signs out", async ({ page }) => {
  await login(page);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const preview = page.getByLabel("Preview cache", { exact: true });
  await expect(preview).toBeEnabled();
  const next = await preview.inputValue() === "staging" ? "preview" : "staging";
  await expect(page.getByRole("button", { name: "Save storage" })).toBeDisabled();
  await preview.selectOption(next);
  await expect(page.getByRole("status")).toContainText("Unsaved");
  await page.getByRole("button", { name: "Check storage" }).click();
  await expect(page.getByRole("status")).toContainText("checked");
  await page.getByRole("button", { name: "Save storage" }).click();
  await expect(page.getByRole("status")).toContainText("saved");
  await page.reload();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByLabel("Preview cache", { exact: true })).toHaveValue(next);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Owner password")).toBeVisible();
});

test("library search, episode expansion and duplicate versions name exact files", async ({
  page,
}, info) => {
  await login(page);
  await page.getByRole("button", { name: "Library", exact: true }).click();
  await page.getByLabel("Search library").fill("Evening");
  await expect(page.locator(".library-table .media-row")).toHaveCount(2);
  await page.getByLabel("Library sort").selectOption("video_bitrate");
  await page.getByRole("button", { name: "Duplicates", exact: true }).click();
  await page.getByRole("button", { name: /Expand Evening Reel/ }).click();
  await expect(page.locator(".duplicate-version")).toHaveCount(2);
  await expect(page.locator(".duplicate-version").first()).toContainText("Exact copies");
  await page.getByRole("button", { name: "All files", exact: true }).click();
  await page.getByLabel("Search library").fill("");
  await page.getByRole("button", { name: /Expand Daylight/ }).click();
  await page.getByRole("button", { name: /Expand Season 1/ }).click();
  await expect(page.locator(".media-row").filter({ hasText: "First Light" })).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: info.outputPath("library.png"), fullPage: true });
});

test("confirmed replacement completes and restores the durable result on reload", async ({
  page,
}, info) => {
  await login(page);
  const title = info.project.name === "desktop" ? "Mirror Lake" : "North Window";
  const target = page.locator(".job-row").filter({ hasText: title });
  await target.getByRole("button", { name: "Compare", exact: true }).click();
  await page.getByRole("button", { name: "Replace original", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText(title);
  await dialog.getByRole("button", { name: "Replace original", exact: true }).click();
  await expect(target).toContainText("Complete");
  await page.reload();
  await expect(page.locator(".job-row").filter({ hasText: title })).toContainText("Complete");
});

test("stale comparison reloads the reviewed pair before approving", async ({ page }) => {
  await login(page);
  const compare = page
    .locator(".job-row")
    .filter({ hasText: "Evening Reel" })
    .getByRole("button", { name: "Compare", exact: true });
  await compare.click();
  const original = page.getByLabel("Original video");
  await expect
    .poll(() => original.evaluate((v: HTMLVideoElement) => v.readyState))
    .toBeGreaterThanOrEqual(2);
  const media = await original.getAttribute("src");
  await page.route("**" + media, (route) =>
    route.fulfill({
      status: 409,
      contentType: "application/json",
      body: JSON.stringify({ detail: "Review expired" }),
    }),
  );
  let reloaded = false;
  page.on("request", (req) => {
    if (req.url().endsWith("/comparison") && req.method() === "POST") reloaded = true;
  });
  await original.evaluate((v: HTMLVideoElement) => v.dispatchEvent(new Event("error")));
  await expect.poll(() => reloaded).toBe(true);
  await page.unroute("**" + media);
});

test("a browser-compatible pair of M4V files plays directly", async ({page}) => {
  await login(page);
  await page.locator(".job-row").filter({hasText:"Browser codec pair"}).getByRole("button",{name:"Compare",exact:true}).click();
  await expect(page.locator(".comparison .caption")).toContainText("Direct playback");
  await expect.poll(() => page.locator(".comparison video").evaluateAll(
    vs => vs.length===2 && vs.every(v => (v as HTMLVideoElement).readyState>=2)
  )).toBe(true);
});

test("rendered frames match across seek, buffering and a later offset segment", async ({page}) => {
  await login(page);
  await page.locator(".job-row").filter({hasText:"Frame clock"}).getByRole("button",{name:"Compare",exact:true}).click();
  const frames = () => page.locator(".comparison video").evaluateAll((videos) =>
    videos.map((node) => {
      const video = node as HTMLVideoElement;
      if (video.readyState < 2 || video.seeking) return -1;
      const canvas = document.createElement("canvas");
      canvas.width = 8;
      canvas.height = 1;
      const ctx = canvas.getContext("2d")!;
      ctx.drawImage(video, 0, video.videoHeight / 2, video.videoWidth, 1, 0, 0, 8, 1);
      const rgb = ctx.getImageData(0,0,8,1).data;
      let value = 0;
      for (let index=0; index<8; index++) {
        // Green carries most luminance, including on the saturated test pattern.
        if (rgb[index*4+1] > 128) value += 2**index;
      }
      return value;
    }));
  await expect.poll(frames).toEqual([0,0]);
  const slider = page.getByRole("slider", {name:"Playback position"});
  await slider.focus();
  await slider.press("PageUp");
  const sought = Number(await slider.inputValue());
  expect(sought).toBeGreaterThan(0);
  const expected = Math.floor(sought * 6 + 0.001);
  await expect.poll(frames).toEqual([expected,expected]);
  await page.getByRole("button",{name:"Play both videos"}).click();
  await expect.poll(async () => {
    const [a,b] = await frames();
    return a===b && a>expected;
  }).toBe(true);
  await page.locator("video").first().dispatchEvent("waiting");
  await expect.poll(() => page.locator("video").evaluateAll(v => v.every(x => (x as HTMLVideoElement).paused))).toBe(true);
  const [paused] = await frames();
  await page.locator("video").first().dispatchEvent("canplay");
  await expect.poll(async () => {
    const [a,b] = await frames();
    return a===b && a>paused;
  }).toBe(true);
  await page.getByLabel("Preview from (seconds)").fill("22");
  await page.getByRole("button",{name:"Load segment"}).click();
  await expect.poll(frames).toEqual([132,132]);
  await expect(page.locator(".comparison .caption")).toContainText("00:22 – 00:30");
});

test("disconnected preview mount is named beside its selection", async ({ page }) => {
  await login(page);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const response = await page.request.get("/api/storage");
  const location = (await response.json()).locations.find(
    (l: { id: string }) => l.id === "preview",
  );
  const preview = page.getByLabel("Preview cache", { exact: true });
  await preview.selectOption("preview");
  const fs = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join, resolve } = await import("node:path");
  expect(resolve(location.path)).toMatch(
    new RegExp("^" + tmpdir() + "/encodeshelf-browser-[^/]+/preview$"),
  );
  const marker = join(location.path, location.mount_marker);
  await fs.rename(marker, marker + ".offline");
  try {
    await page.getByRole("button", { name: "Check storage" }).click();
    await expect(preview.locator("option:checked")).toContainText(/missing|no such|unavailable/i);
    await expect(preview.locator("..")).toContainText(/missing|no such|unavailable/i);
  } finally {
    await fs.rename(marker + ".offline", marker);
  }
});

test("automatic opening stays in the library when a review becomes ready", async ({ page }) => {
  let first = true;
  await page.route("**/api/jobs", async (route) => {
    if (first && route.request().method() === "GET") {
      first = false;
      await route.fulfill({ json: { items: [], total: 0 } });
    } else await route.continue();
  });
  await page.goto("/");
  await page.getByLabel("Owner password").fill("fixture-only-passphrase");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Library", exact: true })).toBeVisible();
  await expect(page.locator("nav .count")).toBeVisible({ timeout: 8000 });
  await expect(page.getByRole("heading", { name: "Library", exact: true })).toBeVisible();
});

test("preflight names the exact source and displays its hardlink warning before enqueue", async ({
  page,
}) => {
  await login(page);
  await page.getByRole("button", { name: "Library", exact: true }).click();
  const row = page
    .locator(".media-row")
    .filter({ hasText: "Evening Reel" })
    .filter({ hasText: "archive" });
  await row.getByRole("button", { name: "Convert", exact: true }).click();
  await expect(row.locator(".preflight")).toContainText("/archive/Evening Reel.mkv");
  await expect(row.locator(".preflight")).toContainText(/hardlinks/i);
  await row.getByRole("button", { name: "Queue conversion" }).click();
  await expect(row.getByRole("button", { name: "Queued", exact: true })).toBeDisabled();
  await page.getByRole("button", { name: "Review Queue", exact: true }).click();
  await expect(page.locator(".job-row").filter({ hasText: "archive" })).toContainText(
    "Waiting for space",
  );
});

test("playback presets explain target limits and recheck the exact source", async ({ page }) => {
  await login(page);
  await page.getByRole("button", { name: "Library", exact: true }).click();
  const row = page.locator(".media-row").filter({ hasText: "Browser codec pair" });
  await row.getByRole("button", { name: "Convert", exact: true }).click();
  const picker = row.getByLabel("Playback preset");
  await expect(picker.locator("option")).toHaveCount(8);
  await picker.selectOption("plex-hd");
  await expect(row.locator(".preset-details")).toContainText("H.264 L4.0");
  await expect(row.locator(".preset-details")).toContainText("8 Mbps video cap");
  const queue = row.getByRole("button", { name: "Queue conversion" });
  await expect(queue).toBeEnabled();
  const audio = row.getByRole("combobox", { name: "Audio tracks", exact: true });
  await expect(audio).toHaveValue("all");
  await audio.selectOption("english");
  await expect(row.locator(".preflight")).toContainText("No audio track is tagged English");
  await expect(queue).toBeDisabled();
  await audio.selectOption("all");
  await expect(queue).toBeEnabled();
  await picker.selectOption("compact");
  await expect(row.locator(".preset-details")).toContainText("CPU CRF 26");
  await expect(queue).toBeEnabled();
  await row.getByRole("button", { name: "Cancel" }).click();
  const archive = page.locator(".media-row").filter({ hasText: "Evening Reel" }).filter({ hasText: "archive" });
  await archive.getByRole("button", { name: "Convert", exact: true }).click();
  await archive.getByLabel("Playback preset").selectOption("plex-hd");
  await expect(archive.locator(".preflight")).toContainText("MP4 cannot preserve");
  await expect(archive.getByRole("button", { name: "Queue conversion" })).toBeDisabled();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("checkboxes name the languages and individual streams being removed", async ({ page }) => {
  await login(page);
  await page.getByRole("button", { name: "Library", exact: true }).click();
  const row = page.locator(".media-row").filter({ hasText: "Language study" });
  await row.getByRole("button", { name: "Convert", exact: true }).click();
  const spanish = row.getByRole("checkbox", { name: /Spanish/ });
  const commentary = row.getByRole("checkbox", { name: /English.*Director commentary/ });
  await expect(spanish).toBeChecked();
  await expect(commentary).toBeChecked();
  await row.getByRole("combobox", { name: "Audio tracks" }).selectOption("english");
  const impact = row.locator(".audio-impact");
  await expect(impact).toContainText("Audio to remove (2)");
  await expect(impact).toContainText("Spanish");
  await expect(impact).toContainText("Untagged audio");
  await spanish.check();
  await commentary.uncheck();
  await expect(impact).toContainText("Director commentary");
  await expect(impact).not.toContainText("Spanish");
  await expect(row.getByRole("button", { name: "Queue conversion" })).toBeEnabled();
});

test("appearance follows the system and remembers an explicit choice across screens and sign-in", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await login(page);
  const root = page.locator("html");
  const appearance = page.getByRole("group", { name: "Appearance" });
  await expect(appearance.getByRole("radio", { name: "System" })).toBeChecked();
  const dark = await root.evaluate(el => getComputedStyle(el).backgroundColor);
  await page.emulateMedia({ colorScheme: "light" });
  const light = await root.evaluate(el => getComputedStyle(el).backgroundColor);
  expect(light).not.toEqual(dark);
  await appearance.getByText("Dark", { exact: true }).locator("..").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Storage locations" })).toBeVisible();
  await page.reload();
  await expect(appearance.getByRole("radio", { name: "Dark" })).toBeChecked();
  expect(await root.evaluate(el => getComputedStyle(el).backgroundColor)).toEqual(dark);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Owner password")).toBeVisible();
  await expect(appearance.getByRole("radio", { name: "Dark" })).toBeChecked();
  await appearance.getByRole("radio", { name: "Dark" }).focus();
  await page.keyboard.press("ArrowLeft");
  await expect(appearance.getByRole("radio", { name: "Light" })).toBeChecked();
  expect(await root.evaluate(el => getComputedStyle(el).backgroundColor)).toEqual(light);
});

test("accent swatches apply across themes and persist across tabs and reload", async ({ page, context }) => {
  await login(page);
  const settings = page.getByRole("button", { name: "Settings", exact: true });
  await settings.click();
  const picker = page.getByRole("group", { name: "Accent color" });
  const radios = picker.getByRole("radio");
  await expect(radios).toHaveCount(12);
  await expect(picker.getByRole("radio", { name: "Purple" })).toBeChecked();
  const headingIcon = page.locator(".panel-heading svg").first();
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    const colors = new Set<string>();
    for (const radio of await radios.all()) {
      await radio.check();
      colors.add(await headingIcon.evaluate(el => getComputedStyle(el).color));
    }
    expect(colors.size).toBe(12);
  }
  const teal = picker.getByRole("radio", { name: "Teal" });
  await teal.check();
  const other = await context.newPage();
  await other.goto("/");
  await expect(other.locator("html")).toHaveAttribute("data-accent", "Teal");
  await teal.focus();
  await page.keyboard.press("ArrowRight");
  await expect(other.locator("html")).toHaveAttribute("data-accent", "Emerald");
  await page.reload();
  await settings.click();
  await expect(picker.getByRole("radio", { name: "Emerald" })).toBeChecked();
  await other.close();
});
