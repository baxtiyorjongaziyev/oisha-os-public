"""Shared reports contain team aggregates only."""
from datetime import datetime

from .snapshot import TASHKENT


def stamp(report):
    covered = datetime.fromtimestamp(report["covered_until"], TASHKENT)
    as_of = datetime.fromtimestamp(report["as_of"], TASHKENT)
    return (f"Oisha CRM · {as_of:%d.%m.%Y %H:%M} (Toshkent)\n"
            f"Sinxronlash qamrovi {covered:%d.%m %H:%M} gacha")


def number(value):
    return "nomaʼlum" if value is None else f"{value:,}".replace(",", " ")


def amount(report, period):
    value = report["team"][period + "_value"]
    return "nomaʼlum" if value is None else f"{number(value)} {report['currency']}"


class ManagerScorecardMixin:
    def generate_manager_scorecard(self, report):
        team = report["team"]
        return "\n".join((
            "<b>Sotuv jamoasi · kunlik hisobot</b>", stamp(report),
            f"Ochiq bitimlar — {team['open']}",
            f"Bugun yangilangan ochiq bitimlar — {team['today_updated']}",
            f"Yangilanish vaqti nomaʼlum — {team['unknown_updated']}",
            f"Bugun yutilgan bitimlar — {number(team['today_won'])}",
            f"Oy boshidan yutilgan bitimlar — {number(team['month_won'])}",
            f"Shu oydagi yutuqlar qiymati — {amount(report, 'month')}",
            f"Yutilgan, yopilish vaqti nomaʼlum — {team['unknown_closed']}",
            "Bitim qiymati tushumdan farq qilishi mumkin.",
        ))
