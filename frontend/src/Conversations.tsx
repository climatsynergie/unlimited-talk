import { useEffect, useState } from "react";
import { CallHistory } from "./CallHistory";
import { usePhone } from "./Phone";
import { SharedIncoming } from "./SharedIncoming";

export function Conversations({ admin }: { admin: boolean }) {
  const { controller, state, busy } = usePhone();
  const [direction, setDirection] = useState("outgoing");
  useEffect(() => {
    void controller.refresh();
  }, [controller]);
  return (
    <section>
      <div className="page-heading">
        <div>
          <h1>Conversations</h1>
          <p>Les conversations et les enregistrements de toute l’équipe.</p>
        </div>
      </div>
      <div
        className="actions conversation-directions"
        role="group"
        aria-label="Direction des conversations"
      >
        <button
          className={`button ${direction === "outgoing" ? "primary" : "secondary"}`}
          aria-pressed={direction === "outgoing"}
          onClick={() => setDirection("outgoing")}
        >
          Appels sortants
        </button>
        <button
          className={`button ${direction === "incoming" ? "primary" : "secondary"}`}
          aria-pressed={direction === "incoming"}
          onClick={() => setDirection("incoming")}
        >
          Appels reçus
        </button>
      </div>
      {direction === "incoming" ? (
        <SharedIncoming
          disabled={
            busy ||
            state.automaticRunning ||
            state.automatic?.mode === "booking"
          }
        />
      ) : (
        <CallHistory
          admin={admin}
          disabled={
            !state.loaded ||
            busy ||
            state.automaticRunning ||
            state.automatic?.mode === "booking"
          }
        />
      )}
    </section>
  );
}
