"""Report readiness only after the visible window reaches the Qt event loop."""
import json
import os
from pathlib import Path
import tempfile

from core.startup_log import log_app_event


def report_startup_ready(marker, version):
    if not marker:
        return True
    temporary = None
    try:
        target = Path(marker)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode='w', encoding='utf-8') as stream:
            temporary = Path(stream.name)
            json.dump({'version': version, 'pid': os.getpid()}, stream)
        os.replace(temporary, target)
        return True
    except OSError as exc:
        log_app_event('startup_health_write_failed', message=str(exc))
        return False
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
