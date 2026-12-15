"""cnvs.app REST API: https://cnvs.app/docs/api/ (без SDK и OAuth)."""
import threading
import time
import uuid
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import CNVS_API_BASE, CNVS_AUTHOR, CNVS_BOARD_ID, CNVS_BOARD_KEY


class CnvsError(Exception):
    def __init__(self, status: int, message: str, payload=None):
        super().__init__(f"cnvs.app {status}: {message}")
        self.status = status
        self.payload = payload


_local = threading.local()
_rate_lock = threading.Lock()
_last_request = 0.0


def _session():
    if not hasattr(_local, "session"):
        session = requests.Session()
        # После обрыва POST результат записи неизвестен - не повторяем вслепую.
        retry = Retry(total=3, backoff_factor=0.5,
                      status_forcelist=[429, 502, 503, 504],
                      allowed_methods={"GET", "DELETE"})
        session.mount("https://", HTTPAdapter(max_retries=retry))
        _local.session = session
    return _local.session


def board_id() -> str:
    if not CNVS_BOARD_ID:
        raise CnvsError(503, "Задайте CNVS_BOARD_ID в .env")
    return CNVS_BOARD_ID


def board_url() -> str:
    return f"{CNVS_API_BASE}/#{board_id()}"


def _request(method, path, body=None):
    global _last_request
    # 60 запросов / 10 сек; оставляем запас для браузера пользователя.
    with _rate_lock:
        delay = 0.25 - (time.monotonic() - _last_request)
        if delay > 0:
            time.sleep(delay)
        _last_request = time.monotonic()
    headers = {"Accept": "application/json"}
    if CNVS_BOARD_KEY:
        headers["X-Board-Key"] = CNVS_BOARD_KEY
    try:
        response = _session().request(method, f"{CNVS_API_BASE}{path}",
                                      json=body, headers=headers, timeout=(5, 30))
    except requests.RequestException as exc:
        raise CnvsError(503, "Не удалось связаться с cnvs.app. "
                        "Если это запись, проверьте доску перед повтором.") from exc
    try:
        data = response.json() if response.content else {}
    except ValueError:
        data = {}
    if not response.ok:
        message = data.get("message") or data.get("code") or response.reason
        raise CnvsError(response.status_code, str(message), data)
    return data


def snapshot() -> dict:
    return _request("GET", f"/json/{board_id()}")


def full_snapshot() -> dict:
    return _request("GET", f"/api/boards/{board_id()}")


def put_text(*, content, x, y, width, color="auto", postit=False, item_id=None):
    return _request("POST", f"/api/boards/{board_id()}/texts", {
        "id": item_id or str(uuid.uuid4()), "x": x, "y": y,
        "content": content, "width": width, "color": color,
        "postit": postit, "author": CNVS_AUTHOR,
    })


def put_stroke(points, color="lightgray", item_id=None):
    return _request("POST", f"/api/boards/{board_id()}/strokes", {
        "id": item_id or str(uuid.uuid4()), "points": points,
        "color": color, "author": CNVS_AUTHOR,
    })


def move_text(item_id, x, y):
    return _request("POST", f"/api/boards/{board_id()}/texts/{quote(item_id, safe='')}/move",
                    {"x": x, "y": y})


def delete_item(kind, item_id):
    if kind not in {"texts", "strokes"}:
        raise ValueError("Неизвестный тип управляемого объекта")
    try:
        _request("DELETE", f"/api/boards/{board_id()}/{kind}/{quote(item_id, safe='')}")
    except CnvsError as exc:
        if exc.status != 404:
            raise


class SemesterBoardAdapter:
    """Atomic board import, provider limits and complete receipt verification.

    Persisted plans/receipts retain their existing format for queued jobs.
    """
    MAX_SVG_BYTES = 650_000
    MAX_BODY_BYTES = 5 * 1024 * 1024

    def prepare(self, sheets):
        import base64
        import json
        if len(sheets) != 1:
            raise ValueError('Для публикации нужен один полный недельный лист.')
        images = []
        for sheet in sheets:
            raw = sheet.svg.encode('utf-8')
            if len(raw) > self.MAX_SVG_BYTES:
                raise ValueError('Лист слишком большой для cnvs.app. Сократите примечания или число занятий.')
            images.append({'x':sheet.x,'y':sheet.y,'width':sheet.width,'height':sheet.height,
                'dataUrl':'data:image/svg+xml;base64,'+base64.b64encode(raw).decode('ascii')})
        plan = {'mode':'draw','author':'ai:semester-planner','lock':'write','content':{'images':images}}
        if len(json.dumps(plan).encode('utf-8')) > self.MAX_BODY_BYTES:
            raise ValueError('Все листы вместе превышают лимит атомарной публикации cnvs.app.')
        return plan

    def create(self, plan):
        # POST is not retried. Save its receipt before the safe verification GET.
        return _request('POST','/api/boards',plan)

    def verify(self, plan, receipt):
        import re
        from .publication_contracts import PublishedBoard
        expected_images = plan['content']['images']
        ids = receipt.get('ids',{}).get('images',[])
        if (len(expected_images) not in (1,6)
                or not re.fullmatch(r'[A-Za-z0-9-]{1,64}',str(receipt.get('id','')))
                or receipt.get('imported',{}).get('images') != len(expected_images)
                or len(ids) != len(expected_images) or len(set(ids)) != len(ids)
                or any(not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9-]{1,64}',value) for value in ids)):
            raise ValueError('cnvs.app не подтвердил атомарное создание полного расписания; ссылка не переключена.')
        snapshot = _request('GET','/api/boards/'+receipt['id'])
        images = {image['id']:image for image in snapshot.get('images',[])}
        if len(images) != len(expected_images):
            raise ValueError('На новой доске нет полного набора листов; ссылка не переключена.')
        for image_id,expected in zip(ids,expected_images):
            actual = images.get(image_id,{})
            if any(actual.get(key) != expected[key] for key in ('x','y','width','height','dataUrl')):
                raise ValueError('Проверка содержимого новой доски не пройдена; ссылка не переключена.')
        raw_key = receipt.get('access_key')
        access_key = raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None
        return PublishedBoard(board_id=receipt['id'],url=CNVS_API_BASE+'/#'+receipt['id'],image_ids=tuple(ids),access_key=access_key)
