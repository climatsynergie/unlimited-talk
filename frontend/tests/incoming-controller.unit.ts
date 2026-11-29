import { test } from "node:test";
import assert from "node:assert/strict";
import { IncomingController } from "../src/incoming-controller.ts";
import type {
  IncomingCallbacks,
  IncomingMediaCall,
  IncomingOffer,
  IncomingTransport,
} from "../src/incoming-controller.ts";
const offerId = "00000000-0000-0000-0000-000000000021";
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}
const turn = () => new Promise<void>((r) => setImmediate(r));

test("shared activity refreshes after four seconds without re-registering media", async (t) => {
  let now = 100_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  const heartbeat = f.transport.heartbeat;
  let checks = 0;
  f.transport.heartbeat = async (...args) => {
    checks++;
    return {
      ...(await heartbeat(...args)),
      pool: {
        mode: "ready",
        campaign_id: "campaign",
        campaign_name: "Campaign",
        after_call_until: null,
      },
    };
  };
  await f.controller.start();
  await turn();
  const initial = checks;
  now += 3999;
  await f.controller.tick();
  assert.equal(checks, initial);
  now++;
  await f.controller.tick();
  assert.equal(checks, initial + 1);
  assert.equal(f.stats().registrations, 1);
});

test("pool offers auto-answer only after authenticated metadata verification", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.offer.direction = "outbound_pool";
  f.handlers.incoming(new f.Media());
  await turn();
  await turn();
  assert.equal(f.stats().accepted, 1);
  assert.equal(f.controller.state.phase, "connected");
  assert.equal(
    f.calls.length,
    1,
    "one authenticated acceptance precedes media",
  );
});

test("ordinary incoming offers keep explicit agent acceptance", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.handlers.incoming(new f.Media());
  await turn();
  assert.equal(f.stats().accepted, 0);
  assert.equal(f.controller.state.phase, "ringing");
});

test("pool metadata for another login cannot auto-answer", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.offer.direction = "outbound_pool";
  f.offer.owned_session = false;
  f.handlers.incoming(new f.Media());
  await turn();
  assert.equal(f.stats().accepted, 0);
  assert.equal(f.stats().rejected, 1);
});

test("transient receiver signaling errors recover automatically without another reception click", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.handlers.error();
  assert.equal(
    f.controller.state.wanted,
    true,
    "network loss must preserve the agent's choice",
  );
  assert.equal(
    f.controller.state.registered,
    false,
    "an offline device must not appear ready",
  );
  now += 30_000;
  await f.controller.tick();
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.controller.state.error, "");
  assert.equal(f.stats().tokens, 1);
  assert.equal(f.stats().registrations, 2);
  assert.equal(f.stats().destroyed, 0);
});

test("repeated control-plane outages retain reception intent and recover without user intervention", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const heartbeat = f.transport.heartbeat;
  let attempts = 0;
  f.transport.heartbeat = async () => {
    attempts++;
    throw new Error("synthetic network outage");
  };
  for (let i = 0; i < 4; i++) {
    now += 30_000;
    await f.controller.tick();
  }
  assert.equal(attempts, 4);
  assert.equal(f.controller.state.wanted, true);
  assert.match(f.controller.state.error, /automatique/);
  f.transport.heartbeat = heartbeat;
  now += 30_000;
  await f.controller.tick();
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.controller.state.error, "");
});

test("reception retry backoff is bounded and a manual pause cancels pending recovery", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const token = f.transport.token;
  let attempts = 0;
  f.transport.token = async () => {
    attempts++;
    throw new Error("offline");
  };
  f.handlers.error({ code: 53000 });
  for (const delay of [2000, 4000, 8000, 16000, 30000, 30000]) {
    const before = attempts;
    await f.controller.tick();
    assert.equal(attempts, before, "polling must honor the retry delay");
    now += delay;
    await f.controller.tick();
    assert.equal(attempts, before + 1);
  }
  await f.controller.pause();
  f.transport.token = token;
  now += 120_000;
  await f.controller.tick();
  assert.equal(f.controller.state.wanted, false);
  assert.equal(f.controller.state.recovering, false);
  assert.equal(f.stats().registrations, 1);
  assert.equal(f.stats().destroyed, 1);
});

