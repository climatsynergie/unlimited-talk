import {
  createContext,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  useSyncExternalStore,
} from "react";
import type { ReactNode } from "react";
import { api } from "./api";
import { PhoneController } from "./phone-controller";
import type {
  Intent,
  Session,
  MediaDevice,
  AutomaticTransport,
} from "./phone-controller";
import { IncomingController } from "./incoming-controller";
import type { IncomingSession, IncomingOffer } from "./incoming-controller";
import { createIncomingDevice } from "./incoming-device";
import { createPhoneDevice } from "./phone-device";
import { Field, Notice } from "./ui";

const IncomingContext = createContext<IncomingController | null>(null);
const Context = createContext<PhoneController | null>(null);
export function makePhoneController(
  factory: (token: string) => Promise<MediaDevice> = createPhoneDevice,
) {
  return new PhoneController(
    {
      voicemail: (id, signal) =>
        api(`/telephony/test/intents/${id}/voicemail`, {
          method: "POST",
          body: {},
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
      session: (signal) =>
        api<Session>("/telephony/test/session", {
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
      reserve: (id, signal, destination, campaignId) =>
        api<{ intent: Intent; token: string }>("/telephony/test/intents", {
          method: "POST",
          body: {
            id,
            destination,
            ...(campaignId ? { campaign_id: campaignId } : {}),
          },
          signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
        }),
      cancel: (id, signal) =>
        api<Intent>(`/telephony/test/intents/${id}/cancel`, {
          method: "POST",
          body: {},
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
      history: (id, signal) =>
        api<{ intent: Intent }>(`/telephony/test/intents/${id}`, {
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
    },
    factory,
    {
      session: (signal) => api("/telephony/dialer/session", { signal }),
      control: (body, signal) =>
        api("/telephony/dialer/control", { method: "POST", body, signal }),
      heartbeat: (body, signal) =>
        api("/telephony/dialer/heartbeat", {
          method: "POST",
          body,
          signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
        }),
      next: (body, signal) =>
        api("/telephony/dialer/next", {
          method: "POST",
          body,
          signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
        }),
    } satisfies AutomaticTransport,
  );
}
function makeIncomingController(outgoing: PhoneController) {
  const timed = (signal: AbortSignal) =>
    AbortSignal.any([signal, AbortSignal.timeout(10000)]);
  return new IncomingController(
    {
      session: (signal) =>
        api<IncomingSession>("/inbound/reception", { signal: timed(signal) }),
      register: (browser_id, signal) =>
        api("/inbound/reception/register", {
          method: "POST",
          body: { browser_id },
          signal: timed(signal),
        }),
      heartbeat: (id, available, media_ready, signal) =>
        api(`/inbound/reception/${id}`, {
          method: "PATCH",
          body: { available, media_ready },
          signal: timed(signal),
        }),
      token: (id, signal) =>
        api(`/inbound/reception/${id}/token`, {
          method: "POST",
          body: {},
          signal: timed(signal),
        }),
      offer: (id, signal) =>
        api<IncomingOffer>(`/inbound/reception/offers/${id}`, {
          signal: timed(signal),
        }),
      choose: (id, registration_id, accept, signal) =>
        api(`/inbound/reception/offers/${id}`, {
          method: "POST",
          body: { registration_id, accept },
          signal: timed(signal),
        }),
      leave: (id) =>
        api(`/inbound/reception/${id}`, {
          method: "PATCH",
          body: { available: false, media_ready: false },
          keepalive: true,
        }),
    },
    createIncomingDevice,
    {
      onBusy: (value) => outgoing.setInboundBusy(value),
      input: () => outgoing.state.inputDevice,
      outgoingMedia: () =>
        outgoing.state.local &&
        [
          "connecting",
          "ringing",
          "connected",
          "reconnecting",
          "ending",
        ].includes(outgoing.state.phase),
      probe: async () => {
        if (outgoing.state.phase !== "idle")
          throw new Error(
            "Terminez l’appel en cours avant d’ouvrir la réception.",
          );
        const input = outgoing.state.inputDevice;
        const stream = await navigator.mediaDevices.getUserMedia({
          audio: input ? { deviceId: { exact: input } } : true,
        });
        for (const track of stream.getTracks()) track.stop();
      },
    },
  );
}
export function useIncomingPhoneController() {
  const controller = useContext(IncomingContext);
  if (!controller) throw new Error("Réception indisponible");
  return controller;
}
export function useIncomingPhone() {
  const controller = useIncomingPhoneController();
  const state = useSyncExternalStore(controller.subscribe, controller.snapshot);
  return { controller, state };
}
export function PhoneProvider({
  children,
  create = makePhoneController,
  sessionRevision = 0,
}: {
  children: ReactNode;
  create?: () => PhoneController;
  sessionRevision?: number;
}) {
  const [createController] = useState(() => create);
  // Password changes rotate the server session even when the user is unchanged.
  // Replace session-bound media without remounting the account confirmation.
  const controller = useMemo(createController, [
    createController,
    sessionRevision,
  ]);
  const incoming = useMemo(
    () => makeIncomingController(controller),
    [controller],
  );
  const reception = useSyncExternalStore(incoming.subscribe, incoming.snapshot);
  const state = useSyncExternalStore(controller.subscribe, controller.snapshot);
  const active = state.phase !== "idle";
  useEffect(() => {
    if (
      !reception.pool ||
      (reception.pool.mode !== "ready" &&
        reception.offer?.direction !== "outbound_pool")
    )
      return;
    void controller.refresh();
    const timer = window.setInterval(() => void controller.refresh(), 2000);
    return () => clearInterval(timer);
  }, [controller, reception.pool?.mode, reception.offer?.id]);
  useLayoutEffect(() => {
    controller.activate();
    incoming.activate();
    function leaving() {
      incoming.dispose();
      controller.dispose();
    }
    function restored(event: PageTransitionEvent) {
      if (event.persisted) {
        controller.activate();
        incoming.activate();
        if (controller.state.loaded) void controller.refresh();
      }
    }
    window.addEventListener("pagehide", leaving);
    window.addEventListener("pageshow", restored);
    window.addEventListener("ut-session-expired", leaving);
    return () => {
      window.removeEventListener("pagehide", leaving);
      window.removeEventListener("pageshow", restored);
      window.removeEventListener("ut-session-expired", leaving);
      incoming.dispose();
      controller.dispose();
    };
  }, [controller, incoming]);
  useEffect(() => {
    if (
      !state.automaticRunning ||
      state.phase !== "idle" ||
      state.automaticNextAt === null
    )
      return;
    const timer = setTimeout(
      () => void controller.automaticTick(),
      Math.max(0, Math.ceil(state.automaticNextAt - performance.now())),
    );
    return () => clearTimeout(timer);
  }, [controller, state.automaticRunning, state.automaticNextAt, state.phase]);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => void controller.refresh(), 2000);
    function warning(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    if (state.local) window.addEventListener("beforeunload", warning);
    return () => {
      clearInterval(timer);
      window.removeEventListener("beforeunload", warning);
    };
  }, [active, state.local, controller]);
  useEffect(() => {
    if (!state.automaticRunning && state.automatic?.mode !== "booking") return;
    void controller.automaticTick();
    const timer = window.setInterval(
      () => void controller.automaticTick(),
      2000,
    );
    return () => clearInterval(timer);
  }, [controller, state.automaticRunning, state.automatic?.mode]);
  useEffect(() => {
    if (!reception.registrationId && !reception.offer) return;
    const timer = window.setInterval(() => void incoming.tick(), 2000);
    const online = () => incoming.wake();
    const visible = () => {
      if (document.visibilityState === "visible") incoming.wake();
    };
    window.addEventListener("online", online);
    document.addEventListener("visibilitychange", visible);
    return () => {
      clearInterval(timer);
      window.removeEventListener("online", online);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [incoming, reception.registrationId, reception.offer?.id]);
  useEffect(() => {
    if (!reception.local) return;
    function warning(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warning);
    return () => window.removeEventListener("beforeunload", warning);
  }, [reception.local]);
  return (
    <Context.Provider value={controller}>
      <IncomingContext.Provider value={incoming}>
        {children}
      </IncomingContext.Provider>
    </Context.Provider>
  );
}
export function usePhone() {
  const controller = usePhoneController();
  const state = useSyncExternalStore(controller.subscribe, controller.snapshot);
  return {
    controller,
    state,
    busy: state.phase !== "idle" || state.inboundBusy,
  };
}
export function usePhoneController() {
  const controller = useContext(Context);
  if (!controller) throw new Error("Téléphone indisponible");
  return controller;
}
const labels = {
  idle: "Prêt",
  preparing: "Préparation de l’appel…",
  connecting: "Connexion de l’appel…",
  ringing: "Sonnerie chez le correspondant…",
  connected: "En conversation",
  reconnecting: "Connexion interrompue, rétablissement en cours…",
  ending: "Raccrochage demandé, confirmation en cours…",
  checking: "Vérification de l’appel en cours…",
};
const results: Record<string, string> = {
  completed: "Appel terminé.",
  busy: "Le correspondant est occupé.",
  "no-answer": "Le correspondant n’a pas répondu.",
  failed: "L’appel n’a pas abouti.",
  canceled: "Appel annulé.",
  cancelled: "Préparation annulée.",
  expired: "Préparation expirée.",
  finished: "Appel terminé.",
};
function ActivePhoneBar() {
  const { state, controller, busy } = usePhone();
  if (state.inboundBusy) return null;
  if (!busy && state.automaticRunning && state.automaticNextAt !== null)
    return (
      <AutomaticWait
        until={state.automaticNextAt}
        onWait={() => void controller.pauseAutomatic()}
      />
    );
  if (!busy) return null;
  return (
    <aside className="phone-bar" aria-label="Appel en cours">
      <div>
        <strong>{state.destination || "Appel téléphonique"}</strong>
        <p role="status">{labels[state.phase]}</p>
        {state.intent?.caller_number ? (
          <small>Numéro émetteur : {state.intent.caller_number}</small>
        ) : null}
      </div>
      {state.local ? (
        <div className="actions">
          <button
            type="button"
            className="button danger"
            onClick={() => controller.hangup()}
          >
            Raccrocher
          </button>
          <button
            type="button"
            className="button secondary"
            disabled={
              !state.intent || state.voicemailPending.includes(state.intent.id)
            }
            onClick={() => void controller.voicemail()}
          >
            Boîte vocale
          </button>
        </div>
      ) : null}
      <button
        type="button"
        className="button secondary"
        onClick={() => void controller.refresh()}
      >
        Vérifier l’appel
      </button>
    </aside>
  );
}
export function PhoneBar() {
  const { state, controller } = usePhone();
  useEffect(() => {
    if (!state.voicemailPending.length && !state.voicemailFailures.length)
      return;
    function warning(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", warning);
    return () => window.removeEventListener("beforeunload", warning);
  }, [state.voicemailPending.length, state.voicemailFailures.length]);
  return (
    <>
      {state.voicemailFailures.map((entry) => (
        <aside className="phone-disposition-alert" role="alert" key={entry.id}>
          <p>
            Le classement « Boîte vocale » de {entry.destination} n’a pas encore
            pu être enregistré.
          </p>
          <button
            className="button secondary"
            disabled={state.voicemailPending.includes(entry.id)}
            onClick={() => void controller.retryVoicemail(entry.id)}
          >
            Réessayer l’enregistrement
          </button>
        </aside>
      ))}
      <ActivePhoneBar />
    </>
  );
}
function AutomaticWait({
  until,
  onWait,
}: {
  until: number;
  onWait: () => void;
}) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(performance.now()), 200);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.ceil((until - now) / 1_000));
  return (
    <aside className="phone-bar automatic-wait" aria-label="Prochain appel">
      <div>
        <strong>
          {seconds > 0 ? (
            <>
              Prochain appel dans{" "}
              <span role="timer" aria-live="off">
                {seconds} s
              </span>
            </>
          ) : (
            "Préparation de l’appel suivant…"
          )}
        </strong>
        <p role="status">
          Cliquez sur « Attendre » pour compléter la fiche ou rappeler avant de
          reprendre les appels.
        </p>
      </div>
      <button
        type="button"
        className="button danger automatic-wait-button"
        onClick={onWait}
      >
        Attendre
      </button>
    </aside>
  );
}
export function PhonePanel({
  input,
  beforeStart,
}: {
  input: string;
  beforeStart: () => void;
}) {
  const { state, controller, busy } = usePhone();
  useEffect(() => {
    void controller.refresh();
  }, [controller]);
  return (
    <section
      className="panel audio-panel audio-call-status"
      aria-labelledby="calls-heading"
    >
      <h2 id="calls-heading">Appels téléphoniques</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (
            !state.loaded ||
            !state.enabled ||
            busy ||
            state.automaticRunning ||
            !state.dialNumber.trim()
          )
            return;
          beforeStart();
          void controller.start(input);
        }}
      >
        <Field
          label="Numéro à appeler"
          name="dial_number"
          type="tel"
          autoComplete="off"
          inputMode="tel"
          placeholder="+1 514 555 0123"
          maxLength={40}
          value={state.dialNumber}
          disabled={busy}
          onChange={(event) => controller.setDialNumber(event.target.value)}
          hint="Saisissez le numéro avec son indicatif : +1 pour le Canada, +44 pour le Royaume-Uni."
        />
        {!state.loaded ? (
          <p role="status">Vérification du téléphone…</p>
        ) : !state.enabled ? (
          <p>Les appels ne sont pas encore activés.</p>
        ) : null}
        {state.enabled ? (
          <p className="audio-hint">
            Durée maximale par appel :{" "}
            {Math.floor(state.maxDurationSeconds / 60)} minutes. Les
            conversations sont enregistrées.
          </p>
        ) : null}
        {state.error ? <Notice error>{state.error}</Notice> : null}
        {state.result ? (
          <p role="status">{results[state.result] || "Appel terminé."}</p>
        ) : null}
        {busy && !state.local ? (
          <p>
            Une réservation est conservée. Aucun nouvel appel ne sera lancé
            avant sa résolution.
          </p>
        ) : null}
        <div className="audio-actions">
          <button
            type="submit"
            className="button success"
            disabled={
              !state.loaded ||
              !state.enabled ||
              busy ||
              state.automaticRunning ||
              !state.dialNumber.trim()
            }
          >
            Appeler
          </button>
          <button
            type="button"
            className="button secondary"
            onClick={() => void controller.refresh()}
          >
            Actualiser le téléphone
          </button>
          {state.intent?.state === "reserved" &&
          !state.local &&
          state.intent.owned_session !== false ? (
            <button
              type="button"
              className="button secondary"
              onClick={() => void controller.cancelPreparation()}
            >
              Annuler la préparation
            </button>
          ) : null}
        </div>
        {busy ? (
          <p className="audio-hint">
            Vous pouvez consulter les contacts et le calendrier pendant la
            conversation.
          </p>
        ) : null}
      </form>
    </section>
  );
}
