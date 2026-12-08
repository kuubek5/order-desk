"""Розвідка файлів на ПК верстата через агента — ЛИШЕ ЧИТАННЯ (власник 14.11.26).

Мета: знайти, де програма верстата тримає технічні дані — мотогодини фрез,
заміни, шпиндель, температуру. OPC-UA закритий (логіна немає), тож дивимось
файли: агент (`agent/discover.go`) віддає перелік файлів у теках програми
верстата (`/discover`) і початок одного текстового файлу (`/peek`).

Як шукаємо «корисний» файл, не знаючи формату:

* за назвою — слова tool / spindle / runtime / life / … (`HINT_WORDS`);
* за ЗМІНОЮ — перелік запам'ятовується, і наступний виклик показує, які
  файли змінились. Що змінилось, поки верстат різав, — лічильники й журнали;
  що змінилось після заміни фрези — облік фрез.

Звідси нічого не йде ні в базу, ні на екрани: це інструмент розвідки для MCP.
Літери поза латиницею в шляхах і рядках затираються — у назвах робіт можуть
бути імена пацієнтів.
"""

from __future__ import annotations

import base64
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Optional

LIST_TIMEOUT = 45
PEEK_TIMEOUT = 20
MAX_CANDIDATES = 60
MAX_CHANGED = 60
MAX_LINE_CHARS = 160      # типова ширина рядка; `width` — до WIDE_LINE_CHARS
WIDE_LINE_CHARS = 1000
MAX_FOUND = 200
MAX_ZIP_ENTRIES = 300

HINT_WORDS = (
    "tool", "tch", "spindle", "runtime", "life", "wear", "hour", "temp", "stat",
    "count", "maint", "service", "error", "alarm", "log",
)
TEXT_EXT = frozenset({
    ".ini", ".cfg", ".conf", ".config", ".log", ".txt", ".xml", ".json", ".csv", ".tab",
    ".dat", ".prm", ".par", ".lst", ".properties", ".yaml", ".yml", ".tol", ".tool",
})
_NON_ASCII = re.compile(r"[^\x00-\x7F]")
_NUMERIC_VALUE = re.compile(r"^\s*([A-Za-z_][\w .\-]{0,60}?)\s*[=:]\s*(-?\d+(?:[.,]\d+)?)\s*$")

_lock = threading.Lock()
_last: dict[int, dict[str, Any]] = {}   # machine_id → {"at", "paths", "marks"}


class AgentError(Exception):
    """Агент не віддав дані; текст каже, що робити далі."""


def mask(text: str) -> str:
    return _NON_ASCII.sub("•", text)


def _get(target: Any, path: str, params: dict[str, str], timeout: int,
         refusals: Optional[dict[int, str]] = None) -> dict[str, Any]:
    """`refusals` — свої тексти для кодів 404/429 (у бази й файлів вони різні)."""
    import requests

    if not getattr(target, "is_agent", False):
        raise AgentError("у верстата немає агента (підключений через VNC) — файли прочитати нічим")
    try:
        resp = requests.get(
            f"http://{target.host}:{target.port}{path}", params=params,
            headers={"X-Agent-Token": target.agent_token}, timeout=timeout,
        )
    except requests.RequestException as exc:
        raise AgentError(f"агент не відповів: {exc.__class__.__name__}") from None
    if refusals and resp.status_code in refusals:
        raise AgentError(refusals[resp.status_code])
    if resp.status_code == 404:
        raise AgentError("агент старий: розвідки файлів у ньому немає — поставити нову версію агента")
    if resp.status_code == 429:
        raise AgentError("агент уже обходить теки — повторити за пів хвилини")
    if resp.status_code == 503:
        raise AgentError("спостереження на верстаті призупинено (значок у треї)")
    if resp.status_code != 200:
        raise AgentError(f"агент відмовив ({resp.status_code}): {mask(resp.text.strip())[:120]}")
    try:
        data = resp.json()
    except ValueError:
        raise AgentError("агент відповів не JSON") from None
    if not isinstance(data, dict):
        raise AgentError("агент відповів не об'єктом")
    return data


