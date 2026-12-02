from datetime import UTC, datetime, timedelta

from aiogram import F, Router
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from src.bot.keyboards import MAIN_MENU_REPORT, PERIODS, period_kb
from src.excel_report import MSK, build_workbook, load_rows
from src.storage.db import get_session

router = Router()

_PERIOD_DELTAS = {
    "day": timedelta(days=1),
    "week": timedelta(days=7),
    "month": timedelta(days=30),
}


@router.message(lambda m: m.text == MAIN_MENU_REPORT)
async def ask_report_period(message: Message) -> None:
    await message.answer("За какой период выгрузить вакансии?", reply_markup=period_kb())


@router.callback_query(F.data.startswith("period:"))
async def send_report(callback: CallbackQuery) -> None:
    period = callback.data.removeprefix("period:")
    delta = _PERIOD_DELTAS.get(period)
    if delta is None:
        await callback.answer("Неизвестный период.", show_alert=True)
        return

    since = datetime.now(UTC) - delta

    async with get_session() as session:
        rows = await load_rows(session, callback.from_user.id, since)

    await callback.message.edit_reply_markup(reply_markup=None)

    if not rows:
        await callback.message.answer(f"За «{PERIODS[period]}» вакансий не найдено.")
        await callback.answer()
        return

    filename = f"vacancies_{period}_{datetime.now(MSK):%Y%m%d}.xlsx"
    await callback.message.answer_document(
        BufferedInputFile(build_workbook(rows), filename=filename),
        caption=f"«{PERIODS[period]}»: {len(rows)} вакансий, с проверкой надёжности",
    )
    await callback.answer()
