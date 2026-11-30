import type { IncomingSession } from "./incoming-controller";

export function poolActivityText(pool: IncomingSession["pool"]): string {
  if (!pool || pool.mode === "stopped") return "Prêt à démarrer.";
  if (pool.mode === "paused") return "Appels en pause.";
  const activity = pool.activity;
  if (
    !activity ||
    !Number.isFinite(Date.parse(activity.updated_at)) ||
    Date.now() - Date.parse(activity.updated_at) > 12_000
  )
    return "Vérification des appels…";
  if (!activity.ready_agents && !activity.pending_calls)
    return "En attente du téléphone…";
  if (!activity.pending_calls && activity.reason === "account_capacity")
    return "Lignes occupées. Reprise automatique dès qu’une ligne se libère.";
  if (!activity.pending_calls && activity.search === "no_eligible_contact")
    return "Aucun contact disponible pour le moment.";
  if (activity.connecting_calls) return "Connexion de votre appel…";
  return "Recherche du prochain contact…";
}
