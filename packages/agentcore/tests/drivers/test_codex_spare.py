import asyncio

import pytest

from agentcore.drivers.codex_appserver import AppServerError
from agentcore.drivers.codex_spare import CodexSparePool as SparePool
from agentcore.drivers.codex_spare import SpareRecipe
from agentcore.drivers.warm_pool import MAX_BUILD_FAILURES, KeptSessions, fingerprint

pytestmark = pytest.mark.unit


class FakeClient:
    def __init__(self, thread_id, fail=False):
        self.thread_id = thread_id
        self.fail = fail
        self.alive = True
        self.aborted = False
        self.discarded = 0
        self.requests = []

    async def request(self, method, params, timeout=None):  # noqa: ASYNC109
        self.requests.append((method, params))
        if self.fail:
            raise AppServerError("thread/start: refused")
        return {"thread": {"id": self.thread_id}}

    def abort(self):
        self.aborted = True
        self.alive = False

    def discard_messages(self):
        self.discarded += 1


class FakeStarter:
    def __init__(self, *, fail_threads=False, fail_spawn=False):
        self.clients = []
        self.calls = []
        self.fail_threads = fail_threads
        self.fail_spawn = fail_spawn

    async def __call__(self, cmd, *, cwd, env):
        self.calls.append({"cmd": cmd, "cwd": cwd, "env": env})
        if self.fail_spawn:
            raise AppServerError("initialize: boom")
        client = FakeClient(f"thr_{len(self.clients)}", fail=self.fail_threads)
        self.clients.append(client)
        return client


class SlowFakeStarter:
    """Starter that waits for an event before completing, allowing control over build timing."""

    def __init__(self):
        self.clients = []
        self.calls = []
        self.events = []

    async def __call__(self, cmd, *, cwd, env):
        self.calls.append({"cmd": cmd, "cwd": cwd, "env": env})
        event = asyncio.Event()
        self.events.append(event)
        await event.wait()
        client = FakeClient(f"thr_{len(self.clients)}")
        self.clients.append(client)
        return client


def recipe(model="m"):
    params = {"model": model, "cwd": "/w"}
    return SpareRecipe(cmd=["codex", "app-server"], cwd="/w", env={"A": "1"},
                       thread_params=params, fingerprint=fingerprint(model))


def pool(starter, *, capacity=True, max_age=600.0):
    p = SparePool(starter, max_age=max_age)
    p.set_capacity_check(lambda: capacity)
    return p


def test_fingerprint_is_stable_and_sensitive():
    assert fingerprint("a", {"x": 1, "y": 2}) == fingerprint("a", {"y": 2, "x": 1})
    assert fingerprint("a") != fingerprint("b")


@pytest.mark.asyncio
async def test_refill_builds_a_spare_that_claim_returns():
    starter = FakeStarter()
    p = pool(starter)
    r = recipe()
    p.remember(r)
    p.refill()
    await p.ready()

    assert starter.calls == [{"cmd": r.cmd, "cwd": r.cwd, "env": r.env}]
    assert starter.clients[0].requests == [("thread/start", r.thread_params)]
    spare, reason = await p.claim(r.fingerprint)
    assert reason == "hit"
    assert spare.thread_id == "thr_0"
    assert await p.claim(r.fingerprint) == (None, "none")


@pytest.mark.asyncio
async def test_refill_needs_a_recipe_and_capacity():
    starter = FakeStarter()
    p = pool(starter)
    p.refill()
    full = pool(starter, capacity=False)
    full.remember(recipe())
    full.refill()
    unset = SparePool(starter)
    unset.remember(recipe())
    unset.refill()
    await asyncio.sleep(0)
    assert starter.calls == []


@pytest.mark.asyncio
async def test_only_one_spare_at_a_time():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe())
    p.refill()
    p.refill()
    await p.ready()
    p.refill()
    await p.ready()
    assert len(starter.calls) == 1


@pytest.mark.asyncio
async def test_claim_with_other_settings_drops_the_spare():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe("a"))
    p.refill()
    await p.ready()

    assert await p.claim(fingerprint("b")) == (None, "settings_changed")
    assert starter.clients[0].aborted


