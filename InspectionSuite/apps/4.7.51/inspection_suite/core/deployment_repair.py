"""Upgrade the Python launcher layer from the verified application OTA payload."""
import ast
import os
from pathlib import Path
import tempfile
from core.startup_log import log_app_event


def _revision(source):
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if any(isinstance(t, ast.Name) and t.id == 'DEPLOYMENT_REVISION' for t in node.targets):
                return int(node.value.value)
    return 0


def _write_atomic(root, destination, payload):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def repair_deployment(root=None):
    configured = root or os.environ.get('INSPECTION_SUITE_DEPLOY_ROOT')
    if not configured:
        return False
    root = Path(configured)
    target = root / 'deploy.py'
    target_key = root / 'ota_public_key.pem'
    try:
        from maintenance import deploy as bundled
        payload = Path(bundled.__file__).read_bytes()
        bundled_key = Path(bundled.__file__).with_name('ota_public_key.pem')
        if not target.is_file() or not (root / 'runtime').is_dir() or not bundled_key.is_file():
            return False
        key_payload = bundled_key.read_bytes()
        with bundled._installation_lock(root):
            current = target.read_bytes()
            update_launcher = _revision(current) < _revision(payload)
            update_key = not target_key.is_file() or target_key.read_bytes() != key_payload
            if not update_launcher and not update_key:
                return False
            if update_key:
                _write_atomic(root, target_key, key_payload)
            if update_launcher:
                (root / 'deploy.py.previous').write_bytes(current)
                _write_atomic(root, target, payload)
        log_app_event('deployment_repaired', revision=_revision(payload),
                      launcher_updated=update_launcher, key_updated=update_key, path=str(target))
        return True
    except Exception as exc:
        log_app_event('deployment_repair_failed', message=str(exc))
        return False
