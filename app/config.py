"""Настройки cnvs.app, структура недели и геометрия расписания."""
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def parse_board_id(value: str) -> str:
    value = value.strip()
    if "://" in value:
        url = urlparse(value)
        if url.scheme != "https" or url.netloc != "cnvs.app":
            raise ValueError("Укажите ссылку https://cnvs.app/#<board-id> или ID доски")
        value = url.fragment
    if value and not re.fullmatch(r"[A-Za-z0-9-]{1,64}", value):
        raise ValueError("Некорректный CNVS_BOARD_ID")
    return value


CNVS_BOARD_ID = parse_board_id(os.getenv("CNVS_BOARD_ID", ""))
CNVS_BOARD_KEY = os.getenv("CNVS_BOARD_KEY", "")
CNVS_API_BASE = "https://cnvs.app"
CNVS_AUTHOR = "ai:university-schedule"
APP_HOST = os.getenv("APP_HOST", "127.0.0.1")
APP_PORT = int(os.getenv("APP_PORT", "5001"))
APP_RELOAD = os.getenv("APP_RELOAD", "0") == "1"
PUBLICATION_SHUTDOWN_SECONDS = int(os.getenv('PUBLICATION_SHUTDOWN_SECONDS','10'))
if not 1 <= PUBLICATION_SHUTDOWN_SECONDS <= 120:
    raise ValueError('PUBLICATION_SHUTDOWN_SECONDS must be between 1 and 120')
# Старые ID объектов Miro нельзя использовать в cnvs.app.
STORAGE_FILE = Path(os.getenv("STORAGE_FILE", str(BASE_DIR / "cnvs-storage.json")))
BACKUP_DIR = Path(os.getenv("BACKUP_DIR", str(BASE_DIR / "backups")))

DAYS = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота"]
TIME_SLOTS = [
    "09:00-10:30", "10:40-12:10", "12:40-14:10", "14:20-15:50",
    "16:20-17:50", "18:00-19:30", "19:40-21:10",
]
WEEK_BOTH, WEEK_ODD, WEEK_EVEN = "обе", "нечётная", "чётная"
WEEKS = [WEEK_BOTH, WEEK_ODD, WEEK_EVEN]
WEEK_LABELS = {
    WEEK_BOTH: "Каждую неделю",
    WEEK_ODD: "I · нечётная (числитель)",
    WEEK_EVEN: "II · чётная (знаменатель)",
}
COLORS_BY_TYPE = {
    "лекция": {"color": "blue"},
    "практика": {"color": "green"},
    "лабораторная": {"color": "orange"},
    "семинар": {"color": "pink"},
    "default": {"color": "auto"},
}
FORMAT_ICONS = {"очно": "🏛", "дистанционно": "💻", "гибрид": "🔀"}
DAY_COLORS = ["blue", "teal", "green", "orange", "pink", "purple"]

# cnvs.app: абсолютные координаты левого верхнего угла текста.
GRID_X, GRID_Y = 200, 320
TIME_COL_WIDTH = 200
CARD_WIDTH, CARD_HEIGHT = 420, 560
COL_GAP, ROW_GAP = 32, 32
SUBCELL_GAP = 24
CARD_PADDING = 20
