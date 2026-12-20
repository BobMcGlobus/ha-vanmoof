"""Tests for locking, unlocking, and the state in between."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from custom_components.vanmoof import coordinator
from custom_components.vanmoof.lock import VanMoofLock
from custom_components.vanmoof.pymoof_vendor.clients.sx3 import LockState, SX3Client


def make_bike():
    entry = Mock(options={})
    entry.data = {
        coordinator.CONF_ADDRESS: "AA:BB:CC:DD:EE:FF",
        coordinator.CONF_KEY: "00" * 16,
        coordinator.CONF_USER_KEY_ID: 1,
    }
    with patch.object(coordinator.DataUpdateCoordinator, "__init__", return_value=None):
        bike = coordinator.VanMoofCoordinator(Mock(), entry)
    bike.hass = Mock()
    bike.async_request_refresh = AsyncMock()
    return bike


class LockCommandTests(unittest.IsolatedAsyncioTestCase):
    async def written_value(self, locked):
        """The raw byte that reaches the lock characteristic."""
        bike = make_bike()
        sx3 = SX3Client(Mock(), "00" * 16, 1)
        sx3._write = AsyncMock()

        async def run(action):
            return await action(sx3)

        bike._with_client = run
        await bike.async_set_lock(locked=locked)
        bike.async_request_refresh.assert_awaited_once()
        characteristic, data = sx3._write.await_args.args
        self.assertEqual(characteristic.name, "LOCK_STATE")
        return data

    async def test_lock_writes_1_and_unlock_writes_2(self):
        self.assertEqual(await self.written_value(locked=True), [1])
        # 0 only wakes the bike; it stays locked.
        self.assertEqual(await self.written_value(locked=False), [2])


class LockEntityTests(unittest.TestCase):
    def test_bike_counts_as_locked_until_it_reports_unlocked(self):
        for state, locked, unlocking in (
            (LockState.LOCKED, True, False),
            (LockState.AWAITING_UNLOCK, True, True),
            (LockState.UNLOCKED, False, False),
        ):
            with self.subTest(state=state):
                entity = VanMoofLock.__new__(VanMoofLock)
                entity.coordinator = Mock(data=SimpleNamespace(lock_state=state))
                self.assertIs(entity.is_locked, locked)
                self.assertIs(entity.is_unlocking, unlocking)


class UnlockRecheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cancel = Mock()
        patcher = patch.object(
            coordinator, "async_call_later", return_value=self.cancel
        )
        self.call_later = patcher.start()
        self.addCleanup(patcher.stop)
        self.bike = make_bike()

    async def test_settled_states_schedule_nothing(self):
        for state in (LockState.LOCKED, LockState.UNLOCKED):
            self.bike._async_schedule_unlock_recheck(state)
        self.call_later.assert_not_called()

    async def test_unlocking_polls_again_but_not_forever(self):
        for _ in range(10):
            self.bike._async_schedule_unlock_recheck(LockState.AWAITING_UNLOCK)
            if self.bike._cancel_unlock_recheck is not None:
                await self.call_later.call_args.args[2](None)
        self.assertEqual(
            self.call_later.call_count, coordinator._MAX_UNLOCK_RECHECKS
        )
        self.assertEqual(
            self.bike.async_request_refresh.await_count,
            coordinator._MAX_UNLOCK_RECHECKS,
        )

        # Once settled, the next unlock gets its full set of rechecks again.
        self.bike._async_schedule_unlock_recheck(LockState.UNLOCKED)
        self.bike._async_schedule_unlock_recheck(LockState.AWAITING_UNLOCK)
        self.assertEqual(
            self.call_later.call_count, coordinator._MAX_UNLOCK_RECHECKS + 1
        )

    async def test_pending_recheck_is_cancelled_on_unload(self):
        self.bike._async_schedule_unlock_recheck(LockState.AWAITING_UNLOCK)
        on_unload = self.bike.entry.async_on_unload.call_args.args[0]
        on_unload()
        self.cancel.assert_called_once()
