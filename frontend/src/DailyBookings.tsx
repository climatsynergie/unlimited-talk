import { useEffect, useState } from "react";
import { api, date, message } from "./api";
import { Notice } from "./ui";
import { when } from "./Scheduling";
import { AppointmentDetail } from "./Calendar";
import { appointmentPhases, phaseOf } from "./appointment-phases";
import type { ClientAppointment } from "./CallAppointment";
import { usePhone } from "./Phone";
import type { Recording } from "./CallHistory";

type Booking = ClientAppointment & {
  created_at: string;
  phone: string;
  profile: Record<string, string>;
  qualification?: { answers: Record<string, string> } | null;
  call_association: "explicit" | "history" | null;
  recordings: Recording[];
};
type Cursor = { id: string; created_at: string };
type Result = { items: Booking[]; total: number; next_cursor: Cursor | null };
function today(zone: string) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  return ["year", "month", "day"]
    .map((type) => parts.find((p) => p.type === type)?.value)
    .join("-");
}

export function DailyBookings({
  timezone,
  agentId,
}: {
  timezone: string;
  agentId: string;
}) {
  const { busy: phoneBusy } = usePhone();
  const [dayChoice, setDayChoice] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [pages, setPages] = useState<(Cursor | null)[]>([null]);
  const [result, setResult] = useState<Result | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [detail, setDetail] = useState<string | null>(null);
  const day = dayChoice || today(timezone);
  const cursor = pages.at(-1);
  useEffect(() => {
    const abort = new AbortController();
    setResult(null);
    let refreshing = false;
    async function load() {
      if (refreshing) return;
      refreshing = true;
      setBusy(true);
      setError("");
      const query = new URLSearchParams({
        day,
        timezone,
        ...(agentId ? { agent_id: agentId } : {}),
      });
      if (cursor) {
        query.set("before_id", cursor.id);
        query.set("before_created_at", cursor.created_at);
      }
      try {
        const value = await api<Result>(`/reporting/bookings?${query}`, {
          signal: abort.signal,
        });
        if (!abort.signal.aborted) setResult(value);
      } catch (error) {
        if (!abort.signal.aborted) setError(message(error));
      } finally {
        refreshing = false;
        if (!abort.signal.aborted) setBusy(false);
      }
    }
    void load();
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden") void load();
    }, 60000);
    return () => {
      abort.abort();
      clearInterval(timer);
    };
  }, [day, timezone, agentId, cursor?.id, cursor?.created_at, revision]);
  return (
    <section
      className="panel daily-bookings"
      aria-label="Rendez-vous pris dans la journée"
      aria-busy={busy}
    >
      <div className="report-section-heading">
        <div>
          <h2>Rendez-vous pris dans la journée</h2>
          <p>
            Clients, agents et enregistrements des réservations créées ce jour.
          </p>
        </div>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => setRevision((n) => n + 1)}
        >
          Actualiser les RDV
        </button>
      </div>
      <form
        className="actions daily-booking-filters"
        onSubmit={(event) => {
          event.preventDefault();
          setPages([null]);
          setDayChoice(draft ?? day);
        }}
      >
        <label>
          Jour de réservation
          <input
            type="date"
            required
            max={today(timezone)}
            value={draft ?? day}
            onChange={(event) => setDraft(event.target.value)}
          />
        </label>
        <button className="button primary" disabled={busy}>
          Afficher les RDV
        </button>
        <button
          type="button"
          className="button secondary"
          disabled={busy}
          onClick={() => {
            setDraft(null);
            setDayChoice(null);
            setPages([null]);
            setRevision((n) => n + 1);
          }}
        >
          Aujourd’hui
        </button>
      </form>
      {error ? <Notice error>{error}</Notice> : null}
      {!result && busy ? (
        <p role="status">Chargement des rendez-vous…</p>
      ) : null}
      {result ? (
        <p className="muted">
          {result.total} rendez-vous enregistré(s) · {timezone}
        </p>
      ) : null}
      {result && !busy && !result.items.length && !error ? (
        <p>Aucun rendez-vous pris ce jour.</p>
      ) : null}
      {result && !error ? (
        <div className="daily-booking-list">
          {result.items.map((booking) => {
            const profile = booking.profile;
            const name =
              profile.display_name ||
              [profile.first_name, profile.last_name]
                .filter(Boolean)
                .join(" ") ||
              booking.phone;
            const answers = booking.qualification?.answers || {};
            const street =
              [answers.civic_number, answers.street]
                .filter((value) => value?.trim())
                .join(" ") || profile.address;
            const address = [
              street,
              answers.city || profile.city,
              answers.postal_code || profile.postal_code,
            ]
              .filter(Boolean)
              .join(", ");
            const phase = appointmentPhases[phaseOf(booking)];
            return (
              <article key={booking.id} className="daily-booking-card">
                <div className="daily-booking-heading">
                  <h3>{name}</h3>
                  <span
                    className="call-appointment-phase"
                    style={{ background: phase.color, color: phase.text }}
                  >
                    {phase.label}
                  </span>
                </div>
                <p>
                  {booking.phone}
                  {address ? ` · ${address}` : ""}
                </p>
                <dl>
                  <div>
                    <dt>Booké par</dt>
                    <dd>{booking.creator_name}</dd>
                  </div>
                  <div>
                    <dt>Campagne</dt>
                    <dd>{booking.campaign_name}</dd>
                  </div>
                  <div>
                    <dt>Rendez-vous</dt>
                    <dd>{when(booking.starts_at, timezone)}</dd>
                  </div>
                  <div>
                    <dt>Réservé le</dt>
                    <dd>{date(booking.created_at)}</dd>
                  </div>
                </dl>
                {booking.notes ? (
                  <p className="daily-booking-notes">{booking.notes}</p>
                ) : null}
                <div className="actions">
                  <button
                    className="button secondary"
                    onClick={() => setDetail(booking.id)}
                  >
                    Voir la fiche du RDV
                  </button>
                </div>
                {booking.call_association ? (
                  <p className="muted">
                    {booking.call_association === "explicit"
                      ? "Appel lié au rendez-vous"
                      : "Dernier appel du client avant la réservation"}
                  </p>
                ) : null}
                {booking.recordings.length ? (
                  booking.recordings.map((recording) =>
                    recording.playback_path ? (
                      phoneBusy ? (
                        <p key={recording.sid}>
                          Lecture disponible après votre appel.
                        </p>
                      ) : (
                        <a
                          className="button info"
                          key={recording.sid}
                          href={recording.playback_path}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          Écouter l’enregistrement · {recording.duration} s
                        </a>
                      )
                    ) : (
                      <p className="muted" key={recording.sid}>
                        Enregistrement en cours de sauvegarde.
                      </p>
                    ),
                  )
                ) : (
                  <p className="muted">Aucun enregistrement associé.</p>
                )}
              </article>
            );
          })}
        </div>
      ) : null}
      <div className="actions">
        <button
          className="button secondary"
          disabled={busy || pages.length === 1}
          onClick={() => setPages((p) => p.slice(0, -1))}
        >
          RDV précédents
        </button>
        <button
          className="button secondary"
          disabled={busy || !result?.next_cursor}
          onClick={() => setPages((p) => [...p, result!.next_cursor])}
        >
          RDV suivants
        </button>
      </div>
      {detail ? (
        <AppointmentDetail
          id={detail}
          onClose={() => setDetail(null)}
          onChanged={() => setRevision((n) => n + 1)}
        />
      ) : null}
    </section>
  );
}
