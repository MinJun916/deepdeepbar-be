from datetime import date, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.crud.store_setting_crud import claim_auto_close_crud
from app.models.store_setting_model import GLOBAL_STORE_SCOPE, StoreSetting


class AutoCloseClaimTests(IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        StoreSetting.__table__.create(engine)
        self.session = self.enterContext(Session(engine))
        self.db = AsyncMock(spec=AsyncSession)
        self.db.execute.side_effect = self.session.execute
        self.db.commit.side_effect = self.session.commit

    async def test_claim_advances_date_once_without_updating_order_mode_timestamp(self):
        day = date(2026, 12, 23)
        previous_day = date(2026, 12, 22)
        updated_at = datetime(2026, 12, 1)
        setting = StoreSetting(
            scope=GLOBAL_STORE_SCOPE, is_order_enabled=False, updated_at=updated_at
        )
        other_setting = StoreSetting(scope="other")
        self.session.add_all([setting, other_setting])
        self.session.commit()

        self.assertTrue(await claim_auto_close_crud(self.db, previous_day))
        self.assertTrue(await claim_auto_close_crud(self.db, day))
        self.assertFalse(await claim_auto_close_crud(self.db, day))
        self.assertFalse(await claim_auto_close_crud(self.db, previous_day))

        self.assertEqual(setting.last_auto_close_date, day)
        self.assertEqual(setting.updated_at, updated_at)
        self.assertFalse(setting.is_order_enabled)
        self.assertIsNone(other_setting.last_auto_close_date)

    async def test_deleted_global_setting_cannot_be_claimed(self):
        setting = StoreSetting(
            scope=GLOBAL_STORE_SCOPE, deleted_at=datetime(2026, 12, 1)
        )
        self.session.add(setting)
        self.session.commit()

        self.assertFalse(await claim_auto_close_crud(self.db, date(2026, 12, 23)))
        self.assertIsNone(setting.last_auto_close_date)
