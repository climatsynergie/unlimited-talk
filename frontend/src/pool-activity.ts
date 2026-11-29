import type { IncomingSession } from "./incoming-controller";

export function poolActivityText(pool: IncomingSession["pool"]): string {
  if (!pool || pool.mode === "stopped")
    return "Appels partagés arrêtés. Cliquez sur Démarrer les appels partagés.";
  if (pool.mode === "paused") return "Enchaînement en pause.";
  const activity = pool.activity;
  if (
    !activity ||
    !Number.isFinite(Date.parse(activity.updated_at)) ||
    Date.now() - Date.parse(activity.updated_at) > 12_000
  )
    return "Vérification de l’activité du composeur en cours…";
  if (!activity.ready_agents && !activity.pending_calls)
    return "En attente d’un agent disponible et de son téléphone connecté.";
  if (!activity.pending_calls && activity.reason === "account_capacity")
    return "Les lignes téléphoniques sont occupées. Les appels reprendront dès qu’une ligne sera libre.";
  if (!activity.pending_calls && activity.search === "no_eligible_contact")
    return "Recherche d’un contact disponible. Les rappels et les délais entre tentatives sont respectés.";
  const parts = [
    `${activity.ready_agents} agent${activity.ready_agents > 1 ? "s" : ""} disponible${activity.ready_agents > 1 ? "s" : ""}`,
  ];
  if (activity.ringing_calls)
    parts.push(
      `${activity.ringing_calls} appel${activity.ringing_calls > 1 ? "s" : ""} en préparation ou en sonnerie`,
    );
  if (activity.screening_calls)
    parts.push(
      `${activity.screening_calls} détection${activity.screening_calls > 1 ? "s" : ""} en cours`,
    );
  if (activity.connecting_calls)
    parts.push(
      `${activity.connecting_calls} mise${activity.connecting_calls > 1 ? "s" : ""} en relation`,
    );
  if (parts.length === 1) parts.push("préparation du prochain appel");
  return parts.join(" · ");
}
