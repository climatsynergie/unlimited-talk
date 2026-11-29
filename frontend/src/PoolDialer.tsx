import { useEffect, useState } from "react";
import { api, message } from "./api";
import { useIncomingPhone, usePhone } from "./Phone";
import { Notice } from "./ui";
import { poolActivityText } from "./pool-activity";

type Campaign = { id: string; name: string };
export function PoolDialer({ beforeStart }: { beforeStart: () => void }) {
  const { state: incoming, controller: receiver } = useIncomingPhone();
  const { state: phone, controller } = usePhone();
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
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
  return (
    <div className="automatic-panel" aria-label="Composeur partagé">
      <div className="automatic-title">
        <h2>Composeur partagé</h2>
        <span
          className={`dialer-status dialer-status-${ready ? "running" : "paused"}`}
        >
          {ready ? "Disponible" : "En pause"}
        </span>
      </div>
      <p className="automatic-description">
        Jusqu’à deux numéros sont appelés en arrière-plan par agent disponible.
        Les conversations vous sont transmises avec la fiche du client.
      </p>
      {error || incoming.error ? (
        <Notice error>{error || incoming.error}</Notice>
      ) : null}
      <p role="status" className="automatic-description">
        {poolActivityText(incoming.pool)}
      </p>
      {incoming.pool?.activity?.quality_warning ? (
        <p className="muted">
          Certaines mises en relation récentes ont été lentes ou incomplètes. Le
          responsable peut consulter les résultats de la campagne.
        </p>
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
      <div className="audio-actions">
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
          {busy ? "Vérification du téléphone…" : "Démarrer les appels partagés"}
        </button>
        <button
          className="button danger"
          disabled={busy || !ready}
          onClick={() => void action("pause")}
        >
          Attendre / Mettre en pause
        </button>
        <button
          className="button secondary"
          disabled={busy || incoming.pool?.mode === "stopped"}
          onClick={() => void action("stop")}
        >
          Arrêter le composeur partagé
        </button>
      </div>
      <p className="muted">
        Le bouton Démarrer connecte votre téléphone et lance la campagne. Pause
        et arrêt empêchent les prochains appels. Utilisez « Raccrocher » pour
        terminer votre conversation actuelle.
      </p>
    </div>
  );
}
