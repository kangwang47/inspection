"""Small, failure-tolerant startup and lifecycle log for the installed app."""
from datetime import datetime
import json
import os
from pathlib import Path
import threading

_LOCK = threading.Lock()


def _log_path():
    root = os.environ.get('INSPECTION_SUITE_DEPLOY_ROOT')
    if root:
        base = Path(root)
    else:
        base = Path(__file__).resolve().parents[2]
    return base / 'logs' / 'startup.log'


def log_app_event(event, **details):
    """Append a timestamped JSON record; never let logging prevent app startup."""
    record = {
        'timestamp': datetime.now().astimezone().isoformat(timespec='milliseconds'),
        'source': 'application',
        'event': str(event),
        'pid': os.getpid(),
        **details,
    }
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + '\n'
        with _LOCK, path.open('a', encoding='utf-8', errors='replace') as log:
            log.write(line)
            log.flush()
        return True
    except OSError:
        return False
