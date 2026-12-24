"""A CRM update is not evidence of customer contact."""
from .scorecard import stamp


class StagnationAlertMixin:
    def generate_stagnation_alert(self, report):
        team = report["team"]
        if not (team["idle24"] or team["unknown_updated"]):
            return ""
        return "\n".join((
            "<b>Ochiq bitimlar · CRM yangilanishi</b>", stamp(report),
            f"Kamida 24 soat yangilanmagan — {team['idle24']}",
            f"Shundan kamida 72 soat — {team['idle72']}",
            f"Yangilanish vaqti nomaʼlum — {team['unknown_updated']}",
            "Bu vaqt mijoz bilan oxirgi muloqotni koʻrsatmaydi.",
        ))
