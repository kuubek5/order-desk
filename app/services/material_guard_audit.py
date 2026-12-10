"""Звірка сторожа матеріалу на проді (MCP `kmill_material_guard`, 10.12.26).

Три питання власника (09.12.26: «звірка кольору й матеріалу мусить працювати
дуже чітко»): чи журнали Sum3D справді доходять до сторожа; які програми він
НЕ може звірити (назва без диска, а проєкту в журналі немає); які картки він
показав би за останні дні — тим самим кодом, що й черга (`material_guard`),
лише з ширшим вікном. Самі картки ніде не зберігаються, тож «показав» —
це повтор обчислення плюс «Погоджено» з бази й рядки «картка» в лозі.

Лише читання. Імен файлів STL немає; клієнт — як у `kmill_disc_check`.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MaterialGuardAck, User
from app.services import disc_check, disc_history
from app.services import material_guard as mg

# Для покриття беремо глибший хвіст, ніж сторож (той читає добу).
AUDIT_TAIL_BYTES = 8 * 1024 * 1024


def _journals(db: Session, now: datetime) -> tuple[list[dict[str, Any]], list[Any], list[Any]]:
    """Опис кожного журналу + завдання з хвоста сторожа (1 МБ) і з глибшого."""
    out: list[dict[str, Any]] = []
    guard_jobs: list[Any] = []
    deep_jobs: list[Any] = []
    for path in disc_history.files(db):
        row: dict[str, Any] = {"тека": os.path.dirname(path)}
        started = time.perf_counter()
        try:
            tail = disc_history.read_tail(path, mg.SUM3D_TAIL_BYTES)
            deep = disc_history.read_tail(path, AUDIT_TAIL_BYTES)
        except OSError as exc:
            row["помилка"] = str(exc)
            out.append(row)
            continue
        row["читання_мс"] = round((time.perf_counter() - started) * 1000)
        row["завдань_у_хвості_сторожа"] = len(tail)
        if tail:
            first, last = min(j.at for j in tail), max(j.at for j in tail)
            row["хвіст_сторожа_від"] = first.isoformat(sep=" ", timespec="minutes")
            row["останній_запис"] = last.isoformat(sep=" ", timespec="minutes")
            # Сторож дивиться добу: хвіст мусить сягати далі, інакше частина доби випадає.
            row["хвіст_покриває_добу"] = first <= now - timedelta(hours=mg.RECENT_HOURS) or len(tail) == len(deep)
        guard_jobs += tail
        deep_jobs += deep
        out.append(row)
    return out, sorted(guard_jobs, key=lambda j: j.at), deep_jobs


def _coverage(db: Session, since: datetime, deep_jobs: list[Any], limit: int) -> dict[str, Any]:
    """Програми з верстатів: скільки звірюється за назвою, скільки — лише через
    журнал Sum3D, а скільки не звірюється НІЯК (ні диска в назві, ні проєкту)."""
    projects = {j.project for j in disc_history.choices(deep_jobs) if j.project and j.blank and j.items > 0}
    names = mg._machine_names(db)
    per: dict[str, dict[str, int]] = {}
    missed: list[dict[str, Any]] = []
    for host, iso, first in sorted(disc_check.programs_seen(db, since), key=lambda r: r[2]):
        machine = names.get(host, host)
        row = per.setdefault(machine, {"програм": 0, "диск_у_назві": 0, "через_журнал_Sum3D": 0,
                                       "не_звіряється": 0})
        row["програм"] += 1
        if disc_check.program_disc(iso) is not None:
            row["диск_у_назві"] += 1
            continue
        found = disc_history._PROJECT_RE.search(iso)
        if found and found.group(0) in projects:
            row["через_журнал_Sum3D"] += 1
            continue
        row["не_звіряється"] += 1
        if len(missed) < limit:
            missed.append({"верстат": machine, "програма": iso,
                           "коли": first.isoformat(sep=" ", timespec="minutes"),
                           "чому": "проєкту немає в журналах Sum3D" if found else "у назві ні диска, ні дати_часу"})
    total = {k: sum(r[k] for r in per.values()) for k in ("програм", "диск_у_назві", "через_журнал_Sum3D", "не_звіряється")}
    return {"усього": total, "по_верстатах": per, "не_звіряються": missed}


def _pairs(db: Session, now: datetime, hours: float, deep_jobs: list[Any], limit: int) -> dict[str, Any]:
    """Пари «програма ↔ робота» за період, як їх бачить сторож: скільки звірено
    повністю, а де матеріал чи колір НЕ порівняно (нерозібрано з одного боку) —
    тиха діра, бо картки там не буде ніколи."""
    from app import material_match

    counts = {"програм": 0, "без_роботи": 0, "пар": 0, "звірено_матеріал": 0, "звірено_колір": 0,
              "матеріал_не_порівняно": 0, "колір_не_порівняно": 0}
    gaps: list[dict[str, Any]] = []
    for program in mg.recent_programs(db, now, sum3d_jobs=deep_jobs, hours=hours):
        disc = disc_check.program_disc(program)
        if disc is None:
            continue
        counts["програм"] += 1
        orders = mg.orders_on_day(db, disc)
        if not orders:
            counts["без_роботи"] += 1
            continue
        for order in orders:
            counts["пар"] += 1
            verdict = disc_check.compare(disc, order)
            for what, key in (("матеріал", "матеріал"), ("колір", "колір")):
                if what in verdict.skipped:
                    counts[f"{key}_не_порівняно"] += 1
                    if len(gaps) < limit:
                        side = []
                        if what == "матеріал":
                            if not disc.family:
                                side.append("диск")
                            if not disc_check.order_family(order):
                                side.append("робота")
                        else:
                            if not disc.shades:
                                side.append("диск")
                            if not material_match.shades(order.material_color):
                                side.append("робота")
                        gaps.append({"що": what, "не_розібрано": "/".join(side) or "?", "робота": order.id,
                                     "замовлено": order.material_color, "диск": disc.head, "програма": program})
                else:
                    counts[f"звірено_{key}"] += 1
    return {**counts, "приклади_не_порівняно": gaps}


def _card(alert: mg.Alert, acked: dict[int, tuple[str, str]],
          disc_acked: frozenset[tuple[str, str]] = frozenset()) -> dict[str, Any]:
    out: dict[str, Any] = {
        "шар": "диск" if alert.layer == mg.LAYER_DISC else "лист",
        "робота": alert.order_id, "клієнт_чи_наряд": alert.client, "кількість": alert.quantity,
        "замовлено": alert.ordered, "фактично": alert.actual, "причини": alert.reasons,
        "де": alert.where or "лист", "програма": alert.program or None,
        "коли": alert.seen_at.isoformat(sep=" ", timespec="minutes") if alert.seen_at else None,
    }
    if alert.order_id in acked:
        out["погоджено"] = {"хто": acked[alert.order_id][0], "коли": acked[alert.order_id][1]}
    elif (alert.layer, f"{alert.disc_family}|{alert.disc_key}") in disc_acked:
        out["погоджено"] = {"весь_диск": alert.disc_ack}
    return out


def audit(db: Session, days: int = 3, limit: int = 40) -> dict[str, Any]:
    now = datetime.now()
    since = now - timedelta(days=days)
    journals, guard_jobs, deep_jobs = _journals(db, now)

    users = {u.id: u.username for u in db.scalars(select(User)).all()}
    acks = db.scalars(select(MaterialGuardAck).order_by(MaterialGuardAck.created_at.desc())).all()
    acked = {a.order_id: (users.get(a.operator_id or 0, "?"), a.created_at.isoformat(sep=" ", timespec="minutes"))
             for a in acks if a.order_id is not None}

    disc_acked = frozenset(mg._acked(db)[1])
    hours = days * 24
    started = time.perf_counter()
    current = mg._filter(db, mg.compute(db, now, sum3d_jobs=guard_jobs))
    timing = dict(mg._last_timing)
    timing["разом_з_погодженими_мс"] = round((time.perf_counter() - started) * 1000)

    replay = mg.disc_alerts(db, now, sum3d_jobs=deep_jobs, hours=hours) + mg.letter_alerts(db, now, hours=hours)
    seen: dict[str, mg.Alert] = {}
    for alert in sorted(replay, key=lambda a: a.seen_at or datetime.min):
        seen.setdefault(alert.key, alert)
    cards = sorted(seen.values(), key=lambda a: a.seen_at or datetime.min, reverse=True)

    on = [u for u in db.scalars(select(User).where(User.is_active.is_(True))).all()
          if mg.disc_layer_on(u) or mg.letter_layer_on(u)]
    return {
        "днів": days,
        "журнали_Sum3D": journals,
        "покриття_програм": _coverage(db, since, deep_jobs, limit),
        "звірка_пар": _pairs(db, now, hours, deep_jobs, limit),
        "картки_зараз": [_card(a, acked, disc_acked) for a in current],
        "картки_за_період": {
            "усього": len(cards),
            "диск": sum(1 for a in cards if a.layer == mg.LAYER_DISC),
            "лист": sum(1 for a in cards if a.layer == mg.LAYER_LETTER),
            "погоджено": sum(1 for a in cards if "погоджено" in _card(a, acked, disc_acked)),
            "список": [_card(a, acked, disc_acked) for a in cards[:limit]],
        },
        "погоджено_останні": [
            {"робота": a.order_id, "весь_диск": a.disc_key if a.order_id is None else None, "шар": a.layer,
             "хто": users.get(a.operator_id or 0, "?"), "коли": a.created_at.isoformat(sep=" ", timespec="minutes")}
            for a in acks[:limit]
        ],
        "кому_увімкнено": [{"логін": u.username, "диск": mg.disc_layer_on(u), "лист": mg.letter_layer_on(u)}
                           for u in on],
        "час_перерахунку": timing,
        "пояснення": (
            "Картки за період — повтор тим самим кодом сторожа з вікном у days діб; карток ніде не зберігають, "
            "тож це «що показав би». З 0.21.192 кожна нова картка ще й пише рядок «Сторож матеріалу: картка» у лог "
            "(kmill_log). «не_звіряються» — програми, які сторож не може перевірити взагалі. Лише читання."
        ),
    }