test("idle reception refreshes credentials before expiry even if the SDK warning was missed", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  now += 239_000;
  await f.controller.tick();
  assert.equal(f.stats().tokens, 0);
  now += 1000;
  await f.controller.tick();
  assert.equal(f.stats().tokens, 1);
  now += 240_000;
  await f.controller.tick();
  assert.equal(f.stats().tokens, 2);
  assert.equal(f.controller.state.wanted, true);
});

for (const status of [401, 403, 404, 409]) {
  test(`reception recovery stops on application access failure ${status}`, async (t) => {
    const f = fixture();
    t.after(() => f.controller.dispose());
    await f.controller.start();
    f.transport.token = async () => {
      throw { status };
    };
    f.handlers.tokenWillExpire();
    await f.controller.tick();
    assert.equal(f.controller.state.wanted, false);
    assert.equal(f.controller.state.recovering, false);
    assert.equal(f.stats().updatedTokens.length, 0);
  });
}

for (const code of [20104, 31205]) {
  test(`expired SDK token ${code} is refreshed without requiring another click`, async (t) => {
    let now = 50_000;
    t.mock.method(performance, "now", () => now);
    const f = fixture();
    t.after(() => f.controller.dispose());
    await f.controller.start();
    f.handlers.error({ code });
    now += 2000;
    await f.controller.tick();
    assert.equal(f.controller.state.wanted, true);
    assert.equal(f.controller.state.registered, true);
    assert.equal(f.stats().tokens, 1);
  });
}

for (const code of [31202, 31401]) {
  test(`invalid configuration or microphone denial ${code} requires intervention`, async (t) => {
    let now = 50_000;
    t.mock.method(performance, "now", () => now);
    const f = fixture();
    t.after(() => f.controller.dispose());
    await f.controller.start();
    f.handlers.error({ code });
    now += 30_000;
    await f.controller.tick();
    assert.equal(f.controller.state.wanted, false);
    assert.equal(f.stats().tokens, 0);
    assert.match(f.controller.state.error, new RegExp(String(code)));
  });
}

test("a delayed token cannot re-register a receiver after the agent manually paused it", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const pending = deferred<{ token: string }>();
  f.transport.token = () => pending.promise;
  f.handlers.unregistered();
  const renewal = f.controller.tick();
  await turn();
  await f.controller.pause();
  pending.resolve({ token: "OBSOLETE_TOKEN" });
  await renewal;
  assert.equal(f.controller.state.wanted, false);
  assert.equal(f.stats().updatedTokens.length, 0);
  assert.equal(f.stats().registrations, 1);
  // A superseded renewal must not leave the next lifecycle permanently locked.
  f.transport.token = async () => ({ token: "CURRENT_TOKEN" });
  await f.controller.start();
  f.handlers.tokenWillExpire();
  await f.controller.tick();
  assert.equal(f.controller.state.wanted, true);
  assert.deepEqual(f.stats().updatedTokens, ["CURRENT_TOKEN"]);
});

test("expired reception credentials recover after the call without resetting active audio", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.live = true;
  const call = new f.Media();
  f.handlers.incoming(call);
  await turn();
  await f.controller.accept();
  f.handlers.error({ code: 20104 });
  now += 30_000;
  await f.controller.tick();
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.phase, "connected");
  assert.equal(f.stats().tokens, 0);
  assert.equal(f.stats().destroyed, 0);
  assert.equal(f.stats().disconnected, 0);
  f.offer.state = "finished";
  f.offer.call_state = "finished";
  f.live = false;
  call.emit("disconnect");
  await turn();
  await f.controller.tick();
  assert.equal(f.stats().tokens, 1);
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.offer, null);
});