@pytest.mark.asyncio
async def test_claim_waits_for_a_spare_being_built():
    starter = FakeStarter()
    p = pool(starter)
    r = recipe()
    p.remember(r)
    p.refill()
    spare, reason = await p.claim(r.fingerprint)
    assert reason == "hit"
    assert spare.thread_id == "thr_0"


@pytest.mark.asyncio
async def test_claim_while_building_other_settings_cancels_the_build():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe("a"))
    p.refill()
    assert await p.claim(fingerprint("b")) == (None, "settings_changed")
    await p.ready()
    assert await p.claim(fingerprint("a")) == (None, "none")


@pytest.mark.asyncio
async def test_dead_spare_is_reported():
    starter = FakeStarter()
    p = pool(starter)
    r = recipe()
    p.remember(r)
    p.refill()
    await p.ready()
    starter.clients[0].alive = False
    assert await p.claim(r.fingerprint) == (None, "dead")


@pytest.mark.asyncio
async def test_failed_builds_stop_after_the_limit_until_settings_change():
    starter = FakeStarter(fail_threads=True)
    p = pool(starter)
    p.remember(recipe("a"))
    for _ in range(MAX_BUILD_FAILURES + 2):
        p.refill()
        await p.ready()
    assert len(starter.calls) == MAX_BUILD_FAILURES
    assert all(c.aborted for c in starter.clients)
    assert await p.claim(fingerprint("a")) == (None, "warming_failed")

    p.remember(recipe("b"))
    p.refill()
    await p.ready()
    assert len(starter.calls) == MAX_BUILD_FAILURES + 1


@pytest.mark.asyncio
async def test_failed_spawn_counts_as_a_failure():
    starter = FakeStarter(fail_spawn=True)
    p = pool(starter)
    p.remember(recipe())
    p.refill()
    await p.ready()
    assert await p.claim(recipe().fingerprint) == (None, "warming_failed")


@pytest.mark.asyncio
async def test_expired_spare_is_dropped_and_not_replaced():
    starter = FakeStarter()
    p = pool(starter, max_age=30.0)
    r = recipe()
    p.remember(r)
    p.refill()
    await p.ready()

    expiry = p._expiry
    assert expiry is not None
    assert expiry.when() - asyncio.get_running_loop().time() == pytest.approx(30.0, abs=1.0)
    expiry.cancel()
    p._expire()
    await asyncio.sleep(0)

    assert starter.clients[0].aborted
    assert len(starter.calls) == 1
    assert await p.claim(r.fingerprint) == (None, "none")


@pytest.mark.asyncio
async def test_claim_waiting_on_build_cancelled_by_other_settings():
    """A claim waiting on a cancelled build returns (None, reason) without raising."""
    starter = SlowFakeStarter()
    p = pool(starter)
    p.remember(recipe("a"))
    p.refill()

    # Create a claim task that will wait for the build
    async def claim_a():
        return await p.claim(fingerprint("a"))

    claim_task = asyncio.create_task(claim_a())
    await asyncio.sleep(0)  # Let the claim task start and wait on the build

    # Claim with different settings, which cancels the build
    result = await p.claim(fingerprint("b"))
    assert result == (None, "settings_changed")

    # The original claim task should get None without raising
    result = await claim_task
    assert result[0] is None
    assert result[1] in ("none", "warming_failed")


@pytest.mark.asyncio
async def test_claim_waiting_task_cancelled():
    """Cancelling a claim task while it waits on a build raises CancelledError."""
    starter = SlowFakeStarter()
    p = pool(starter)
    p.remember(recipe("a"))
    p.refill()

    # Create a claim task that will wait for the build
    async def claim_a():
        return await p.claim(fingerprint("a"))

    claim_task = asyncio.create_task(claim_a())
    await asyncio.sleep(0)  # Let the claim task start and wait on the build

    # Cancel the claim task
    claim_task.cancel()

    # It should raise CancelledError
    with pytest.raises(asyncio.CancelledError):
        await claim_task