def fetch_tops(target: Any) -> dict[str, list[str]]:
    """Назви тек верхнього рівня — як тека програми зветься на цьому ПК."""
    tops = _get(target, "/discover", {"tops": "1"}, LIST_TIMEOUT).get("tops") or {}
    return {mask(str(parent)): [mask(str(n)) for n in names] for parent, names in tops.items()}


def list_files(target: Any) -> tuple[list[str], list[str], bool]:
    """Сирий перелік для коду (не для людини): теки програми, шляхи файлів і
    чи все влізло. Шляхи НЕ маскуються — вони йдуть у запит агенту, а не на
    екран; показувати їх людині — лише через `mask`."""
    data = _get(target, "/discover", {}, LIST_TIMEOUT)
    roots = [str(r) for r in data.get("roots") or []]
    files = [str(f.get("path") or "") for f in data.get("files") or [] if isinstance(f, dict)]
    return roots, [p for p in files if p], bool(data.get("truncated"))


def _ext(path: str) -> str:
    name = path.replace("/", "\\").rsplit("\\", 1)[-1]
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def _hints(path: str) -> list[str]:
    name = path.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    stem = name.rsplit(".", 1)[0] if "." in name else name   # `.log` — не слово в назві
    return [w for w in HINT_WORDS if w in stem]