test("a delayed pause acknowledgement cannot close a newly resumed idle receiver", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const gate = deferred<null>();
  f.heartbeatGate = gate;
  const pause = f.controller.pause();
  const resume = f.controller.start();
  gate.resolve(null);
  await Promise.all([pause, resume]);
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.stats().destroyed, 0);
});
function fixture() {
  const offer: IncomingOffer = {
    id: offerId,
    call_id: "call",
    registration_id: "reg",
    caller_number: "+14165550101",
    called_number: "+14165550102",
    queue_name: "Réception",
    state: "offered",
    call_state: "offered",
  };
  const active = () => {
    const { id, ...rest } = offer;
    return { ...rest, offer_id: id };
  };
  let handlers!: IncomingCallbacks;
  let destroyed = 0,
    accepted = 0,
    rejected = 0,
    disconnected = 0,
    tokens = 0,
    registrations = 0;
  const updatedTokens: string[] = [];
  let busy = false;
  let live = false;
  let metadata: Promise<IncomingOffer> | null = null;
  let heartbeatGate: ReturnType<
    typeof deferred<ReturnType<typeof active> | null>
  > | null = null;
  const calls: string[] = [];
  const transport: IncomingTransport = {
    session: async () => ({
      enabled: true,
      queues: [],
      registration: null,
      active: live ? active() : null,
    }),
    register: async () => ({ id: "reg", token: "PRIVATE_TOKEN" }),
    heartbeat: async (_id, available, ready) => ({
      available,
      media_ready: ready,
      active: heartbeatGate
        ? await heartbeatGate.promise
        : live
          ? active()
          : null,
    }),
    token: async () => {
      tokens++;
      return { token: "REFRESHED_PRIVATE" };
    },
    offer: async () => metadata || { ...offer },
    choose: async (id, registration, accept) => {
      calls.push(`${id}:${registration}:${accept}`);
      return { ...offer };
    },
    leave: async () => {},
  };
  const controller = new IncomingController(
    transport,
    async (_token, h) => {
      handlers = h;
      return {
        register: async () => {
          registrations++;
          h.registered();
        },
        updateToken: (token: string) => {
          updatedTokens.push(token);
        },
        releaseInput: () => {},
        destroy: () => {
          destroyed++;
        },
      };
    },
    {
      onBusy: (v) => {
        busy = v;
      },
      input: () => "micro",
      probe: async () => {},
      outgoingMedia: () => false,
      browserId: "browser",
    },
  );
  class Media implements IncomingMediaCall {
    offerId = offerId;
    events = new Map<string, () => void>();
    on(event: string, fn: () => void) {
      this.events.set(event, fn);
    }
    emit(event: string) {
      this.events.get(event)?.();
    }
    async accept(input: string) {
      assert.equal(input, "micro");
      accepted++;
      this.emit("accept");
    }
    reject() {
      rejected++;
    }
    disconnect() {
      disconnected++;
    }
  }
  return {
    controller,
    transport,
    offer,
    calls,
    active,
    Media,
    get handlers() {
      return handlers;
    },
    set live(v: boolean) {
      live = v;
    },
    set metadata(v: Promise<IncomingOffer> | null) {
      metadata = v;
    },
    set heartbeatGate(v: typeof heartbeatGate) {
      heartbeatGate = v;
    },
    stats: () => ({
      accepted,
      rejected,
      disconnected,
      destroyed,
      tokens,
      registrations,
      updatedTokens: [...updatedTokens],
      busy,
    }),
  };
}
test("incoming accept is bound to canonical offer and media disconnect never frees provider occupancy", async () => {
  const f = fixture();
  await f.controller.start();
  f.live = true;
  const call = new f.Media();
  f.handlers.incoming(call);
  await turn();
  assert.equal(f.controller.state.phase, "ringing");
  assert.equal(f.stats().busy, true);
  assert.equal(JSON.stringify(f.controller.state).includes("PRIVATE"), false);
  await f.controller.accept();
  assert.equal(f.controller.state.phase, "connected");
  assert.deepEqual(f.calls, [`${offerId}:reg:true`]);
  f.controller.hangup();
  await turn();
  assert.equal(f.stats().disconnected, 1);
  assert.equal(f.controller.state.phase, "checking");
  assert.equal(f.stats().busy, true);
  f.offer.state = "finished";
  f.offer.call_state = "finished";
  await f.controller.tick();
  assert.equal(f.stats().busy, false);
  assert.equal(f.controller.state.phase, "idle");
  f.controller.dispose();
});
test("caller cancellation while identity is loading cannot leave stale audio or ring afterwards", async () => {
  const f = fixture();
  await f.controller.start();
  const gate = deferred<IncomingOffer>();
  f.metadata = gate.promise;
  const call = new f.Media();
  f.handlers.incoming(call);
  call.emit("cancel");
  gate.resolve(f.offer);
  await turn();
  assert.equal(f.controller.state.local, false);
  assert.equal(f.controller.state.offer, null);
  assert.equal(f.stats().busy, false);
  f.controller.dispose();
});
test("heartbeat started before a new ring cannot clear that new offer", async () => {
  const f = fixture();
  await f.controller.start();
  const gate = deferred<ReturnType<typeof f.active> | null>();
  f.heartbeatGate = gate;
  const pause = f.controller.pause();
  f.live = true;
  // Resume reception while the earlier pause acknowledgement is delayed.
  const resume = f.controller.start();
  f.handlers.incoming(new f.Media());
  await turn();
  assert.equal(f.controller.state.offer?.id, offerId);
  gate.resolve(null);
  await pause;
  await resume;
  assert.equal(f.controller.state.offer?.id, offerId);
  f.controller.dispose();
});
test("credential renewal waits for end of audio; reception pause preserves current call", async () => {
  const f = fixture();
  await f.controller.start();
  f.live = true;
  f.handlers.incoming(new f.Media());
  await turn();
  await f.controller.accept();
  f.handlers.tokenWillExpire();
  await f.controller.tick();
  assert.equal(f.stats().tokens, 0);
  await f.controller.pause();
  assert.equal(f.stats().disconnected, 0);
  assert.equal(f.controller.state.wanted, false);
  f.controller.hangup();
  f.offer.state = "finished";
  f.live = false;
  await turn();
  await f.controller.tick();
  assert.equal(f.controller.state.offer, null);
  assert.equal(f.controller.state.registered, false);
  assert.equal(f.stats().destroyed, 1);
  f.controller.dispose();
});
test("logout during setup destroys a late device and ignores its callbacks", async () => {
  const f = fixture();
  const gate = deferred<{ id: string; token: string }>();
  f.transport.register = () => gate.promise;
  const start = f.controller.start();
  await turn();
  f.controller.dispose();
  gate.resolve({ id: "reg", token: "PRIVATE" });
  await start;
  assert.equal(f.stats().accepted, 0);
  assert.equal(f.controller.state.registered, false);
  f.controller.activate();
  await f.controller.prepare();
  assert.equal(f.stats().busy, false);
  f.controller.dispose();
});
test("repeated network failures recover reception without dropping existing audio", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  await f.controller.start();
  f.live = true;
  f.handlers.incoming(new f.Media());
  await turn();
  await f.controller.accept();
  const offer = f.transport.offer;
  let failures = 0;
  f.transport.offer = async () => {
    failures++;
    throw new Error("network");
  };
  for (let i = 0; i < 3; i++) {
    now += 30_000;
    await f.controller.tick();
  }
  assert.equal(failures, 3);
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.recovering, true);
  assert.equal(f.stats().disconnected, 0);
  assert.equal(f.stats().busy, true);
  f.transport.offer = offer;
  now += 30_000;
  await f.controller.tick();
  assert.equal(f.controller.state.recovering, false);
  assert.equal(f.controller.state.phase, "connected");
  assert.equal(f.stats().disconnected, 0);
  f.controller.dispose();
});

