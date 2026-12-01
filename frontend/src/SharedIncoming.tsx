import { useEffect, useState } from "react";
import { api, date, message } from "./api";
import { Notice } from "./ui";
import { RecordingPlayer } from "./CallHistory";
import type { Recording } from "./CallHistory";

type IncomingCall = {
  id: string;
  created_at: string;
  destination: string | null;
  contact_name: string | null;
  actor_name: string | null;
  campaign_name: string;
  outcome: string | null;
  recordings: Recording[];
};
const outcomes: Record<string, string> = {
  answered: "Pris en charge",
  missed: "Manqué",
  abandoned: "Abandonné",
  outside_hours: "Hors horaires",
  overflowed: "File complète",
};

export function SharedIncoming({ disabled }: { disabled: boolean }) {
  const [pages, setPages] = useState<(string | null)[]>([null]);
  const [items, setItems] = useState<IncomingCall[]>([]);
  const [more, setMore] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const before = pages.at(-1);
  useEffect(() => {
    const abort = new AbortController();
    setBusy(true);
    setError("");
    api<{ items: IncomingCall[]; has_more: boolean }>(
      `/inbound/history${before ? `?before=${before}` : ""}`,
      { signal: abort.signal },
    )
      .then((result) => {
        if (!abort.signal.aborted) {
          setItems(result.items);
          setMore(result.has_more);
        }
      })
      .catch((error) => {
        if (!abort.signal.aborted) setError(message(error));
      })
      .finally(() => {
        if (!abort.signal.aborted) setBusy(false);
      });
    return () => abort.abort();
  }, [before, revision]);
  return (
    <section
      className="shared-incoming"
      aria-label="Conversations entrantes de l’équipe"
      aria-busy={busy}
    >
      <div className="actions">
        <h2>Appels reçus de l’équipe</h2>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => setRevision((n) => n + 1)}
        >
          Actualiser
        </button>
      </div>
      {error ? <Notice error>{error}</Notice> : null}
      {busy ? (
        <p role="status">Chargement des conversations…</p>
      ) : !items.length && !error ? (
        <p>Aucun appel reçu.</p>
      ) : null}
      {!busy ? (
        <div className="shared-incoming-list">
          {items.map((call) => (
            <article className="panel" key={call.id}>
              <h3>
                {call.contact_name ||
                  call.destination ||
                  "Appelant non identifié"}
              </h3>
              <p>
                {call.destination || "Numéro masqué"} · {date(call.created_at)}
              </p>
              <p>
                {call.actor_name || "Non pris en charge"} · {call.campaign_name}{" "}
                ·{" "}
                {call.outcome
                  ? outcomes[call.outcome] || call.outcome
                  : "En cours"}
              </p>
              {call.recordings.length ? (
                call.recordings.map((recording) => (
                  <RecordingPlayer
                    key={recording.sid}
                    recording={recording}
                    disabled={disabled}
                  />
                ))
              ) : (
                <p className="muted">Aucun enregistrement.</p>
              )}
            </article>
          ))}
        </div>
      ) : null}
      <div className="actions">
        <button
          className="button secondary"
          disabled={busy || pages.length === 1}
          onClick={() => setPages((p) => p.slice(0, -1))}
        >
          Appels précédents
        </button>
        <button
          className="button secondary"
          disabled={busy || !more || !items.length}
          onClick={() => setPages((p) => [...p, items.at(-1)!.id])}
        >
          Appels suivants
        </button>
      </div>
    </section>
  );
}
