import { useEffect, useId, useState } from "react";
import { api, message } from "./api";
import { useIncomingPhone, usePhone } from "./Phone";
import { Icon, Notice } from "./ui";
import { poolActivityText } from "./pool-activity";

type Campaign = { id: string; name: string };
export function PoolDialer({
  beforeStart,
  admin,
}: {
  beforeStart: () => void;
  admin: boolean;
}) {
  const { state: incoming, controller: receiver } = useIncomingPhone();
  const { state: phone, controller } = usePhone();
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const headingId = useId();
  const [clock, setClock] = useState(Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const campaignId = phone.campaignId || incoming.pool?.campaign_id || "";
  useEffect(() => {
    const abort = new AbortController();
    api<{ campaigns: Campaign[] }>("/telephony/pool/session", {
      signal: abort.signal,
    })
      .then((data) => setCampaigns(data.campaigns))
      .catch((e) => {
        if (!abort.signal.aborted) setError(message(e));
      });
    void receiver.prepare();
    return () => abort.abort();
  }, [receiver]);
  async function action(value: "start" | "pause" | "stop") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (value === "start") {
        beforeStart();
        await receiver.start();
        if (!receiver.state.registered || !receiver.state.wanted)
          throw new Error("Connectez votre casque avant de démarrer.");
      }
      await api("/telephony/pool/control", {
        method: "POST",
        signal: AbortSignal.timeout(10000),
        body: {
          action: value,
          registration_id: receiver.state.registrationId,
          campaign_id: campaignId || null,
        },
      });
      await receiver.prepare();
    } catch (e) {
      setError(message(e));
      // A timed-out reply does not prove the server rejected the action.
      // Read the authoritative state without retrying/starting another call.
      await receiver.prepare();
    } finally {
      setBusy(false);
    }
  }
  const ready = incoming.pool?.mode === "ready";
  const paused = incoming.pool?.mode === "paused";
  const after = incoming.pool?.after_call_until
    ? Math.max(
        0,
        Math.ceil((Date.parse(incoming.pool.after_call_until) - clock) / 1000),
      )
    : 0;
  const connected = incoming.local && incoming.phase === "connected";
  const status = connected
    ? "En conversation"
    : ready
      ? "En cours"
      : paused
        ? "En pause"
        : "Arrêté";
  return (
    <div className="agent-dialer" role="group" aria-labelledby={headingId}>
      <div className="agent-dialer-heading">
        <span className="agent-dialer-icon">
          <Icon name="headset" />
        </span>
        <div>
          <span className="eyebrow">VOTRE CAMPAGNE</span>
          <h2 id={headingId}>Appels automatiques</h2>
        </div>
        <span
          className={`dialer-status dialer-status-${ready ? "running" : "paused"}`}
        >
          {status}
        </span>
      </div>
      {error || incoming.error ? (
        <Notice error>{error || incoming.error}</Notice>
      ) : null}
      <label className="automatic-campaign">
        Campagne d’appel
        <select
          value={campaignId}
          disabled={ready || busy || incoming.local}
          onChange={(event) => controller.setCampaignId(event.target.value)}
        >
          <option value="">Choisir une campagne</option>
          {campaigns.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </label>
      <div
        className={`agent-dialer-activity ${ready ? "is-running" : ""}`}
        role="status"
      >
        <span className="agent-dialer-dot" aria-hidden="true" />
        {connected
          ? "En conversation"
          : after && ready
            ? `Prochain appel dans ${after} s`
            : poolActivityText(incoming.pool)}
      </div>
      <div className="agent-dialer-actions">
        {!ready ? (
          <button
            className="button success"
            disabled={
              busy ||
              ready ||
              !campaigns.some((c) => c.id === campaignId) ||
              phone.automaticRunning ||
              incoming.local
            }
            onClick={() => void action("start")}
          >
            {busy ? "Connexion…" : paused ? "Reprendre" : "Démarrer"}
          </button>
        ) : (
          <button
            className="button danger"
            disabled={busy || !ready}
            onClick={() => void action("pause")}
          >
            Attendre
          </button>
        )}
        <button
          className="button secondary"
          disabled={busy || !incoming.pool || incoming.pool.mode === "stopped"}
          onClick={() => void action("stop")}
        >
          Arrêter
        </button>
      </div>
      {admin && incoming.pool?.activity?.quality_warning ? (
        <details className="dialer-options">
          <summary>Suivi de la campagne</summary>
          <p className="muted">
            Des mises en relation lentes ou incomplètes ont été enregistrées.
            Consultez les résultats de la campagne.
          </p>
        </details>
      ) : null}
    </div>
  );
}
