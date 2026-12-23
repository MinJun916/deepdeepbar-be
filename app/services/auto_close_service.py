import asyncio
from datetime import datetime, timedelta, timezone

from app.clients.discord_bot_client import create_discord_message
from app.core.config import settings
from app.core.logger import logger
from app.crud.store_setting_crud import claim_auto_close_crud
from app.database.connection import AsyncSessionLocal
from app.services.close_all_tables_service import close_all_tables

KST = timezone(timedelta(hours=9))


async def send_auto_close_report(content: str) -> None:
    channel_id = settings.discord_auto_close_channel_id
    if not channel_id:
        return
    try:
        await create_discord_message(
            channel_id, {"content": content, "allowed_mentions": {"parse": []}}
        )
    except Exception:
        logger.exception("auto_close_report_failed")


async def run_auto_close_if_due(now: datetime) -> None:
    local = now.astimezone(KST)
    if (local.hour, local.minute) != (10, 0):
        return

    async with AsyncSessionLocal() as db:
        if not await claim_auto_close_crud(db, local.date()):
            return
        day = local.date() - timedelta(days=1)
        try:
            result = await close_all_tables(db, admin_id=None)
        except Exception:
            await send_auto_close_report(f"**❌ {day:%Y.%m.%d} 일괄 마감 중단**")
            raise

    logger.info("auto_close_completed", **result.model_dump(mode="json"))
    failures = (
        len(result.orders.failed_ids)
        + len(result.sessions.failed_ids)
        + len(result.discord.failed_orders)
        + len(result.discord.failed_sessions)
    )
    icon = "⚠️" if failures else "✅"
    await send_auto_close_report(
        f"**{icon} {day:%Y.%m.%d} 일괄 마감 완료**\n"
        f"🧾 포스 등록 {result.orders.succeeded}건\n"
        f"🪑 테이블 체크아웃 {result.sessions.succeeded}건\n"
        f"💬 Discord 메시지 갱신 {result.discord.succeeded}건\n"
        f"❌ 실패 {failures}건"
    )


async def run_auto_close_scheduler() -> None:
    while True:
        try:
            await run_auto_close_if_due(datetime.now(KST))
        except Exception:
            logger.exception("auto_close_failed")
        now = datetime.now(KST)
        await asyncio.sleep(60 - now.second - now.microsecond / 1_000_000)
