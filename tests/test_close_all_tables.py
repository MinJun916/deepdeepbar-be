from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.database.connection import get_db
from app.dependencies.auth_dependency import get_current_user
from app.main import app
from app.models import Order, TableSession
from app.models.user_model import UserRole
from app.services import close_all_tables_service as batch
from app.services import discord_table_session_notification_service as table_discord

CHECKOUT_URL = "/table-sessions/checkout-all"
ORDER_MODE_URL = "/store-settings/order-mode"


class CloseAllTablesTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMock(spec=AsyncSession)
        self.admin_id = uuid4()
        self.enterContext(
            patch.dict(app.dependency_overrides, {get_db: lambda: self.db})
        )
        self.client = await self.enterAsyncContext(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )
        self.targets = self.patch_batch(
            "find_closing_targets_crud", return_value=([], [])
        )
        self.register = self.patch_batch("update_order_pos_registration")
        self.checkout = self.patch_batch("checkout_table_session")
        self.get_order = self.patch_batch("get_order")
        self.get_table = self.patch_batch("find_table_session_by_id_crud")
        self.enterContext(patch.object(batch.asyncio, "sleep"))

    def patch_batch(self, name, **kwargs):
        return self.enterContext(patch.object(batch, name, **kwargs))

    def authenticate(self, role=UserRole.admin):
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=self.admin_id, role=role
        )

    def assert_summary(
        self, response, *, orders=0, sessions=0, discord=0, failed_session=None
    ):
        failed_sessions = [] if failed_session is None else [str(failed_session)]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "orders": {"succeeded": orders, "failed_ids": []},
                "sessions": {"succeeded": sessions, "failed_ids": []},
                "discord": {
                    "succeeded": discord,
                    "failed_orders": [],
                    "failed_sessions": failed_sessions,
                },
            },
        )

    async def test_routes_require_admin(self):
        urls = [CHECKOUT_URL, f"{CHECKOUT_URL}/discord/order/{uuid4()}"]
        for url in urls:
            self.assertEqual((await self.client.post(url)).status_code, 401)

        self.authenticate(UserRole.staff)
        for url in urls:
            self.assertEqual((await self.client.post(url)).status_code, 403)

        self.targets.assert_not_awaited()
        self.get_order.assert_not_awaited()

    async def test_checkout_updates_orders_first_in_both_order_modes(self):
        self.authenticate()
        order = Order(id=uuid4())
        table = TableSession(id=uuid4(), table_number=1)
        admin_session = TableSession(id=uuid4())
        self.targets.return_value = ([table.id, admin_session.id], [order.id])
        self.register.return_value = self.get_order.return_value = order
        self.get_table.return_value = table
        sync_order = self.patch_batch("sync_discord_order_message")
        sync_table = self.patch_batch(
            "sync_discord_table_session_message", return_value=True
        )

        operations = Mock()
        operations.attach_mock(self.register, "register")
        operations.attach_mock(self.checkout, "checkout")
        operations.attach_mock(sync_order, "sync_order")
        operations.attach_mock(sync_table, "sync_table")

        for mode in (False, True):
            with self.subTest(is_order_enabled=mode):
                setting = SimpleNamespace(
                    is_order_enabled=mode, updated_at=datetime.now(timezone.utc)
                )
                self.db.execute.return_value = Mock(
                    scalar_one_or_none=Mock(return_value=setting)
                )
                before = await self.client.get(ORDER_MODE_URL)
                self.db.reset_mock()
                operations.reset_mock()
                self.get_table.reset_mock()
                self.checkout.side_effect = [table, admin_session]
                sync_order.side_effect = [TimeoutError(), True]

                response = await self.client.post(CHECKOUT_URL)

                self.assert_summary(response, orders=1, sessions=2, discord=2)
                self.assertEqual(
                    operations.mock_calls[:3],
                    [
                        call.register(
                            self.db, order.id, True, sync_discord_message=False
                        ),
                        call.checkout(
                            self.db, table.id, self.admin_id, sync_discord_message=False
                        ),
                        call.checkout(
                            self.db,
                            admin_session.id,
                            self.admin_id,
                            sync_discord_message=False,
                        ),
                    ],
                )
                self.get_table.assert_awaited_once_with(self.db, table.id)
                self.assertEqual(sync_order.await_args_list, [call(self.db, order)] * 2)
                sync_table.assert_awaited_once_with(self.db, table)
                self.db.execute.assert_not_awaited()

                after = await self.client.get(ORDER_MODE_URL)
                self.assertEqual(before.status_code, 200)
                self.assertEqual(after.status_code, 200)
                self.assertIs(before.json()["is_order_enabled"], mode)
                self.assertEqual(after.json(), before.json())

    async def test_checkout_rolls_back_conflict_and_reports_missing_discord_message(
        self,
    ):
        self.authenticate()
        conflict_id = uuid4()
        table = TableSession(id=uuid4(), table_number=2)
        self.targets.return_value = ([conflict_id, table.id], [])
        self.checkout.side_effect = [AppError(409, "미등록 주문"), table]
        self.get_table.return_value = table
        self.enterContext(
            patch.object(
                table_discord,
                "find_discord_table_session_notification_crud",
                return_value=SimpleNamespace(discord_message_id=None),
            )
        )
        edit_message = self.enterContext(
            patch.object(table_discord, "edit_table_session_discord_message")
        )
        operations = Mock()
        operations.attach_mock(self.checkout, "checkout")
        operations.attach_mock(self.db.rollback, "rollback")

        response = await self.client.post(CHECKOUT_URL)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "orders": {"succeeded": 0, "failed_ids": []},
                "sessions": {"succeeded": 1, "failed_ids": [str(conflict_id)]},
                "discord": {
                    "succeeded": 0,
                    "failed_orders": [],
                    "failed_sessions": [str(table.id)],
                },
            },
        )
        self.assertEqual(
            operations.mock_calls[:3],
            [
                call.checkout(
                    self.db, conflict_id, self.admin_id, sync_discord_message=False
                ),
                call.rollback(),
                call.checkout(
                    self.db, table.id, self.admin_id, sync_discord_message=False
                ),
            ],
        )
        self.assertEqual(self.get_table.await_args_list, [call(self.db, table.id)] * 2)
        edit_message.assert_not_awaited()

    async def test_discord_retry_only_syncs_the_requested_record(self):
        self.authenticate()
        order = Order(id=uuid4())
        table = TableSession(id=uuid4(), table_number=3)
        self.get_order.return_value = order
        self.get_table.return_value = table
        sync_order = self.patch_batch("sync_discord_order_message", return_value=True)
        sync_table = self.patch_batch(
            "sync_discord_table_session_message", return_value=True
        )

        response = await self.client.post(f"{CHECKOUT_URL}/discord/order/{order.id}")

        self.assert_summary(response, discord=1)
        self.get_table.assert_not_awaited()
        sync_table.assert_not_awaited()

        response = await self.client.post(f"{CHECKOUT_URL}/discord/session/{table.id}")

        self.assert_summary(response, discord=1)
        self.targets.assert_not_awaited()
        self.register.assert_not_awaited()
        self.checkout.assert_not_awaited()
        self.get_order.assert_awaited_once_with(self.db, order.id)
        self.get_table.assert_awaited_once_with(self.db, table.id)
        sync_order.assert_awaited_once_with(self.db, order)
        sync_table.assert_awaited_once_with(self.db, table)

    async def test_discord_budget_returns_unprocessed_ids(self):
        order_id, session_id = uuid4(), uuid4()
        with patch.object(batch, "DISCORD_SYNC_BUDGET_SECONDS", 0):
            result = await batch.sync_closing_messages(
                self.db, [("order", order_id), ("session", session_id)]
            )
        self.assertEqual(result.failed_orders, [order_id])
        self.assertEqual(result.failed_sessions, [session_id])
        self.db.execute.assert_not_awaited()