test("a late initial heartbeat failure cannot destroy an accepted incoming call", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  const heartbeat = f.transport.heartbeat;
  let count = 0,
    fail!: (error: Error) => void;
  f.transport.heartbeat = async (...args) => {
    if (++count === 2)
      return new Promise((_resolve, reject) => {
        fail = reject;
      });
    return heartbeat(...args);
  };
  const starting = f.controller.start();
  await turn();
  assert.equal(count, 2);
  f.live = true;
  f.handlers.incoming(new f.Media());
  await turn();
  await f.controller.accept();
  assert.equal(f.controller.state.phase, "connected");
  fail(new Error("initial heartbeat timed out"));
  await starting;
  assert.equal(
    f.stats().destroyed,
    0,
    "a control-plane timeout must preserve accepted audio",
  );
  assert.equal(f.controller.state.phase, "connected");
  assert.equal(f.controller.state.local, true);
  assert.equal(
    f.controller.state.wanted,
    true,
    "network recovery must retain reception intent",
  );
});

test("a session response begun before a newer call cannot clear its uncertain offer", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const stale = deferred<Awaited<ReturnType<typeof f.transport.session>>>();
  f.transport.session = () => stale.promise;
  const checking = f.controller.prepare();
  f.live = true;
  const call = new f.Media();
  f.handlers.incoming(call);
  await turn();
  await f.controller.accept();
  call.emit("disconnect");
  await turn();
  assert.equal(f.controller.state.phase, "checking");
  assert.equal(f.stats().busy, true);
  stale.resolve({
    enabled: true,
    queues: [],
    registration: null,
    active: null,
  });
  await checking;
  assert.equal(
    f.controller.state.offer?.id,
    offerId,
    "an older empty session is not terminal proof for a newer call",
  );
  assert.equal(f.controller.state.phase, "checking");
  assert.equal(f.stats().busy, true);
});

