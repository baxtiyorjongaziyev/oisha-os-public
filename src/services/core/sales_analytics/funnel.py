"""Sales pipeline totals and wins in the preceding seven days."""
from .scorecard import amount, number, stamp


class PipelineFunnelMixin:
    def generate_pipeline_funnel(self, report):
        team = report["team"]
        share = team["won"] / team["total"]
        return "\n".join((
            "<b>Sotuv voronkasi</b>", stamp(report),
            f"Jami bitimlar — {team['total']}",
            f"Ochiq — {team['open']} · Yutilgan — {team['won']} · Yoʻqotilgan — {team['lost']}",
            f"Jami bitimlarda yutuqlar ulushi — {share:.1%}",
            f"Oxirgi 7 kunda yutilgan — {number(team['week_won'])}",
            f"Shu davrdagi yutuqlar qiymati — {amount(report, 'week')}",
            f"Yutilgan, yopilish vaqti nomaʼlum — {team['unknown_closed']}",
            "Bitim qiymati tushumdan farq qilishi mumkin.",
        ))
