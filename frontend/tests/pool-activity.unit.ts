import { test } from "node:test";
import assert from "node:assert/strict";
import { poolActivityText } from "../src/pool-activity.ts";
import type { IncomingSession } from "../src/incoming-controller.ts";

function pool(): NonNullable<IncomingSession["pool"]> {
  return {
    mode: "ready",
    campaign_id: "campaign",
    campaign_name: "Campagne QA",
    after_call_until: null,
    activity: {
      ready_agents: 3,
      pending_calls: 5,
      ringing_calls: 4,
      screening_calls: 1,
      connecting_calls: 0,
      conversations: 0,
      target_calls: 5,
      reason: "adaptive",
      samples: 100,
      updated_at: new Date().toISOString(),
    },
  };
}

test("shared status distinguishes receiver connection from stopped dialer", () => {
  const value = pool();
  value.mode = "stopped";
  assert.match(poolActivityText(value), /arrêtés.*Démarrer/);
  assert.doesNotMatch(poolActivityText(value), /sonnerie/);
});

test("shared activity reports real parallel work", () => {
  assert.match(
    poolActivityText(pool()),
    /3 agents disponibles.*4 appels.*1 détection/,
  );
});

test("missing, stale and invalid telemetry never claims active dialing", () => {
  for (const timestamp of [
    null,
    "invalid",
    new Date(Date.now() - 30_000).toISOString(),
  ]) {
    const value = pool();
    if (timestamp === null) value.activity = null;
    else value.activity!.updated_at = timestamp;
    assert.match(poolActivityText(value), /Vérification/);
    assert.doesNotMatch(poolActivityText(value), /4 appels/);
  }
});

test("no available actor is explicit instead of endless conversation search", () => {
  const value = pool();
  value.activity!.ready_agents = 0;
  value.activity!.pending_calls = 0;
  assert.match(poolActivityText(value), /En attente d’un agent/);
});

test("pause takes precedence over stale dialing counters", () => {
  const value = pool();
  value.mode = "paused";
  assert.match(poolActivityText(value), /pause/);
  assert.doesNotMatch(poolActivityText(value), /4 appels/);
});