test("idle incoming token renewal updates the existing device and restores lost registration", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.handlers.tokenWillExpire();
  await f.controller.tick();
  assert.equal(f.stats().tokens, 1);
  assert.deepEqual(f.stats().updatedTokens, ["REFRESHED_PRIVATE"]);
  assert.equal(
    f.stats().registrations,
    1,
    "a registered receiver is not registered twice",
  );
  await f.controller.tick();
  assert.equal(f.stats().tokens, 1, "successful renewal clears the due flag");
  f.handlers.unregistered();
  await f.controller.tick();
  assert.equal(f.stats().tokens, 2);
  assert.equal(f.stats().registrations, 2);
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.stats().destroyed, 0);
});

test("idle token network failures back off and renew automatically without replacing media", async (t) => {
  let now = 50_000;
  t.mock.method(performance, "now", () => now);
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  const token = f.transport.token;
  let attempts = 0;
  f.transport.token = async () => {
    attempts++;
    throw new Error("synthetic token network failure");
  };
  f.handlers.tokenWillExpire();
  await f.controller.tick();
  assert.equal(
    f.controller.state.wanted,
    true,
    "one transient failure permits retry",
  );
  await f.controller.tick();
  now += 30_000;
  await f.controller.tick();
  now += 30_000;
  await f.controller.tick();
  assert.equal(attempts, 3);
  assert.equal(f.controller.state.wanted, true);
  assert.match(f.controller.state.error, /automatique/);
  assert.deepEqual(f.stats().updatedTokens, []);
  assert.equal(f.stats().destroyed, 0);
  f.transport.token = token;
  now += 30_000;
  await f.controller.tick();
  assert.equal(f.controller.state.wanted, true);
  assert.equal(f.controller.state.registered, true);
  assert.equal(f.stats().tokens, 1);
  assert.equal(f.stats().registrations, 1);
  assert.deepEqual(f.stats().updatedTokens, ["REFRESHED_PRIVATE"]);
});

