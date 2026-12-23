from datetime import date

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.status_code import INTERNAL_SERVER_ERROR
from app.core.exceptions import AppError
from app.models.base_model import get_utc_now
from app.models.store_setting_model import GLOBAL_STORE_SCOPE, StoreSetting


def require_store_setting(setting: StoreSetting | None) -> StoreSetting:
    if setting is None:
        raise AppError(
            status_code=INTERNAL_SERVER_ERROR,
            message="매장 운영 설정을 찾을 수 없습니다.",
        )

    return setting


async def find_store_setting_crud(db: AsyncSession) -> StoreSetting:
    result = await db.execute(
        select(StoreSetting).where(
            StoreSetting.scope == GLOBAL_STORE_SCOPE,
            StoreSetting.deleted_at.is_(None),
        )
    )
    return require_store_setting(result.scalar_one_or_none())


async def find_store_setting_for_order_crud(db: AsyncSession) -> StoreSetting:
    result = await db.execute(
        select(StoreSetting)
        .where(
            StoreSetting.scope == GLOBAL_STORE_SCOPE,
            StoreSetting.deleted_at.is_(None),
        )
        .with_for_update(read=True)
    )
    return require_store_setting(result.scalar_one_or_none())


async def claim_auto_close_crud(db: AsyncSession, day: date) -> bool:
    try:
        result = await db.execute(
            update(StoreSetting)
            .where(
                StoreSetting.scope == GLOBAL_STORE_SCOPE,
                StoreSetting.deleted_at.is_(None),
                or_(
                    StoreSetting.last_auto_close_date.is_(None),
                    StoreSetting.last_auto_close_date < day,
                ),
            )
            # 자동 마감 실행 기록은 주문 모드의 수정 시각에 영향을 주지 않는다.
            .values(last_auto_close_date=day, updated_at=StoreSetting.updated_at)
            .returning(StoreSetting.id)
        )
        claimed = result.scalar_one_or_none() is not None
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return claimed


async def update_order_mode_crud(
    db: AsyncSession,
    is_order_enabled: bool,
) -> StoreSetting:
    result = await db.execute(
        select(StoreSetting)
        .where(
            StoreSetting.scope == GLOBAL_STORE_SCOPE,
            StoreSetting.deleted_at.is_(None),
        )
        .with_for_update()
    )
    setting = require_store_setting(result.scalar_one_or_none())

    if setting.is_order_enabled == is_order_enabled:
        await db.commit()
        return setting

    setting.is_order_enabled = is_order_enabled
    setting.updated_at = get_utc_now()

    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return setting
