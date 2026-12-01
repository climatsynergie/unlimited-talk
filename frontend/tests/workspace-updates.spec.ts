import { test, expect } from "@playwright/test";
import type { BrowserContext } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

test("équipe : conversations partagées, recherche complète et RDV du jour", async ({
  page,
  context,
  browser,
  baseURL,
}) => {
  test.skip(
    process.env.QA_WORKSPACE_BROWSER !== "1",
    "Requires the isolated HTTP/PostgreSQL workspace fixture.",
  );
  const response = await page.request.post("/api/__qa/workspace/bootstrap", {
    headers: { "X-QA-Control": process.env.QA_FIXTURE_TOKEN! },
  });
  expect(response.status()).toBe(200);
  const fixture = await response.json();
  const prefix = process.env.QA_SCREENSHOT_PREFIX || "workspace";
  const errors: string[] = [],
    external: string[] = [];
  async function identity(
    target: BrowserContext,
    value: { token: string; csrf: string },
  ) {
    await target.addCookies([
      {
        name: "__Host-ut_session",
        value: value.token,
        url: baseURL!,
        secure: true,
        httpOnly: true,
        sameSite: "Strict",
      },
      {
        name: "__Host-ut_csrf",
        value: value.csrf,
        url: baseURL!,
        secure: true,
        httpOnly: false,
        sameSite: "Strict",
      },
    ]);
    await target.route("**/*", (route) => {
      if (
        !["localhost", "127.0.0.1"].includes(
          new URL(route.request().url()).hostname,
        )
      ) {
        external.push(route.request().url());
        return route.abort();
      }
      return route.continue();
    });
  }
  await identity(context, fixture.agent);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/conversations");
  const list = page.getByLabel("Liste des appels", { exact: true });
  await expect(list.getByRole("button")).toHaveCount(2);
  await expect(list).toContainText("Agent témoin");
  await expect(
    page.getByRole("combobox", { name: "Agent", exact: true }),
  ).toBeVisible();
  await page.getByRole("combobox", { name: "Agent", exact: true }).focus();
  await expect(
    page.getByRole("option", { name: "Agent témoin", exact: true }),
  ).toHaveCount(1);
  await list.getByRole("button").nth(1).click();
  const audio = page.getByLabel("Lire l’enregistrement de cet appel");
  await expect(audio).toHaveAttribute(
    "src",
    `/api/telephony/recordings/${fixture.recording}/audio`,
  );
  const privateAudio = await page.request.get(
    `/api/telephony/recordings/${fixture.recording}/audio`,
    { headers: { Range: "bytes=0-43" } },
  );
  expect(privateAudio.status()).toBe(206);
  expect((await privateAudio.body()).subarray(0, 4).toString()).toBe("RIFF");
  await page.screenshot({
    path: `../qa-reports/evidence/${prefix}-conversations.png`,
    fullPage: true,
  });
  await page.getByRole("button", { name: "Appels reçus", exact: true }).click();
  await expect(
    page.getByRole("region", { name: "Conversations entrantes de l’équipe" }),
  ).toContainText("Réception équipe QA");
  await page.goto("/campagnes");
  await page.getByRole("button", { name: /Runtime pool/ }).click();
  await page
    .getByRole("searchbox", {
      name: "Rechercher un contact dans cette campagne",
    })
    .fill("Recherche équipe 25");
  await page.getByRole("button", { name: "Rechercher", exact: true }).click();
  await expect(page.getByText(/1 contact\(s\) trouvé\(s\)/)).toBeVisible();
  const pipeline = page.getByLabel("Pipeline de la campagne", { exact: true });
  await expect(
    pipeline.getByRole("button", { name: /Recherche équipe 25/ }),
  ).toBeVisible();
  await expect(pipeline).not.toContainText("Recherche équipe 00");
  await page.screenshot({
    path: `../qa-reports/evidence/${prefix}-campaign-search.png`,
    fullPage: true,
  });
  await page.getByRole("button", { name: "Effacer la recherche" }).click();
  await expect(
    page.getByRole("searchbox", {
      name: "Rechercher un contact dans cette campagne",
    }),
  ).toHaveValue("");
  const adminContext = await browser.newContext({
    baseURL,
    ignoreHTTPSErrors: true,
  });
  await identity(adminContext, fixture.admin);
  const admin = await adminContext.newPage();
  admin.on("pageerror", (error) => errors.push(error.message));
  await admin.goto("/admin/tableau-de-bord");
  const bookings = admin.getByRole("region", {
    name: "Rendez-vous pris dans la journée",
  });
  await expect(bookings).toContainText("Cliente témoin");
  await expect(bookings).toContainText("Agent lecteur");
  await expect(bookings).toContainText("12 rue des Pins");
  const link = bookings.getByRole("link", { name: /Écouter l’enregistrement/ });
  await expect(link).toHaveAttribute(
    "href",
    `/api/telephony/recordings/${fixture.recording}/audio`,
  );
  const download = await admin.request.get((await link.getAttribute("href"))!);
  expect(download.status()).toBe(200);
  expect((await download.body()).subarray(0, 4).toString()).toBe("RIFF");
  await admin.screenshot({
    path: `../qa-reports/evidence/${prefix}-daily-bookings.png`,
    fullPage: true,
  });
  await bookings.getByRole("button", { name: "Voir la fiche du RDV" }).click();
  await expect(admin.getByRole("dialog")).toContainText("+14165559000");
  await admin
    .getByRole("dialog")
    .getByRole("button", { name: "Fermer la fenêtre", exact: true })
    .click();
  await admin.setViewportSize({ width: 390, height: 844 });
  await expect(bookings).toBeVisible();
  expect(
    await admin.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await admin.screenshot({
    path: `../qa-reports/evidence/${prefix}-daily-bookings-mobile.png`,
    fullPage: true,
  });
  expect(
    (await new AxeBuilder({ page: admin }).include(".daily-bookings").analyze())
      .violations,
  ).toEqual([]);
  expect(errors).toEqual([]);
  expect(external).toEqual([]);
  await adminContext.close();
});