for (const reactivate of [false, true]) {
  test(`a deferred incoming token after disposal cannot update ${reactivate ? "a new receiver" : "the destroyed receiver"}`, async (t) => {
    const f = fixture();
    t.after(() => f.controller.dispose());
    await f.controller.start();
    const gate = deferred<{ token: string }>();
    let requests = 0;
    f.transport.token = async () => {
      requests++;
      return gate.promise;
    };
    f.handlers.tokenWillExpire();
    const renewing = f.controller.tick();
    await turn();
    assert.equal(requests, 1);
    f.controller.dispose();
    assert.equal(f.stats().destroyed, 1);
    if (reactivate) {
      f.controller.activate();
      await f.controller.start();
      assert.equal(f.controller.state.registered, true);
    }
    const snapshot = f.controller.snapshot();
    const registrations = f.stats().registrations;
    gate.resolve({ token: "LATE_SYNTHETIC_TOKEN" });
    await renewing;
    assert.deepEqual(f.stats().updatedTokens, []);
    assert.equal(f.stats().registrations, registrations);
    assert.strictEqual(
      f.controller.snapshot(),
      snapshot,
      "obsolete response cannot mutate the current lifecycle",
    );
  });
}

test("explicit incoming rejection with a lost acknowledgement retains occupancy until durable terminal proof", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.live = true;
  f.handlers.incoming(new f.Media());
  await turn();
  const choose = f.transport.choose;
  f.transport.choose = async (...args) => {
    await choose(...args);
    throw new Error("synthetic rejection response lost");
  };
  f.controller.reject();
  await turn();
  assert.deepEqual(f.calls, [`${offerId}:reg:false`]);
  assert.equal(f.stats().rejected, 1);
  assert.equal(f.stats().accepted, 0);
  assert.equal(f.controller.state.local, false);
  assert.equal(f.controller.state.phase, "checking");
  assert.equal(f.controller.state.offer?.id, offerId);
  assert.equal(f.stats().busy, true);
  await f.controller.tick();
  assert.equal(
    f.stats().busy,
    true,
    "a browser rejection is not provider terminal confirmation",
  );
  f.offer.state = "finished";
  f.offer.call_state = "finished";
  f.live = false;
  await f.controller.tick();
  assert.equal(f.controller.state.offer, null);
  assert.equal(f.stats().busy, false);
});

test("incoming acceptance failure closes local media and retains the canonical offer until terminal proof", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  await f.controller.start();
  f.live = true;
  f.handlers.incoming(new f.Media());
  await turn();
  f.transport.choose = async () => {
    throw new Error("synthetic acceptance outage");
  };
  await f.controller.accept();
  await turn();
  assert.equal(f.stats().accepted, 0);
  assert.equal(f.stats().rejected, 1);
  assert.equal(f.controller.state.local, false);
  assert.equal(f.controller.state.phase, "checking");
  assert.match(f.controller.state.error, /n’a pas pu être accepté/);
  assert.equal(f.controller.state.offer?.id, offerId);
  assert.equal(f.stats().busy, true);
  f.offer.state = "finished";
  f.offer.call_state = "finished";
  f.live = false;
  await f.controller.tick();
  assert.equal(f.controller.state.offer, null);
  assert.equal(f.stats().busy, false);
});

test("successful reception verification clears its stale lookup error while preserving SDK errors", async (t) => {
  const f = fixture();
  t.after(() => f.controller.dispose());
  const session = f.transport.session;
  f.transport.session = async () => {
    throw new Error("synthetic database timeout");
  };
  await f.controller.prepare();
  assert.equal(
    f.controller.state.error,
    "La réception n’a pas pu être vérifiée. Réessayez.",
  );
  f.transport.session = session;
  await f.controller.prepare();
  assert.equal(f.controller.state.error, "");
  await f.controller.start();
  f.handlers.error();
  const sdkError = f.controller.state.error;
  assert.ok(sdkError);
  await f.controller.prepare();
  assert.equal(f.controller.state.error, sdkError);
});
