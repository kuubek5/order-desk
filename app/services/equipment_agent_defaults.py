r"""Типові теки автокопії агентом — за системою верстата (власник 02.12.26).

Власник: «зроби по замовчуванню, але щоб папки дійсно існували; на старих
версіях верстатів інша система». Тому шляхів наосліп тут немає — є ПРОФІЛІ,
які застосовуються до справжнього переліку файлів з агента (`/discover`):

* **smartcontrol** — нові CORiTEC (150i PRO, 250i PRO+): налаштування осей,
  контролера й фрез у `…\imes-icore\SmartControl\Server\Lib` плюс
  `user.config` програми в `…\AppData\Local\imes-icore_GmbH` (розвідка
  Sec, Tolik, Olejka 02.12.26; користувач Windows на них різний). Без самої
  програми й картинок (`SKIP_EXT`). Це ДОДАТКОВИЙ захист: офіційна копія
  виробника — один файл із SmartControl Service UI → Maintenance → Backup
  (SH 150i 05/24 с.124–126), і агент її не зробить — для Service UI людина
  закриває вікно SmartControl на верстаті;
* **remicore** — старі RemiCORE / CNC Workbench (250i до PRO, 350i, Loader):
  виробник велить копіювати теки ЦІЛКОМ — `C:\CNCWorkbench`, `C:\imes-icore`,
  для Loader ще `C:\CNCManager` (SH 350i 08/23 с.149, 303–307; SH 250i с.127,
  229–232), і відновлення — скопіювати їх назад. Тому без фільтра: інакше з
  нашої копії не відновити так, як велить виробник.

Тека входить у пропозицію, лише коли в переліку агента в ній є хоч один файл,
який копія справді візьме (з урахуванням фільтра профілю), і вона
лежить усередині тек програми, які агент сам назвав (`roots`): інакше агент
відмовив би на весь запит. Шляхи будуються від цих коренів, а не від «C:»,
тож інша літера диска чи інший користувач Windows нічого не ламають.

Що не впізнано — нічого не пропонується: копія без тек не робиться, а
вгадана тека гірша за жодну.
"""

from __future__ import annotations

import ntpath
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

# Не налаштування: сама програма, бібліотеки, прошивки, картинки, відео, архіви.
# Журнали (.log) лишаються — у старих RemiCORE там облік шпинделя.
SKIP_EXT = (
    ".dll", ".exe", ".pdb", ".so", ".dylib", ".bin", ".sys", ".ocx", ".msi", ".cab",
    ".nupkg", ".nuinst", ".zip", ".bmp", ".ico", ".png", ".jpg", ".jpeg", ".gif",
    ".mp4", ".avi", ".hlp", ".chm",
)
DEFAULT_INTERVAL_DAYS = 14   # рішення власника 02.12.26: раз на 2 тижні
TITLES = {"smartcontrol": "SmartControl (нові CORiTEC)", "remicore": "RemiCORE (старі верстати)"}


@dataclass(frozen=True)
class Suggestion:
    system: str
    folders: tuple[str, ...]
    skip_ext: str

    @property
    def title(self) -> str:
        return TITLES.get(self.system, self.system)


def _norm(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path)).rstrip("\\")


def _name(path: str) -> str:
    return ntpath.basename(_norm(path))


def ext_of(path: str) -> str:
    return ntpath.splitext(path)[1].lower()


def _taken(path: str, skip: Iterable[str]) -> bool:
    return ext_of(path) not in skip


def within(path: str, roots: Iterable[str]) -> bool:
    """Як агент (`discover.go::within`): тека — сам корінь або всередині нього."""
    clean = _norm(path)
    return any(clean == _norm(r) or clean.startswith(_norm(r) + "\\") for r in roots)


def files_in(folder: str, files: Iterable[str], skip: Iterable[str] = SKIP_EXT) -> list[str]:
    """Файли переліку, що лежать у `folder` (на будь-якій глибині) і ввійдуть у
    копію з фільтром `skip` (розширення, яких агент не візьме)."""
    prefix = _norm(folder) + "\\"
    skip = tuple(skip)
    return [f for f in files if _norm(f).startswith(prefix) and _taken(f, skip)]


def _appdata_roots(roots: list[str]) -> list[str]:
    return [r for r in roots if _name(r) == "imes-icore_gmbh" and _name(ntpath.dirname(_norm(r))) == "local"]


def _smartcontrol(roots: list[str], files: list[str]) -> list[str]:
    out = []
    for root in roots:
        if _name(root) != "imes-icore":
            continue
        lib = ntpath.join(root, "SmartControl", "Server", "Lib")
        if files_in(lib, files):
            out.append(lib)
    return out


def _on_drive_root(path: str) -> bool:
    r"""`C:\imes-icore`, а не `C:\Program Files\imes-icore`."""
    parent = ntpath.dirname(_norm(path))
    return len(parent) == 3 and parent.endswith(":\\")


def _remicore(roots: list[str], files: list[str]) -> list[str]:
    # Ознака системи — CNC Workbench; без нього `C:\imes-icore` сам по собі
    # старим верстатом не робить.
    if not any(_name(r) == "cncworkbench" and files_in(r, files, ()) for r in roots):
        return []
    order = {"cncworkbench": 0, "imes-icore": 1, "cncmanager": 2}
    whole = [r for r in roots if _name(r) in order and _on_drive_root(r)]
    return sorted(whole, key=lambda r: order[_name(r)])


# Порядок має значення: перший профіль, що знайшов СВОЮ теку, і є системою верстата.
_PROFILES: tuple[tuple[str, Callable[[list[str], list[str]], list[str]], tuple[str, ...]], ...] = (
    ("smartcontrol", _smartcontrol, SKIP_EXT),
    ("remicore", _remicore, ()),   # цілком, як велить виробник
)


def suggest(roots: Iterable[str], files: Iterable[str]) -> Optional[Suggestion]:
    """Типові теки для ЦЬОГО ПК — лише наявні й непорожні. None — система не впізнана."""
    roots, files = list(roots), list(files)
    for system, profile, skip in _PROFILES:
        own = [f for f in profile(roots, files) if within(f, roots) and files_in(f, files, skip)]
        if not own:
            continue
        extra = [r for r in _appdata_roots(roots) if files_in(r, files, skip)]
        folders: list[str] = []
        for folder in own + extra:
            if _norm(folder) not in {_norm(x) for x in folders}:
                folders.append(folder)
        return Suggestion(system, tuple(folders), ",".join(skip))
    return None


__all__ = ["SKIP_EXT", "DEFAULT_INTERVAL_DAYS", "TITLES", "Suggestion", "suggest", "within", "files_in", "ext_of"]
