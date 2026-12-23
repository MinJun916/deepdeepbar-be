import asyncio
from time import monotonic
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import logger
from app.crud.table_session_crud import (
    find_closing_targets_crud,
    find_table_session_by_id_crud,
)
from app.schemas.table_session_schema import (
    CloseAllTablesResponse,
    DiscordClosingResult,
)
from app.services.discord_order_notification_service import sync_discord_order_message
from app.services.discord_table_session_notification_service import (
    sync_discord_table_session_message,
)
from app.services.order_service import get_order, update_order_pos_registration
from app.services.table_session_service import checkout_table_session

DISCORD_SYNC_BUDGET_SECONDS = 20
MessageKind = Literal["order", "session"]


async def sync_closing_messages(
    db: AsyncSession,
    messages: list[tuple[MessageKind, UUID]],
) -> DiscordClosingResult:
    result = DiscordClosingResult()
    deadline = monotonic() + DISCORD_SYNC_BUDGET_SECONDS
    pending = messages
    for attempt in range(2):
        failed = []
        for index, (kind, record_id) in enumerate(pending):
            # 외부 응답이 지연되면 남은 ID를 반환해 개별 재시도를 허용한다.
            if monotonic() >= deadline:
                failed.extend(pending[index:])
                break
            try:
                if kind == "order":
                    order = await get_order(db, record_id)
                    synced = await sync_discord_order_message(db, order)
                else:
                    table = await find_table_session_by_id_crud(db, record_id)
                    synced = (
                        table is not None
                        and table.table_number is not None
                        and await sync_discord_table_session_message(db, table)
                    )
                if synced:
                    result.succeeded += 1
                    continue
            except Exception:
                logger.exception(
                    "closing_discord_sync_failed", kind=kind, id=str(record_id)
                )
            finally:
                # 다음 메시지 조회와 재시도 대기 전에 읽기 트랜잭션을 끝낸다.
                await db.rollback()
            failed.append((kind, record_id))
        pending = failed
        if not pending:
            return result
        if attempt == 0:
            if monotonic() + 2 >= deadline:
                break
            await asyncio.sleep(2)

    for kind, record_id in pending:
        if kind == "order":
            result.failed_orders.append(record_id)
        else:
            result.failed_sessions.append(record_id)
    return result


async def close_all_tables(
    db: AsyncSession, admin_id: UUID | None
) -> CloseAllTablesResponse:
    session_ids, order_ids = await find_closing_targets_crud(db)
    result = CloseAllTablesResponse()
    messages: list[tuple[MessageKind, UUID]] = []

    for order_id in order_ids:
        try:
            await update_order_pos_registration(
                db, order_id, True, sync_discord_message=False
            )
        except Exception:
            await db.rollback()
            logger.exception("closing_order_failed", order_id=str(order_id))
            result.orders.failed_ids.append(order_id)
            continue
        result.orders.succeeded += 1
        messages.append(("order", order_id))

    for session_id in session_ids:
        try:
            table = await checkout_table_session(
                db, session_id, admin_id, sync_discord_message=False
            )
        except Exception:
            await db.rollback()
            logger.exception("closing_checkout_failed", session_id=str(session_id))
            result.sessions.failed_ids.append(session_id)
            continue
        result.sessions.succeeded += 1
        if table.table_number is not None:
            messages.append(("session", session_id))

    result.discord = await sync_closing_messages(db, messages)
    return result