@pytest.mark.asyncio
async def test_remember_none_turns_spares_off():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe())
    p.refill()
    await p.ready()
    p.remember(None)
    assert starter.clients[0].aborted
    p.refill()
    await asyncio.sleep(0)
    assert len(starter.calls) == 1


@pytest.mark.asyncio
async def test_close_stops_the_spare():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe())
    p.refill()
    await p.ready()
    await p.close()
    assert starter.clients[0].aborted
    p.refill()
    await asyncio.sleep(0)
    assert len(starter.calls) == 1


@pytest.mark.asyncio
async def test_nothing_is_built_after_close():
    starter = FakeStarter()
    p = pool(starter)
    p.remember(recipe())
    await p.close()

    p.remember(recipe("b"))
    p.refill()
    await p.ready()

    assert starter.calls == []
    assert await p.claim(fingerprint("b")) == (None, "none")


# Kept sessions


@pytest.mark.asyncio
async def test_kept_session_goes_back_to_the_same_session_and_thread():
    kept = KeptSessions()
    client = FakeClient("thr_a")
    assert kept.park("s1", "thr_a", "fp", client)

    assert kept.take("s1", "thr_a", "fp") == (client, "hit")
    assert client.discarded == 1
    assert not client.aborted
    assert kept.take("s1", "thr_a", "fp") == (None, "none")


@pytest.mark.asyncio
async def test_kept_session_is_never_handed_to_another_session():
    kept = KeptSessions()
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)

    assert kept.take("s2", "thr_a", "fp") == (None, "none")
    assert not client.aborted
    assert len(kept) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("thread_id", "fp"), [("thr_other", "fp"), ("thr_a", "fp_other")])
async def test_kept_session_with_another_thread_or_settings_is_stopped(thread_id, fp):
    kept = KeptSessions()
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)

    assert kept.take("s1", thread_id, fp) == (None, "settings_changed")
    assert client.aborted
    assert len(kept) == 0


@pytest.mark.asyncio
async def test_dead_kept_session_is_reported():
    kept = KeptSessions()
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)
    client.alive = False

    assert kept.take("s1", "thr_a", "fp") == (None, "dead")


@pytest.mark.asyncio
async def test_parking_a_session_again_stops_its_previous_app_server():
    kept = KeptSessions()
    first, second = FakeClient("thr_a"), FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", first)
    kept.park("s1", "thr_a", "fp", second)

    assert first.aborted
    assert kept.take("s1", "thr_a", "fp") == (second, "hit")


@pytest.mark.asyncio
async def test_the_oldest_kept_session_is_stopped_at_the_limit():
    kept = KeptSessions(limit=2)
    clients = [FakeClient(f"thr_{i}") for i in range(3)]
    for i, client in enumerate(clients):
        kept.park(f"s{i}", f"thr_{i}", "fp", client)

    assert clients[0].aborted
    assert not clients[1].aborted and not clients[2].aborted
    assert len(kept) == 2


@pytest.mark.asyncio
async def test_kept_session_is_stopped_after_its_time():
    kept = KeptSessions(keep_for=0.01)
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)

    await asyncio.sleep(0.05)

    assert client.aborted
    assert kept.take("s1", "thr_a", "fp") == (None, "none")


@pytest.mark.asyncio
async def test_a_taken_session_is_not_stopped_by_its_old_timer():
    kept = KeptSessions(keep_for=0.01)
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)
    kept.take("s1", "thr_a", "fp")

    await asyncio.sleep(0.05)

    assert not client.aborted


@pytest.mark.asyncio
async def test_close_stops_kept_sessions_and_keeps_no_more():
    kept = KeptSessions()
    client = FakeClient("thr_a")
    kept.park("s1", "thr_a", "fp", client)
    kept.close()

    assert client.aborted
    assert not kept.park("s2", "thr_b", "fp", FakeClient("thr_b"))


@pytest.mark.asyncio
async def test_a_dead_app_server_is_not_kept():
    client = FakeClient("thr_a")
    client.alive = False

    assert not KeptSessions().park("s1", "thr_a", "fp", client)
