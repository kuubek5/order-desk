"""Окремий веб-застосунок табло цеху (порт 8010, мережа цеху).

Живе ПОЗА головним застосунком навмисно (див. `app/services/furnace_board.py`):
тут фізично немає інших маршрутів, ні сесій, ні форм — лише дві сторінки за
посиланням із секретом і кілька файлів оформлення. Будь-яка інша адреса — 404.

Сторінок три, бо аудиторії різні: `/t/<token>` — печі для логістів,
`/t/<token>/shop` — верстати, принтер і печі на телевізор цеху,
`/t/<token>/tools` — статистика замін фрез для керівниці (лише перегляд). Друга не
замінює першу: логісти відкривають свою адресу й нічого нового не вчать.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request

from app.routers.deps import templates
from app.runtime import resource_path
from app.services import furnace_board, shop_board

# Лише ці файли оформлення віддає табло — не вся тека /static.
# tools.css — сторінка «Фрези» для керівниці (`/t/<token>/tools`, 08.12.26).
_CSS = {"fonts.css", "tokens.css", "theme-forge.css", "tools.css"}
_IMAGES = {
    "furnace-crowns.jpg", "furnace-bg-open.jpg", "furnace-bg-closed.jpg",
    # Дефолти моделей — коли свого фото верстата ще не завантажили.
    "machine-portrait-350i.jpg", "machine-portrait-350i-loader.jpg",
    "machine-portrait-250i.jpg", "machine-portrait-250i-dry.jpg",
    "machine-portrait-150i.jpg",
    # Танцюючі котики над «100» / «зняти» (власник 02.10.26), по черзі.
    "shop-cat-a.webp", "shop-cat-b.webp",
}
# Стилі плитки SISMA (Налаштування → табло) — `shop_board_slm.js` сам
# підвантажує файл обраного стилю; без рядка тут він мовчки отримав би 404.
# `shop_board_prog.js` — рядок програми біля диска одним рядком, що їде.
_JS = {"shop_board_slm.js", "shop_board_slm_melt.js", "shop_board_slm_tower.js",
       "shop_board_prog.js",
       # 3D-робота на плитці верстата (`board_models` на сервері).
       "three-0.128.0.min.js", "shop_board_3d.js"}


# Стилі й скрипти табло браузер не зберігає: після оновлення програми сторінка
# телевізора перечитує себе сама (`shop_board.assets_build`), і зі збереженими
# файлами вона б знову зібралась зі старої анімації. Вантажаться вони раз на
# відкриття сторінки, тож ціна нульова. Картинок це НЕ стосується: їх живий
# шматок вставляє раз на пів хвилини, і без кешу фото верстатів блимали б.
_FRESH = {"Cache-Control": "no-cache"}


def _db():
    from app.db import SessionLocal

    return SessionLocal()


def _not_found() -> Response:
    return PlainTextResponse("Не знайдено", status_code=404)


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def create_board_app() -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    static_root = Path(resource_path("app/static"))
    app.mount("/static/fonts", StaticFiles(directory=str(static_root / "fonts")), name="board-fonts")

    def _allowed(db, token: str) -> bool:
        return furnace_board.board_enabled(db) and furnace_board.token_matches(db, token)

    templates_root = Path(resource_path("app/templates"))

    def _shop_build() -> str:
        """Відбиток усього, з чого складається табло цеху (`assets_build`)."""
        return shop_board.assets_build([
            templates_root / "shop_board.html", templates_root / "_shop_board_cards.html",
            *(static_root / "css" / name for name in _CSS),
            *(static_root / "js" / name for name in _JS),
        ])

    @app.get("/t/{token}", response_class=HTMLResponse)
    def board_page(request: Request, token: str):
        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
            view = furnace_board.board_view(db)
        return _no_store(templates.TemplateResponse(request, "furnace_board.html", {
            "view": view, "token": token, "refresh": furnace_board.BOARD_REFRESH_SECONDS,
        }))

    @app.get("/t/{token}/cards", response_class=HTMLResponse)
    def board_cards(request: Request, token: str):
        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
            view = furnace_board.board_view(db)
        return _no_store(templates.TemplateResponse(request, "_furnace_board_cards.html", {"view": view}))

    @app.get("/t/{token}/shop", response_class=HTMLResponse)
    def shop_page(request: Request, token: str):
        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
            view = shop_board.shop_view(db, token=token)
        return _no_store(templates.TemplateResponse(request, "shop_board.html", {
            "view": view, "token": token, "refresh": furnace_board.BOARD_REFRESH_SECONDS,
            "build": _shop_build(),
        }))

    @app.get("/t/{token}/shop/cards", response_class=HTMLResponse)
    def shop_cards(request: Request, token: str):
        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
            view = shop_board.shop_view(db, token=token)
        return _no_store(templates.TemplateResponse(request, "_shop_board_cards.html", {
            "view": view, "token": token, "build": _shop_build(),
        }))

    @app.get("/t/{token}/tools", response_class=HTMLResponse)
    def tools_page(request: Request, token: str, period: str = "all", units: str = "min"):
        """Статистика «Фрез» для керівниці (власник 08.12.26): той самий вигляд,
        що вкладка «Статистика» в CRM, без входу й без дій."""
        from datetime import datetime

        from app.services import tool_stats

        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
            ctx = tool_stats.view(db, period=period, units=units)
            # Шаблон рендериться в межах сесії: блоки тримають ORM-обʼєкти.
            response = templates.TemplateResponse(request, "tools_board.html", {
                **ctx, "public": True, "now": datetime.now(),
            })
        return _no_store(response)

    @app.get("/t/{token}/portrait/{machine_id}.jpg")
    def shop_portrait(token: str, machine_id: int):
        """Фото верстата з Налаштувань. Своя адреса, бо маршрутів головного
        застосунку тут немає; `machine_id` — ціле, тож вийти за теку неможливо."""
        from app.machine_portraits import portrait_path

        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
        path = portrait_path(machine_id)
        if not path.exists():
            return _not_found()
        return _no_store(FileResponse(path, media_type="image/jpeg"))

    @app.get("/t/{token}/model/{key}.json")
    def shop_model(token: str, key: str):
        """3D-модель роботи для плитки верстата (`board_models`). Ключ — хеш
        файлу, 24 hex-символи: назви файлу чи теки назовні не йдуть, а вийти
        за теку кешу ним неможливо. Шматок уже стиснутий; ключ міняється
        разом із файлом, тож браузер тримає модель у себе."""
        from app.services import board_models

        with _db() as db:
            if not _allowed(db, token):
                return _not_found()
        path = board_models.cached_file(key)
        if path is None:
            return _not_found()
        return FileResponse(path, media_type="application/json", headers={
            "Content-Encoding": "gzip",
            "Cache-Control": "private, max-age=604800, immutable",
            "X-Content-Type-Options": "nosniff",
        })

    @app.get("/static/css/{name}")
    def board_css(name: str):
        if name not in _CSS:
            return _not_found()
        return FileResponse(static_root / "css" / name, media_type="text/css", headers=_FRESH)

    @app.get("/static/img/{name}")
    def board_image(name: str):
        if name not in _IMAGES:
            return _not_found()
        # Тип за розширенням: котики — анімований WebP із прозорістю; віддані
        # як image/jpeg вони б не намалювались зовсім.
        media = "image/webp" if name.endswith(".webp") else "image/jpeg"
        return FileResponse(static_root / "img" / name, media_type=media)

    @app.get("/static/js/{name}")
    def board_js(name: str):
        if name not in _JS:
            return _not_found()
        return FileResponse(static_root / "js" / name, media_type="application/javascript",
                            headers=_FRESH)

    return app
