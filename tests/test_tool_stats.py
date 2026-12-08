"""Статистика «Фрез» (варіант A, власник 08.12.26): ресурс, витрата по
місяцях, титан у хвилинах, вкладка CRM і сторінка керівниці на табло 8010."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from app.models import ToolChange, ToolKind
from app.services import tool_stats
from tests.asgi_client import MiniClient
from tests.test_settings_slabs_render import ADMIN, OPERATOR, app_db  # noqa: F401 — фікстура

TODAY = date(2026, 12, 8)


def _seed(db):
    zr = ToolKind(name="Циркон 6*1", material="цирконій", sort_order=10)
    ti = ToolKind(name="Титан 6*3", material="титан", sort_order=20)
    db.add_all([zr, ti])
    db.flush()
    for i, h in enumerate([60, 58, 62, 55, 20, 64]):   # 20 — рання (< половини медіани)
        db.add(ToolChange(kind_id=zr.id, machine_label="350t", changed_at=datetime(2026, 11, 1 + i),
                          hours=h, source="import", created_at=datetime(2026, 11, 30)))
    # Титан: два старі рядки хвилинами (870, 720) і два в годинах.
    for i, h in enumerate([870, 720, 14, 12]):
        db.add(ToolChange(kind_id=ti.id, machine_label="350t", changed_at=datetime(2026, 10, 1 + i),
                          hours=h, source="import", created_at=datetime(2026, 11, 30)))
    # Видалене й підказка не рахуються.
    db.add(ToolChange(kind_id=zr.id, changed_at=datetime(2026, 11, 20), hours=5, source="manual",
                      created_at=datetime(2026, 11, 30), deleted_at=datetime(2026, 11, 30)))
    db.add(ToolChange(kind_id=zr.id, changed_at=datetime(2026, 11, 21), hours=5, source="machine",
                      created_at=datetime(2026, 11, 30), pending=True))
    db.commit()
    return zr, ti


def test_resource_median_spread_and_early_changes(db_session):
    _seed(db_session)
    blocks = {b.kind.name: b for b in tool_stats.resource(db_session, today=TODAY)}
    zr = blocks["Циркон 6*1"]
    assert zr.count == 6 and zr.median == pytest.approx(59.0)
    assert zr.early == 1 and [p.hours for p in zr.points if p.early] == [20]
    assert zr.machines == [("350t", 6, pytest.approx(59.0))]
    assert 0 <= zr.pct(zr.p10) <= zr.pct(zr.p90) <= 100


def test_titanium_minutes_are_converted_only_on_request(db_session):
    _seed(db_session)
    ti = {b.kind.name: b for b in tool_stats.resource(db_session, today=TODAY)}["Титан 6*3"]
    assert ti.converted == 2
    assert sorted(round(p.hours, 1) for p in ti.points) == [12, 12, 14, 14.5]
    raw = {b.kind.name: b for b in tool_stats.resource(db_session, units="raw", today=TODAY)}["Титан 6*3"]
    assert raw.converted == 0 and max(p.hours for p in raw.points) == 870


def test_monthly_counts_last_24_months_including_empty(db_session):
    _seed(db_session)
    months, legend = tool_stats.monthly(db_session, today=TODAY)
    assert len(months) == 24 and months[-1].key == "2026-12" and months[0].key == "2025-01"
    by = {m.key: m for m in months}
    assert by["2026-11"].total == 6 and by["2026-10"].total == 4 and by["2026-12"].total == 0
    assert [name for _, name in legend] == ["Циркон 6*1", "Титан 6*3"]
    assert months[0].label == "січ 25"


def test_stats_tab_and_fragment_render_for_operator(app_db):  # noqa: F811
    app, factory = app_db
    with factory() as db:
        _seed(db)
    client = MiniClient(app)
    client.login(*OPERATOR)
    status, _, html = client.get("/tools?tab=stats&period=all")
    assert status == 200 and "Скільки живе фреза" in html and "Циркон 6*1" in html and "Витрата по місяцях" in html
    status, _, frag = client.get("/tools/stats?period=all&units=raw")
    assert status == 200 and 'id="fr-stats"' in frag and "Перераховано з хвилин" not in frag
    status, _, frag = client.get("/tools/stats?period=all&units=min")
    assert "Перераховано з хвилин: 2" in frag


def test_board_serves_tools_page_by_secret_only(app_db, monkeypatch):  # noqa: F811
    from app.routers.furnace_board import create_board_app
    from tests.test_furnace_board import _enable

    _, factory = app_db
    with factory() as db:
        _seed(db)
    token = _enable(factory)
    monkeypatch.setattr("app.db.SessionLocal", factory)
    board = MiniClient(create_board_app())
    status, headers, html = board.get(f"/t/{token}/tools")
    assert status == 200 and "Скільки живе фреза" in html and "Циркон 6*1" in html
    assert "hx-get" not in html and "<form" not in html and "<script" not in html
    assert headers.get("cache-control") == "no-store"
    assert board.get("/t/wrong-token/tools")[0] == 404
    assert board.get("/static/css/tools.css")[0] == 200


def test_rare_kinds_share_one_grey_series(db_session):
    """Типів більше, ніж кольорів: 7 найчастіших — свої, решта — «інші»."""
    for i in range(9):
        kind = ToolKind(name=f"Тип {i}", sort_order=i)
        db_session.add(kind)
        db_session.flush()
        for d in range(9 - i):
            db_session.add(ToolChange(kind_id=kind.id, changed_at=datetime(2026, 11, 1 + d), hours=50,
                                      source="import", created_at=datetime(2026, 11, 30)))
    db_session.commit()
    months, legend = tool_stats.monthly(db_session, today=TODAY)
    assert legend[-1] == (tool_stats.OTHER, "інші") and len(legend) == 8
    nov = {m.key: m for m in months}["2026-11"]
    assert nov.total == sum(range(1, 10)) and dict((c, n) for c, _, n, _ in nov.parts)[tool_stats.OTHER] == 2 + 1
    blocks = {b.kind.name: b.series for b in tool_stats.resource(db_session, today=TODAY)}
    assert blocks["Тип 0"] == 0 and blocks["Тип 8"] == tool_stats.OTHER
