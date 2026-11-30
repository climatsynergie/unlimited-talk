import { test, expect } from "./qa-observer";

test("API réelle : composeur partagé, réponse automatique, qualification et rendez-vous", async ({
  page,
  context,
  baseURL,
}) => {
  test.skip(
    process.env.QA_REAL_POOL_WORKFLOW !== "1",
    "Requires the isolated pool fixture.",
  );
  const headers = { "X-QA-Control": process.env.QA_FIXTURE_TOKEN! };
  const response = await page.request.post("/api/__qa/pool/bootstrap", {
    headers,
  });
  expect(response.status()).toBe(200);
  const fixture = (await response.json()) as {
    token: string;
    csrf: string;
    actor: string;
    campaign: string;
  };
  await context.addCookies([
    {
      name: "__Host-ut_session",
      value: fixture.token,
      url: baseURL!,
      httpOnly: true,
      secure: true,
      sameSite: "Strict",
    },
    {
      name: "__Host-ut_csrf",
      value: fixture.csrf,
      url: baseURL!,
      httpOnly: false,
      secure: true,
      sameSite: "Strict",
    },
  ]);
  const external: string[] = [];
  const exceptions: string[] = [];
  page.on("pageerror", (error) => exceptions.push(error.name));
  await page.route("**/*", (route) => {
    if (
      !["localhost", "127.0.0.1"].includes(
        new URL(route.request().url()).hostname,
      )
    ) {
      external.push("http");
      return route.abort();
    }
    return route.continue();
  });
  await page.routeWebSocket("**", (socket) => {
    external.push("ws");
    socket.close();
  });
  // Only carrier media/signalling is substituted. Business/auth/CRM endpoints
  // and their PostgreSQL writes are real, including the automatic acceptance.
  await page.route("**/assets/twilio-*.js", (route) =>
    route.fulfill({
      contentType: "text/javascript",
      body: `
    window.poolProof={devices:0,accepted:0};
    export class Device {
      state='unregistered'; handlers=new Map();audio={incoming:()=>{},setInputDevice:async()=>{},unsetInputDevice:async()=>{}};
      constructor(){window.poolProof.devices++;window.poolDevice=this;}
      on(event,fn){this.handlers.set(event,fn);}
      async register(){this.state='registered';this.handlers.get('registered')?.();}
      updateToken(){} destroy(){}
    }
    window.poolRing=(offer)=>{const events=new Map();window.poolDevice.handlers.get('incoming')({
      customParameters:new Map([['Offer',offer]]),on:(name,fn)=>events.set(name,fn),
      accept:()=>{window.poolProof.accepted++;events.get('accept')?.();},reject:()=>{},disconnect:()=>events.get('disconnect')?.()
    });};
  `,
    }),
  );
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () =>
      ({ getTracks: () => [{ stop() {} }] }) as unknown as MediaStream;
  });
  async function control(path: string) {
    const result = await page.request.post(`/api/__qa/pool/${path}`, {
      headers,
    });
    expect(result.status()).toBe(200);
    return result.json();
  }
  async function state() {
    const result = await page.request.get("/api/__qa/pool/state", { headers });
    expect(result.status()).toBe(200);
    return result.json();
  }
  await page.goto("/poste-appel");
  await expect(
    page.getByRole("button", { name: "Automatique", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.getByRole("button", { name: "Classique", exact: true }),
  ).toBeVisible();
  // PoolDialer uses a labelled group in the actual page, independently of the
  // existing individual campaign selector which remains mounted but hidden.
  const shared = page.getByRole("group", {
    name: "Appels automatiques",
    exact: true,
  });
  await expect(
    shared.getByRole("heading", { name: "Appels automatiques" }),
  ).toBeVisible();
  await shared
    .getByRole("combobox", { name: "Campagne d’appel" })
    .selectOption(fixture.campaign);
  await expect(shared.getByRole("status")).toContainText("Prêt à démarrer");
  await page.screenshot({
    path: `../qa-reports/evidence/${process.env.QA_SCREENSHOT_PREFIX ?? "workstation-default"}-stopped.png`,
    fullPage: true,
  });
  // A failed control-plane request must be visible and leave the start action
  // usable. The next attempt uses the actual API and PostgreSQL again.
  await page.route(
    "**/api/telephony/pool/control",
    (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          detail: "Démarrage indisponible — essai de panne QA",
        }),
      }),
    { times: 1 },
  );
  await shared.getByRole("button", { name: "Démarrer", exact: true }).click();
  await expect(shared.getByRole("alert")).toContainText(
    "Démarrage indisponible",
  );
  await expect.poll(async () => (await state()).mode).toBe(null);
  await expect(
    shared.getByRole("button", {
      name: "Démarrer",
      exact: true,
    }),
  ).toBeEnabled();
  await shared.getByRole("button", { name: "Démarrer", exact: true }).click();
  await expect.poll(async () => (await state()).mode).toBe("ready");
  await control("pending");
  await expect(shared.getByRole("status")).toContainText(
    "Recherche du prochain contact",
    { timeout: 12000 },
  );
  const pending = await state();
  expect(
    pending.calls.filter((c: { state: string }) => c.state !== "finished"),
  ).toHaveLength(2);
  await expect(shared).not.toContainText("détection");
  await expect(shared).not.toContainText("arrière-plan");
  const call = (await control("next")) as {
    id: string;
    number: string;
    contact: string;
  };
  await page.evaluate(
    (offer) =>
      (window as unknown as { poolRing: (id: string) => void }).poolRing(offer),
    call.id,
  );
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as unknown as { poolProof: { accepted: number } }).poolProof
            .accepted,
      ),
    )
    .toBe(1);
  await control(`${call.id}/connect`);
  await expect(
    page.getByRole("button", {
      name: "Fiche client / Prendre rendez-vous",
      exact: true,
    }),
  ).toBeVisible();
  await page
    .getByRole("button", {
      name: "Fiche client / Prendre rendez-vous",
      exact: true,
    })
    .click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByRole("textbox", { name: /Hydro/ })
    .fill("190 $ par mois — essai QA");
  const saved = page.waitForResponse(
    (r) => r.url().endsWith("/qualification") && r.request().method() === "PUT",
  );
  await dialog
    .getByRole("button", { name: "Enregistrer la qualification", exact: true })
    .click();
  expect((await saved).status()).toBe(200);
  await dialog
    .getByRole("button", { name: "Prendre rendez-vous", exact: true })
    .click();
  const day = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 10);
  await dialog
    .getByLabel("Date et heure du rendez-vous", { exact: true })
    .fill(`${day}T14:00`);
  await dialog
    .getByRole("button", { name: "Confirmer le rendez-vous", exact: true })
    .click();
  await expect.poll(async () => (await state()).appointments.length).toBe(1);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await page.getByRole("button", { name: "Raccrocher", exact: true }).click();
  await control(`${call.id}/finish`);
  await expect
    .poll(async () => (await state()).calls[0].state)
    .toBe("finished");
  await page
    .getByRole("complementary", {
      name: "État des appels automatiques",
      exact: true,
    })
    .getByRole("button", { name: "Attendre", exact: true })
    .click();
  await expect.poll(async () => (await state()).mode).toBe("paused");
  const proof = await state();
  expect(proof.appointments[0].created_by).toBe(fixture.actor);
  expect(proof.appointments[0].contact_id).toBe(call.contact);
  expect(
    proof.stages.find(
      (s: { contact_id: string }) => s.contact_id === call.contact,
    ).kind,
  ).toBe("appointment");
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Automatique", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  const restored = page.getByRole("group", {
    name: "Appels automatiques",
    exact: true,
  });
  await expect(
    restored.getByRole("combobox", { name: "Campagne d’appel", exact: true }),
  ).toHaveValue(fixture.campaign);
  await expect(
    restored.getByRole("button", {
      name: "Reprendre",
      exact: true,
    }),
  ).toBeEnabled();
  const previousCount = (await state()).calls.length;
  await page.getByRole("button", { name: "Classique", exact: true }).focus();
  await page.keyboard.press("Space");
  await expect(
    page.getByRole("heading", { name: "Composeur automatique", exact: true }),
  ).toBeVisible();
  expect((await state()).calls.length).toBe(previousCount);
  await page.getByRole("button", { name: "Automatique", exact: true }).click();
  await expect(restored).toBeVisible();
  expect((await state()).mode).toBe("paused");
  await restored
    .getByRole("button", { name: "Reprendre", exact: true })
    .click();
  await expect.poll(async () => (await state()).mode).toBe("ready");
  await page
    .getByRole("complementary", {
      name: "État des appels automatiques",
      exact: true,
    })
    .getByRole("button", { name: "Attendre", exact: true })
    .click();
  await expect.poll(async () => (await state()).mode).toBe("paused");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(
    restored.getByRole("button", { name: "Reprendre", exact: true }),
  ).toBeVisible();
  expect(
    await restored.evaluate(
      (element) => element.scrollWidth <= element.clientWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: `../qa-reports/evidence/${process.env.QA_SCREENSHOT_PREFIX ?? "workstation-default"}-mobile.png`,
    fullPage: true,
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  expect(exceptions).toEqual([]);
  expect(external).toEqual([]);
  await page.screenshot({
    path: `../qa-reports/evidence/${process.env.QA_SCREENSHOT_PREFIX ?? "workstation-default"}-booking.png`,
    fullPage: true,
  });
});
