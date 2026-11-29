# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: pool-workflow.spec.ts >> API réelle : composeur partagé, réponse automatique, qualification et rendez-vous
- Location: tests/pool-workflow.spec.ts:3:1

# Error details

```
Error: expect(locator).toContainText(expected) failed

Locator: getByLabel('Composeur partagé', { exact: true }).getByRole('status')
Expected substring: "1 appel en préparation ou en sonnerie"
Received string:    "Vérification de l’activité du composeur en cours…"
Timeout: 5000ms

Call log:
  - Expect "toContainText" getByLabel('Composeur partagé', { exact: true }).getByRole('status') with timeout 5000ms
  - waiting for getByLabel('Composeur partagé', { exact: true }).getByRole('status')
    14 × locator resolved to <p role="status" class="automatic-description">Vérification de l’activité du composeur en cours…</p>
       - unexpected value "Vérification de l’activité du composeur en cours…"

```

```yaml
- status: Vérification de l’activité du composeur en cours…
```

# Test source

```ts
  47  |         new URL(route.request().url()).hostname,
  48  |       )
  49  |     ) {
  50  |       external.push("http");
  51  |       return route.abort();
  52  |     }
  53  |     return route.continue();
  54  |   });
  55  |   await page.routeWebSocket("**", (socket) => {
  56  |     external.push("ws");
  57  |     socket.close();
  58  |   });
  59  |   // Only carrier media/signalling is substituted. Business/auth/CRM endpoints
  60  |   // and their PostgreSQL writes are real, including the automatic acceptance.
  61  |   await page.route("**/assets/twilio-*.js", (route) =>
  62  |     route.fulfill({
  63  |       contentType: "text/javascript",
  64  |       body: `
  65  |     window.poolProof={devices:0,accepted:0};
  66  |     export class Device {
  67  |       state='unregistered'; handlers=new Map();audio={incoming:()=>{},setInputDevice:async()=>{},unsetInputDevice:async()=>{}};
  68  |       constructor(){window.poolProof.devices++;window.poolDevice=this;}
  69  |       on(event,fn){this.handlers.set(event,fn);}
  70  |       async register(){this.state='registered';this.handlers.get('registered')?.();}
  71  |       updateToken(){} destroy(){}
  72  |     }
  73  |     window.poolRing=(offer)=>{const events=new Map();window.poolDevice.handlers.get('incoming')({
  74  |       customParameters:new Map([['Offer',offer]]),on:(name,fn)=>events.set(name,fn),
  75  |       accept:()=>{window.poolProof.accepted++;events.get('accept')?.();},reject:()=>{},disconnect:()=>events.get('disconnect')?.()
  76  |     });};
  77  |   `,
  78  |     }),
  79  |   );
  80  |   await page.addInitScript(() => {
  81  |     navigator.mediaDevices.getUserMedia = async () =>
  82  |       ({ getTracks: () => [{ stop() {} }] }) as unknown as MediaStream;
  83  |   });
  84  |   async function control(path: string) {
  85  |     const result = await page.request.post(`/api/__qa/pool/${path}`, {
  86  |       headers,
  87  |     });
  88  |     expect(result.status()).toBe(200);
  89  |     return result.json();
  90  |   }
  91  |   async function state() {
  92  |     const result = await page.request.get("/api/__qa/pool/state", { headers });
  93  |     expect(result.status()).toBe(200);
  94  |     return result.json();
  95  |   }
  96  |   await page.goto("/poste-appel");
  97  |   await page
  98  |     .getByRole("button", {
  99  |       name: "Partagé · appels en arrière-plan",
  100 |       exact: true,
  101 |     })
  102 |     .click();
  103 |   // PoolDialer uses a labelled group in the actual page, independently of the
  104 |   // existing individual campaign selector which remains mounted but hidden.
  105 |   const shared = page.getByLabel("Composeur partagé", { exact: true });
  106 |   await expect(
  107 |     shared.getByRole("heading", { name: "Composeur partagé" }),
  108 |   ).toBeVisible();
  109 |   await shared
  110 |     .getByRole("combobox", { name: "Campagne d’appel" })
  111 |     .selectOption(fixture.campaign);
  112 |   await expect(shared.getByRole("status")).toContainText(
  113 |     "Appels partagés arrêtés",
  114 |   );
  115 |   // A failed control-plane request must be visible and leave the start action
  116 |   // usable. The next attempt uses the actual API and PostgreSQL again.
  117 |   await page.route(
  118 |     "**/api/telephony/pool/control",
  119 |     (route) =>
  120 |       route.fulfill({
  121 |         status: 503,
  122 |         contentType: "application/json",
  123 |         body: JSON.stringify({
  124 |           detail: "Démarrage indisponible — essai de panne QA",
  125 |         }),
  126 |       }),
  127 |     { times: 1 },
  128 |   );
  129 |   await shared
  130 |     .getByRole("button", { name: "Démarrer les appels partagés", exact: true })
  131 |     .click();
  132 |   await expect(shared.getByRole("alert")).toContainText(
  133 |     "Démarrage indisponible",
  134 |   );
  135 |   await expect.poll(async () => (await state()).mode).toBe(null);
  136 |   await expect(
  137 |     shared.getByRole("button", {
  138 |       name: "Démarrer les appels partagés",
  139 |       exact: true,
  140 |     }),
  141 |   ).toBeEnabled();
  142 |   await shared
  143 |     .getByRole("button", { name: "Démarrer les appels partagés", exact: true })
  144 |     .click();
  145 |   await expect.poll(async () => (await state()).mode).toBe("ready");
  146 |   await control("pending");
> 147 |   await expect(shared.getByRole("status")).toContainText(
      |                                            ^ Error: expect(locator).toContainText(expected) failed
  148 |     "1 appel en préparation ou en sonnerie",
  149 |   );
  150 |   const call = (await control("next")) as {
  151 |     id: string;
  152 |     number: string;
  153 |     contact: string;
  154 |   };
  155 |   await page.evaluate(
  156 |     (offer) =>
  157 |       (window as unknown as { poolRing: (id: string) => void }).poolRing(offer),
  158 |     call.id,
  159 |   );
  160 |   await expect
  161 |     .poll(() =>
  162 |       page.evaluate(
  163 |         () =>
  164 |           (window as unknown as { poolProof: { accepted: number } }).poolProof
  165 |             .accepted,
  166 |       ),
  167 |     )
  168 |     .toBe(1);
  169 |   await control(`${call.id}/connect`);
  170 |   await expect(
  171 |     page.getByRole("button", {
  172 |       name: "Fiche client / Prendre rendez-vous",
  173 |       exact: true,
  174 |     }),
  175 |   ).toBeVisible();
  176 |   await page
  177 |     .getByRole("button", {
  178 |       name: "Fiche client / Prendre rendez-vous",
  179 |       exact: true,
  180 |     })
  181 |     .click();
  182 |   const dialog = page.getByRole("dialog");
  183 |   await dialog
  184 |     .getByRole("textbox", { name: /Hydro/ })
  185 |     .fill("190 $ par mois — essai QA");
  186 |   const saved = page.waitForResponse(
  187 |     (r) => r.url().endsWith("/qualification") && r.request().method() === "PUT",
  188 |   );
  189 |   await dialog
  190 |     .getByRole("button", { name: "Enregistrer la qualification", exact: true })
  191 |     .click();
  192 |   expect((await saved).status()).toBe(200);
  193 |   await dialog
  194 |     .getByRole("button", { name: "Prendre rendez-vous", exact: true })
  195 |     .click();
  196 |   const day = new Date(Date.now() + 2 * 86400000).toISOString().slice(0, 10);
  197 |   await dialog
  198 |     .getByLabel("Date et heure du rendez-vous", { exact: true })
  199 |     .fill(`${day}T14:00`);
  200 |   await dialog
  201 |     .getByRole("button", { name: "Confirmer le rendez-vous", exact: true })
  202 |     .click();
  203 |   await expect.poll(async () => (await state()).appointments.length).toBe(1);
  204 |   await page.keyboard.press("Escape");
  205 |   await expect(dialog).toHaveCount(0);
  206 |   await page.getByRole("button", { name: "Raccrocher", exact: true }).click();
  207 |   await control(`${call.id}/finish`);
  208 |   await expect
  209 |     .poll(async () => (await state()).calls[0].state)
  210 |     .toBe("finished");
  211 |   await page.getByRole("button", { name: "Attendre", exact: true }).click();
  212 |   await expect.poll(async () => (await state()).mode).toBe("paused");
  213 |   const proof = await state();
  214 |   expect(proof.appointments[0].created_by).toBe(fixture.actor);
  215 |   expect(proof.appointments[0].contact_id).toBe(call.contact);
  216 |   expect(
  217 |     proof.stages.find(
  218 |       (s: { contact_id: string }) => s.contact_id === call.contact,
  219 |     ).kind,
  220 |   ).toBe("appointment");
  221 |   await page.reload();
  222 |   await page
  223 |     .getByRole("button", {
  224 |       name: "Partagé · appels en arrière-plan",
  225 |       exact: true,
  226 |     })
  227 |     .click();
  228 |   const restored = page.getByLabel("Composeur partagé", { exact: true });
  229 |   await expect(
  230 |     restored.getByRole("combobox", { name: "Campagne d’appel", exact: true }),
  231 |   ).toHaveValue(fixture.campaign);
  232 |   await expect(
  233 |     restored.getByRole("button", {
  234 |       name: "Démarrer les appels partagés",
  235 |       exact: true,
  236 |     }),
  237 |   ).toBeEnabled();
  238 |   await restored
  239 |     .getByRole("button", { name: "Démarrer les appels partagés", exact: true })
  240 |     .click();
  241 |   await expect.poll(async () => (await state()).mode).toBe("ready");
  242 |   await page.getByRole("button", { name: "Attendre", exact: true }).click();
  243 |   await expect.poll(async () => (await state()).mode).toBe("paused");
  244 |   expect(exceptions).toEqual([]);
  245 |   expect(external).toEqual([]);
  246 |   await page.screenshot({
  247 |     path: "../qa-reports/evidence/pool-adaptive-booking.png",
```