def _when(stamp: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(stamp).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def summarize(
    files: list[dict[str, Any]], previous: Optional[dict[str, tuple[int, str]]], *, now: datetime
) -> dict[str, Any]:
    """Кандидати за назвою й свіжістю та зміни проти попереднього переліку.
    Номер у «№» — той, яким файл потім просять у `peek`."""
    paths = [str(f.get("path") or "") for f in files]
    marks = {p: (int(f.get("size") or 0), str(f.get("mtime") or "")) for p, f in zip(paths, files)}
    by_ext: dict[str, int] = {}
    scored = []
    for number, path in enumerate(paths, start=1):
        ext = _ext(path)
        by_ext[ext or "(без розширення)"] = by_ext.get(ext or "(без розширення)", 0) + 1
        if ext not in TEXT_EXT:
            continue
        size, stamp = marks[path]
        hints = _hints(path)
        when = _when(stamp)
        fresh = when is not None and now - when <= timedelta(hours=24)
        score = 3 * len(hints) + (2 if fresh else 0) + (1 if ext in (".ini", ".log") else 0)
        if size and score:
            scored.append((score, stamp, number, path, size, hints, fresh))
    scored.sort(key=lambda row: row[1], reverse=True)   # свіжіші вище…
    scored.sort(key=lambda row: -row[0])                # …у межах того самого балу
    candidates = [
        {"№": number, "файл": mask(path), "розмір": size, "змінено": stamp,
         "слова": hints, "свіжий": fresh}
        for _score, stamp, number, path, size, hints, fresh in scored[:MAX_CANDIDATES]
    ]
    out: dict[str, Any] = {
        "файлів": len(paths),
        "за_розширенням": dict(sorted(by_ext.items(), key=lambda kv: -kv[1])[:25]),
        "кандидати": candidates,
    }
    if previous is not None:
        changed = []
        for number, path in enumerate(paths, start=1):
            before = previous.get(path)
            if before == marks[path]:
                continue
            changed.append({
                "№": number, "файл": mask(path),
                "було": {"розмір": before[0], "змінено": before[1]} if before else "не було",
                "стало": {"розмір": marks[path][0], "змінено": marks[path][1]},
            })
        gone = [mask(p) for p in previous if p not in marks]
        out["змінилось_з_минулого_переліку"] = changed[:MAX_CHANGED]
        out["змінилось_усього"] = len(changed)
        out["зникло"] = gone[:MAX_CHANGED]
    return out


def discover(target: Any, *, now: Optional[datetime] = None, find: str = "") -> dict[str, Any]:
    """Перелік файлів верстата з кандидатами й змінами проти минулого виклику.
    `find` — підрядок шляху (`.zip`, `logs`): тоді ще й усі такі файли з «№»,
    бо кандидати показують лише текстові з «підказковою» назвою."""
    data = _get(target, "/discover", {}, LIST_TIMEOUT)
    files = [f for f in (data.get("files") or []) if isinstance(f, dict)]
    key = int(getattr(target, "machine_id", 0) or 0)
    with _lock:
        before = _last.get(key)
    report = summarize(files, before["marks"] if before else None, now=now or datetime.now())
    paths = [str(f.get("path") or "") for f in files]
    marks = {p: (int(f.get("size") or 0), str(f.get("mtime") or "")) for p, f in zip(paths, files)}
    with _lock:
        _last[key] = {"at": now or datetime.now(), "paths": paths, "marks": marks}
    found: Optional[list[dict[str, Any]]] = None
    hits: list[tuple[int, dict[str, Any]]] = []
    needle = find.strip().lower()
    if needle:
        hits = [(n, f) for n, f in enumerate(files, start=1) if needle in str(f.get("path") or "").lower()]
        hits.sort(key=lambda row: str(row[1].get("mtime") or ""), reverse=True)
        found = [{"№": n, "файл": mask(str(f.get("path") or "")), "розмір": f.get("size"),
                  "змінено": f.get("mtime")} for n, f in hits[:MAX_FOUND]]
    return {
        **({"знайдено": found, "знайдено_усього": len(hits)} if found is not None else {}),
        "теки_програми": [mask(str(r)) for r in data.get("roots") or []],
        "тек_пройдено": data.get("dirs"),
        "не_все_влізло": bool(data.get("truncated")),
        "обхід_мс": data.get("elapsed_ms"),
        "минулий_перелік": before["at"].strftime("%Y-%m-%d %H:%M:%S") if before else None,
        **report,
    }


def path_by_number(target: Any, number: int) -> str:
    key = int(getattr(target, "machine_id", 0) or 0)
    with _lock:
        last = _last.get(key)
    if last is None:
        raise AgentError("спершу перелік (mode=list): номер файлу береться з нього")
    if not 1 <= number <= len(last["paths"]):
        raise AgentError(f"номера {number} в останньому переліку немає (1…{len(last['paths'])})")
    return str(last["paths"][number - 1])


def decode(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


def _lines(raw: bytes, *, from_tail: bool, offset: int) -> list[str]:
    lines = decode(raw).splitlines()
    if from_tail and offset and lines:
        lines = lines[1:]   # перший рядок шматка з кінця — обрізаний посередині
    return lines


def _window(lines: list[str], *, start: int, limit: int, tail: bool, grep: str,
            width: int) -> dict[str, Any]:
    """Які рядки віддати: фільтр `grep` (регулярний вираз, без регістру), далі
    `start`/`limit` — від початку, а з `tail` — від кінця (start=0 — останні)."""
    picked = lines
    if grep:
        try:
            pattern = re.compile(grep, re.IGNORECASE)
        except re.error as exc:
            raise AgentError(f"`grep` — не регулярний вираз: {exc}") from None
        picked = [line for line in lines if pattern.search(line)]
    if tail:
        end = max(0, len(picked) - start)
        window = picked[max(0, end - limit):end]
    else:
        window = picked[start:start + limit]
    width = max(40, min(WIDE_LINE_CHARS, width))
    out: dict[str, Any] = {
        "рядків_прочитано": len(lines),
        "з_рядка": start,
        "рядки": [mask(line)[:width] for line in window],
    }
    if grep:
        out["збігів"] = len(picked)
    return out


def _numeric(lines: list[str]) -> list[str]:
    numeric: list[str] = []
    for line in lines:
        match = _NUMERIC_VALUE.match(line)
        if match and len(numeric) < 200:
            numeric.append(f"{mask(match.group(1).strip())} = {match.group(2)}")
    return numeric


def _raw(data: dict[str, Any]) -> bytes:
    try:
        return base64.b64decode(str(data.get("data") or ""), validate=True)
    except ValueError:
        raise AgentError("агент віддав зіпсований вміст") from None


def peek(target: Any, path: str, *, start: int = 0, limit: int = 80, tail: bool = False,
         grep: str = "", width: int = MAX_LINE_CHARS) -> dict[str, Any]:
    """Рядки файлу (літери поза латиницею затерто) і числові ключі.

    `tail` — кінець файлу (свіже в журналі там); старий агент кінця не вміє і
    віддає початок — тоді так і пишемо. `grep` — лише рядки, що збігаються."""
    if path.lower().endswith(".zip"):
        raise AgentError("це архів — mode=zip (перелік) або mode=zip з `entry`")
    params = {"path": path}
    if tail:
        params["tail"] = "1"
    data = _get(target, "/peek", params, PEEK_TIMEOUT)
    raw = _raw(data)
    if b"\x00" in raw[:4096] and not raw.startswith(b"\xff\xfe"):
        return {"файл": mask(path), "розмір": data.get("size"), "змінено": data.get("mtime"),
                "двійковий": True}
    got_tail = bool(data.get("tail"))
    lines = _lines(raw, from_tail=got_tail, offset=int(data.get("offset") or 0))
    out = {
        "файл": mask(path),
        "розмір": data.get("size"),
        "змінено": data.get("mtime"),
        "прочитано_не_весь": bool(data.get("truncated")),
        **({"кінець_файлу": True} if got_tail else {}),
        **({"агент_старий": "кінця файлу не вміє — показано початок"} if tail and not got_tail else {}),
        **_window(lines, start=start, limit=limit, tail=got_tail, grep=grep, width=width),
    }
    out["числові_ключі"] = _numeric(lines) if not got_tail else []
    return out


def read_text(target: Any, path: str) -> str:
    """Увесь текст невеликого файлу верстата (як є, без маскування) — для
    коду, що сам розбирає файл (`tool_watch`: `ToolProperties.INI`).
    Обрізаний агентом файл — помилка: розбір половини дав би «зниклі» фрези."""
    data = _get(target, "/peek", {"path": path}, PEEK_TIMEOUT)
    if data.get("truncated"):
        raise AgentError(f"файл завеликий для агента: {path}")
    return decode(_raw(data))


_zips: dict[tuple[int, str], list[str]] = {}


def zip_entries(target: Any, path: str) -> dict[str, Any]:
    """Перелік файлів архіву старих журналів; «№» потім іде в `entry`."""
    data = _get(target, "/peek", {"path": path}, PEEK_TIMEOUT)
    if "entries" not in data:
        raise AgentError("агент старий: архівів не читає — поставити нову версію агента")
    items = [e for e in data.get("entries") or [] if isinstance(e, dict)]
    items.sort(key=lambda e: str(e.get("mtime") or ""), reverse=True)
    names = [str(e.get("name") or "") for e in items]
    key = (int(getattr(target, "machine_id", 0) or 0), path.lower())
    with _lock:
        if len(_zips) > 50:
            _zips.clear()
        _zips[key] = names
    return {
        "архів": mask(path), "розмір": data.get("size"), "змінено": data.get("mtime"),
        "файлів_в_архіві": data.get("entries_total"),
        "файли": [{"№": i, "назва": mask(str(e.get("name") or "")), "розмір": e.get("size"),
                   "змінено": e.get("mtime"), "текст": bool(e.get("text"))}
                  for i, e in enumerate(items[:MAX_ZIP_ENTRIES], start=1)],
    }


def zip_peek(target: Any, path: str, entry: int, *, start: int = 0, limit: int = 80,
             tail: bool = False, grep: str = "", width: int = MAX_LINE_CHARS) -> dict[str, Any]:
    key = (int(getattr(target, "machine_id", 0) or 0), path.lower())
    with _lock:
        names = _zips.get(key)
    if names is None:
        raise AgentError("спершу перелік архіву (mode=zip без `entry`): номер береться з нього")
    if not 1 <= entry <= len(names):
        raise AgentError(f"номера {entry} в переліку архіву немає (1…{len(names)})")
    name = names[entry - 1]
    params = {"path": path, "entry": name}
    if tail:
        params["tail"] = "1"
    data = _get(target, "/peek", params, PEEK_TIMEOUT)
    raw = _raw(data)
    got_tail = bool(data.get("tail"))
    lines = _lines(raw, from_tail=got_tail and bool(data.get("truncated")), offset=1)
    return {
        "архів": mask(path), "файл": mask(name), "розмір": data.get("size"), "змінено": data.get("mtime"),
        "прочитано_не_весь": bool(data.get("truncated")),
        **({"кінець_файлу": True} if got_tail else {}),
        **_window(lines, start=start, limit=limit, tail=got_tail, grep=grep, width=width),
    }


# ── База SmartControl (нові CORiTEC): облік фрез у локальному MS SQL ─────────
#
# Агент (`agent/sqlprobe.go`, 04.12.26) читає базу `SmartControl` входом Windows
# — так само, як сам сервер SmartControl (`appsettings.json`: Integrated
# Security). SQL зашитий в агенті: звідси йдуть лише режим, таблиця, кількість
# рядків і зсув; рядки — з явного переліку «таблиця → колонки» агента (з
# 08.12.26: історія програм, матеріал/колір, лічильники, ТО, датчики; імена
# пацієнтів і контакти — ні). Тут ще й затираємо не-латиницю (як у файлах) і
# вдруге прибираємо колонки про людей (`_drop_person_columns`).

SQL_TIMEOUT = 25
SQL_MODES = ("whoami", "tables", "columns", "rows")
SQL_MAX_ROWS = 200  # агент з 08.12.26; старий сам обріже до 50
SQL_MAX_OFFSET = 1_000_000
# Сторож поверх агента: колонку з іменем людини, контактом чи секретом не
# віддаємо, навіть якщо агент (старий, з помилкою в переліку) її прислав.
# Назва — без пробілів, `_` і `-`, малими (як `normColumn` в агенті).
_PERSON_COLUMN = re.compile(
    r"^((first|last|middle|given|family|full|sur|vor|nach|user|login|account|display)name|"
    r"(created|changed|modified|updated|edited|deleted)by|operator\w*|user|userid|login)$|"
    r"patient|customer|client|person|email|mail|phone|telefon|mobile|address|adresse|street|strasse|"
    r"birth|geburt|password|passwort|kennwort|pwd|secret|token|hash|salt|credential")
_SQL_REFUSALS = {
    404: "агент старий: читання бази SmartControl у ньому немає — оновити агента кнопкою «Оновити агента»",
    429: "агент уже читає базу — повторити за кілька секунд",
}


def _masked(value: Any) -> Any:
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, dict):
        return {mask(str(k)): _masked(v) for k, v in value.items()}
    return value


def _person_column(name: Any) -> bool:
    norm = re.sub(r"[ _\-]", "", str(name)).lower()
    return bool(_PERSON_COLUMN.search(norm))


def _drop_person_columns(data: dict[str, Any]) -> dict[str, Any]:
    """Прибирає з відповіді `rows` колонки про людей (див. `_PERSON_COLUMN`)."""
    cols = data.get("columns")
    if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
        return data
    keep = [i for i, c in enumerate(cols) if not _person_column(c)]
    if len(keep) == len(cols):
        return data
    dropped = [cols[i] for i in range(len(cols)) if i not in keep]
    rows = data.get("rows")
    if isinstance(rows, list):
        data["rows"] = [[r[i] for i in keep if i < len(r)] if isinstance(r, list) else r for r in rows]
    data["columns"] = [cols[i] for i in keep]
    data["hidden_columns"] = [*(data.get("hidden_columns") or []), *dropped]
    return data


def sql_probe(target: Any, mode: str = "whoami", *, table: str = "", schema: str = "",
              limit: int = 20, offset: int = 0) -> dict[str, Any]:
    """Розвідка бази SmartControl через агента. Помилку самої бази (вхід Windows
    не пустив, таблиці немає) агент віддає полем `error`, а не кодом — тут вона
    стає `AgentError` з поясненням."""
    if mode not in SQL_MODES:
        raise AgentError(f"mode — {', '.join(SQL_MODES)}")
    params = {"mode": mode}
    if table:
        params["table"] = table
    if schema:
        params["schema"] = schema
    if mode == "rows":
        params["limit"] = str(max(1, min(int(limit), SQL_MAX_ROWS)))
        if offset:
            params["offset"] = str(max(0, min(int(offset), SQL_MAX_OFFSET)))
    data = _masked(_get(target, "/sqlprobe", params, SQL_TIMEOUT, refusals=_SQL_REFUSALS))
    error = data.get("error")
    if error:
        hint = ""
        low = str(error).lower()
        if "login failed" in low or "18456" in low or "cannot open database" in low:
            hint = (" — вхід Windows не пустив користувача, під яким працює агент; читати базу без "
                    "зміни прав на верстаті нічим (окреме рішення власника)")
        raise AgentError(f"база SmartControl: {str(error)[:300]}{hint}")
    if mode == "rows" and isinstance(data, dict):
        data = _drop_person_columns(data)
    return data
