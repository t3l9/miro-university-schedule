"""Транзакционное SQLite-хранилище недельной доски с журналом фаз."""
import json
from pathlib import Path
from datetime import datetime, timezone

from .config import STORAGE_FILE, BACKUP_DIR
from .repository import repository
from . import weekly_state

def _read_legacy(path):
    if not path.exists():
        return weekly_state.empty_state()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise RuntimeError(f'Не удалось прочитать {path.name}; миграция отменена.') from exc
    if not isinstance(data,dict) or data.get('provider') != 'cnvs':
        raise ValueError('Это хранилище другого провайдера. Используйте отдельный STORAGE_FILE для cnvs.app.')
    return data


def repo():
    return repository(str(Path(STORAGE_FILE).resolve()), _read_legacy, weekly_state.validate, weekly_state.project, weekly_state.migrate)


def operation():
    return repo().operation()


def load():
    return repo().read()


def _write_backup(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def save(state):
    # Each phase is durable before network I/O; the operation gate remains held.
    with operation():
        repo().write(state)


def get_lesson(lesson_id):
    return load()["lessons"].get(lesson_id)


def commit(state, reason):
    with operation():
        state['revision'] += 1
        repo().write(state,academic=True,reason=reason)


def initialize():
    load()


def backup(state, board, *, board_id):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    path = BACKUP_DIR / f'board-{board_id}-{stamp}.json'
    _write_backup(path,{'schedule':state,'board':board})
    return {'board_id':board_id,'file':str(path),'created_at':stamp}
