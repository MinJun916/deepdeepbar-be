import asyncio
from collections import deque
from time import monotonic
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.discord_bot_client import (
    ClosingDiscordRateLimit,
    DiscordRateLimitError,
)
from app.core.config import settings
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
AUTO_CLOSE_DISCORD_SYNC_BUDGET_SECONDS = 300
DISCORD_RATE_LIMIT_RETRIES = 3
MessageKind = Literal["order", "session"]


async def sync_closing_messages(
    db: AsyncSession,
    messages: list[tuple[MessageKind, UUID]],
    *,
    auto_close: bool = False,
) -> DiscordClosingResult:
    result = DiscordClosingResult()
    budget = (
        AUTO_CLOSE_DISCORD_SYNC_BUDGET_SECONDS
        if auto_close
        else DISCORD_SYNC_BUDGET_SECONDS
    )
    deadline = monotonic() + budget
    rate_limit = ClosingDiscordRateLimit()
    channels = {
        "order": settings.discord_order_channel_id,
        "session": settings.discord_table_channel_id,
    }
    # 일반 오류 재시도와 Discord 요청 제한 재시도는 메시지별로 따로 센다.
    failures = {"order": result.failed_orders, "session": result.failed_sessions}
    pending = deque((kind, uid, 0, 0.0) for kind, uid in messages)
    while pending:
        kind, record_id, retries, retry_at = pending.popleft()
        now = monotonic()
        delay = max(rate_limit.delay(channels[kind]), retry_at - now)
        if now + delay < deadline:
            if delay:
                await asyncio.sleep(delay)
            try:
                async with asyncio.timeout(deadline - monotonic()):
                    if await sync_closing_message(db, kind, record_id, rate_limit):
                        result.succeeded += 1
                        continue
            except DiscordRateLimitError:
                if retries < DISCORD_RATE_LIMIT_RETRIES:
                    pending.append((kind, record_id, retries + 1, retry_at))
                    continue
                logger.warning(
                    "closing_discord_rate_limit_exhausted", kind=kind, id=str(record_id)
                )
                failures[kind].append(record_id)
                continue
            except Exception:
                logger.exception(
                    "closing_discord_sync_failed", kind=kind, id=str(record_id)
                )
            finally:
                # Discord 대기 전에 읽기 트랜잭션을 끝낸다.
                await db.rollback()
            if not retry_at:
                pending.append((kind, record_id, retries, monotonic() + 2))
                continue

        failures[kind].append(record_id)

    return result


async def sync_closing_message(
    db: AsyncSession,
    kind: MessageKind,
    record_id: UUID,
    rate_limit: ClosingDiscordRateLimit,
) -> bool:
    if kind == "order":
        order = await get_order(db, record_id)
        return await sync_discord_order_message(
            db, order, closing_rate_limit=rate_limit
        )

    table = await find_table_session_by_id_crud(db, record_id)
    return (
        table is not None
        and table.table_number is not None
        and await sync_discord_table_session_message(
            db, table, closing_rate_limit=rate_limit
        )
    )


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

    result.discord = await sync_closing_messages(
        db, messages, auto_close=admin_id is None
    )
    return result
