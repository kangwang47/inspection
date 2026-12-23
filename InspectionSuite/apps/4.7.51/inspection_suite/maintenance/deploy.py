"""InspectionSuite runtime installer and version manager (Python 3.10+)."""
import argparse
import ast
import base64
from contextlib import contextmanager
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import zipfile
import uuid

APP_NAME = 'InspectionSuite'
DEFAULT_CHANNEL_URL = 'https://github.com/kangwang47/inspection/releases/latest/download/stable.json'
MAX_UPDATE_BYTES = 300 * 1024 * 1024
STARTUP_HEALTH_TIMEOUT_SECONDS = 120
DEPLOYMENT_REVISION = 4


@contextmanager
def _installation_lock(root):
    """Prevent overlapping installers from racing to publish one version dir."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / '.installation.lock'
    with path.open('a+b') as stream:
        if os.name == 'nt':
            import msvcrt
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError('Another InspectionSuite update is already running.') from exc
            unlock = lambda: (stream.seek(0), msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1))
        else:
            import fcntl
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError('Another InspectionSuite update is already running.') from exc
            unlock = lambda: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        try:
            yield
        finally:
            unlock()


def _deployment_event(root, event, **details):
    try:
        path = Path(root) / 'logs' / 'startup.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'source': 'deployment', 'event': event,
                'timestamp_epoch': time.time(), 'pid': os.getpid(), **details}) + '\n')
    except OSError:
        pass


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('utf-8')


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise ValueError('Invalid semantic version')
    return tuple(int(part) for part in value.split('.'))


def verify_channel(root, envelope):
    if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
        raise ValueError('Invalid update channel envelope')
    payload = envelope['payload']
    if not isinstance(payload, dict):
        raise ValueError('Invalid update channel payload')
    try:
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
        signature = base64.b64decode(envelope['signature'], validate=True)
        signed_payload = canonical_json(payload)
        key_paths = (
            Path(root) / 'ota_public_key.pem',
            Path(__file__).resolve().parent / 'ota_public_key.pem',
        )
        seen = set()
        last_error = None
        verified = False
        for public_key_path in key_paths:
            try:
                identity = public_key_path.resolve()
            except OSError:
                identity = public_key_path
            if identity in seen:
                continue
            seen.add(identity)
            if not public_key_path.is_file():
                continue
            try:
                public_key = load_pem_public_key(public_key_path.read_bytes())
                public_key.verify(signature, signed_payload)
                verified = True
                break
            except Exception as exc:
                last_error = exc
        if not verified:
            raise ValueError('No installed OTA key accepted the signature') from last_error
    except Exception as exc:
        raise ValueError('Update channel signature is invalid') from exc

    required = {'schema', 'application', 'channel', 'version', 'package_url',
                'package_sha256', 'package_size', 'requirements_sha256', 'release_notes'}
    if set(payload) != required or payload['schema'] != 1 or payload['application'] != APP_NAME:
        raise ValueError('Unsupported update channel metadata')
    if payload['channel'] != 'stable':
        raise ValueError('Unexpected update channel')
    version_tuple(payload['version'])
    if not re.fullmatch(r'[0-9a-f]{64}', str(payload['package_sha256'])):
        raise ValueError('Invalid package checksum in update channel')
    if not re.fullmatch(r'[0-9a-f]{64}', str(payload['requirements_sha256'])):
        raise ValueError('Invalid dependency fingerprint in update channel')
    size = payload['package_size']
    if not isinstance(size, int) or size <= 0 or size > MAX_UPDATE_BYTES:
        raise ValueError('Invalid package size in update channel')
    if not isinstance(payload['release_notes'], str) or len(payload['release_notes']) > 12000:
        raise ValueError('Invalid release notes in update channel')
    validate_update_url(payload['package_url'])
    return payload


def validate_update_url(url):
    parsed = urlparse(str(url))
    if parsed.scheme != 'https' or parsed.port or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('Update URLs must be clean HTTPS GitHub URLs')
    trusted_raw = (parsed.hostname == 'raw.githubusercontent.com'
                   and parsed.path.startswith('/kangwang47/www/main/releases/'))
    trusted_release = (parsed.hostname == 'github.com'
                      and re.fullmatch(
                          r'/kangwang47/inspection/releases/download/inspectionsuite-v\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?/InspectionSuite_V\d+\.\d+\.\d+_AppUpdate\.zip',
                          parsed.path))
    if not (trusted_raw or trusted_release):
        raise ValueError('Update URL is outside the trusted public release space')
    return str(url)


def _validate_response_url(url, label):
    parsed = urlparse(str(url))
    if (parsed.scheme != 'https' or parsed.hostname not in {
            'raw.githubusercontent.com', 'github.com', 'release-assets.githubusercontent.com'}
            or parsed.port or parsed.username or parsed.password):
        raise ValueError(f'{label} redirected to an untrusted host')


def _retryable_download_error(exc):
    if isinstance(exc, HTTPError):
        return exc.code in {408, 425, 429, 500, 502, 503, 504}
    if isinstance(exc, URLError):
        return isinstance(exc.reason, (OSError, HTTPException))
    return isinstance(exc, (OSError, HTTPException))


def _download_with_curl(url, destination, max_bytes, timeout):
    """Use Windows' Schannel-backed curl when Python TLS cannot reach GitHub."""
    if os.name != 'nt':
        return None
    system_curl = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'curl.exe'
    executable = str(system_curl) if system_curl.is_file() else (
        shutil.which('curl.exe') or shutil.which('curl')
    )
    if not executable:
        return None
    max_time = max(300, min(1200, int(timeout) * 10))
    command = [
        executable, '--fail', '--location', '--silent', '--show-error',
        '--retry', '2', '--retry-delay', '1', '--retry-connrefused',
        '--proto', '=https', '--proto-redir', '=https', '--max-redirs', '5',
        '--connect-timeout', '15', '--max-time', str(max_time),
        '--max-filesize', str(int(max_bytes)),
        '--user-agent', 'InspectionSuite-Updater/1',
        '--output', str(destination), '--write-out', '\n%{url_effective}', str(url),
    ]
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding='utf-8', errors='replace',
                                timeout=max_time + 15, creationflags=creationflags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        Path(destination).unlink(missing_ok=True)
        raise ConnectionError(f'Windows curl could not complete the GitHub download: {exc}') from exc
    if result.returncode != 0:
        Path(destination).unlink(missing_ok=True)
        detail = result.stderr.strip()[-1000:]
        raise ConnectionError(f'Windows curl failed to download the GitHub file: {detail or result.returncode}')
    effective_urls = result.stdout.strip().splitlines()
    if not effective_urls:
        Path(destination).unlink(missing_ok=True)
        raise ConnectionError('Windows curl did not report the final download URL')
    _validate_response_url(effective_urls[-1], 'Download')
    digest = hashlib.sha256()
    total = 0
    with Path(destination).open('rb') as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                Path(destination).unlink(missing_ok=True)
                raise ValueError('Downloaded file exceeds the size limit')
            digest.update(chunk)
    return total, digest.hexdigest()


def _download_url(url, destination, max_bytes, timeout, expected_size=None, root=None):
    """Download with short retries, then fall back to Windows curl if available."""
    destination = Path(destination)
    last_error = None
    attempts = 3
    for attempt in range(attempts):
        digest = hashlib.sha256()
        total = 0
        last_reported = 0
        if expected_size is not None and attempt:
            print(f'OTA_PROGRESS:0:{expected_size}', flush=True)
        request = Request(str(url), headers={'User-Agent': 'InspectionSuite-Updater/1'})
        try:
            with urlopen(request, timeout=timeout) as response:
                _validate_response_url(response.geturl(), 'Download')
                with destination.open('wb') as output:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes or (expected_size is not None and total > expected_size):
                            raise ValueError('Downloaded file exceeds the expected size limit')
                        digest.update(chunk)
                        output.write(chunk)
                        if (expected_size is not None and
                                (total - last_reported >= 2 * 1024 * 1024 or total == expected_size)):
                            print(f'OTA_PROGRESS:{total}:{expected_size}', flush=True)
                            last_reported = total
            return total, digest.hexdigest()
        except (HTTPError, URLError, OSError, HTTPException) as exc:
            destination.unlink(missing_ok=True)
            last_error = exc
            if not _retryable_download_error(exc) or attempt + 1 >= attempts:
                break
            if root is not None:
                _deployment_event(root, 'ota_download_retry', attempt=attempt + 1, error=str(exc))
            time.sleep(0.75 * (attempt + 1))

    if root is not None:
        _deployment_event(root, 'ota_curl_fallback_started', error=str(last_error or 'unknown error'))
    try:
        fallback = _download_with_curl(url, destination, max_bytes, timeout)
    except ValueError:
        raise
    except Exception as exc:
        destination.unlink(missing_ok=True)
        if root is not None:
            _deployment_event(root, 'ota_curl_fallback_failed', error=str(exc))
        fallback = None
        curl_error = exc
    else:
        curl_error = None
    if fallback is not None:
        total, digest_hex = fallback
        if expected_size is not None:
            print(f'OTA_PROGRESS:{total}:{expected_size}', flush=True)
        if root is not None:
            _deployment_event(root, 'ota_curl_fallback_succeeded', bytes=total)
        return total, digest_hex
    detail = str(last_error or curl_error or 'No supported download method is available')
    raise ConnectionError(
        'Could not reach the GitHub update server after retries. Check the network or proxy, '
        f'then try again. Details: {detail}'
    ) from (last_error or curl_error)


def user_data_directory(root):
    """Keep user state outside the install tree so upgrades/uninstall preserve it."""
    if os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    elif sys.platform == 'darwin':
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')
    migration_started = time.monotonic()
    destination = base / APP_NAME / 'data'
    root = Path(root)
    destination.mkdir(parents=True, exist_ok=True)
    migration_id = hashlib.sha256(str(root.resolve()).encode('utf-8')).hexdigest()[:16]
    migration_marker = destination / f'.migration_{migration_id}.json'
    if migration_marker.is_file():
        _deployment_event(root, "migration_cached", elapsed_seconds=time.monotonic() - migration_started)
        return destination
    _deployment_event(root, "migration_started")

    def copy_missing(source_root, target_root):
        if not source_root.is_dir() or source_root.resolve() == target_root.resolve():
            return
        for source in source_root.rglob('*'):
            if source.is_symlink():
                continue
            target = target_root / source.relative_to(source_root)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            elif source.is_file() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)

    for folder in ('data', 'backup', 'i18n_dictionaries', 'Repeatability_ZIP_Output'):
        copy_missing(root / folder, destination / folder)
    for filename in ('image_classification_ui_state.json',):
        source = root / filename
        target = destination / filename
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    _write_json_atomic(migration_marker, {"completed": True, "source": str(root)})
    _deployment_event(root, "migration_completed", elapsed_seconds=time.monotonic() - migration_started)
    return destination


def fetch_channel(root, channel_url=DEFAULT_CHANNEL_URL):
    parsed = urlparse(channel_url)
    accepted_channel = (
        parsed.hostname == 'github.com'
        and parsed.path == '/kangwang47/inspection/releases/latest/download/stable.json'
    ) or (
        parsed.hostname == 'raw.githubusercontent.com'
        and parsed.path == '/kangwang47/www/main/releases/ota/stable.json'
    )
    if (parsed.scheme != 'https' or not accepted_channel or parsed.port
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('Update channel URL is not trusted')
    with tempfile.TemporaryDirectory(prefix='InspectionSuite_channel_') as temp_dir:
        channel_path = Path(temp_dir) / 'stable.json'
        size, _digest = _download_url(channel_url, channel_path, 256 * 1024, timeout=20, root=root)
        if size > 256 * 1024:
            raise ValueError('Update channel is too large')
        data = channel_path.read_bytes()
    envelope = json.loads(data.decode('utf-8'))
    return verify_channel(root, envelope)


def current_version(root):
    current = root / 'current.json'
    if not current.is_file():
        return None
    return json.loads(current.read_text(encoding='utf-8'))['version']


def check_ota(root, channel_url=DEFAULT_CHANNEL_URL):
    payload = fetch_channel(root, channel_url)
    installed = current_version(root)
    if installed is not None and version_tuple(payload['version']) <= version_tuple(installed):
        return {'status': 'up_to_date', 'current_version': installed}
    return {'status': 'update_available', **payload, 'current_version': installed}


def _requirements_hash(app_dir):
    path = app_dir / 'inspection_suite' / 'requirements.txt'
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _install_ota_unlocked(root, channel_url=DEFAULT_CHANNEL_URL):
    result = check_ota(root, channel_url)
    if result['status'] != 'update_available':
        return result
    active = current_version(root)
    if active:
        old_hash = _requirements_hash(root / 'apps' / active)
        incoming_hash = _requirements_hash_from_channel(result)
        if old_hash != incoming_hash:
            raise ValueError('This update changes runtime dependencies; install the matching deployment package manually')

    cache = root / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix='ota_', suffix='.zip', dir=cache)
    os.close(fd)
    path = Path(filename)
    try:
        total, digest_hex = _download_url(
            result['package_url'], path, min(MAX_UPDATE_BYTES, result['package_size']), timeout=60,
            expected_size=result['package_size'], root=root,
        )
        if total != result['package_size'] or digest_hex != result['package_sha256']:
            raise ValueError('Downloaded update package failed its size or SHA-256 check')
        with zipfile.ZipFile(path) as archive:
            requirements = archive.read('inspection_suite/requirements.txt')
        if hashlib.sha256(requirements).hexdigest() != result['requirements_sha256']:
            raise ValueError('Update runtime dependency fingerprint does not match signed channel')
        app = _update_unlocked(root, path, activate=False, reuse=True)
        if app.name != result['version']:
            raise ValueError('Update package version does not match signed channel')
        select(root, app.name, pending_health_check=True)
        return {'status': 'installed', 'version': app.name, 'previous_version': active}
    finally:
        path.unlink(missing_ok=True)


def install_ota(root, channel_url=DEFAULT_CHANNEL_URL):
    with _installation_lock(root):
        return _install_ota_unlocked(root, channel_url)


def _requirements_hash_from_channel(payload):
    return payload['requirements_sha256']


def _write_json_atomic(path, payload):
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)



def _launch_app(root, version):
    app = root / 'apps' / version / 'inspection_suite'
    entry = app / 'main.py'
    if not entry.is_file():
        raise FileNotFoundError(f'Installed application entry point is missing: {entry}')
    data = user_data_directory(root)
    logs = Path(root) / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / 'startup.log'
    marker = data / f'.startup_ok_{version}_{uuid.uuid4().hex}.json'
    marker.unlink(missing_ok=True)
    env = dict(os.environ, INSPECTION_SUITE_DATA_DIR=str(data),
               INSPECTION_SUITE_DEPLOY_ROOT=str(root),
               INSPECTION_SUITE_STARTUP_HEALTH_FILE=str(marker))
    if os.name != 'nt':
        return subprocess.call([str(runtime_python(root)), str(entry)], cwd=app, env=env)

    try:
        with log_path.open('a', encoding='utf-8', errors='replace') as log:
            log.write(f'\n--- Starting InspectionSuite {version} ---\n')
            log.flush()
            process = subprocess.Popen(
                [str(runtime_python(root, windowed=False)), str(entry)], cwd=app, env=env,
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            deadline = time.monotonic() + STARTUP_HEALTH_TIMEOUT_SECONDS
            while time.monotonic() < deadline and process.poll() is None:
                if marker.is_file():
                    log.write('--- Startup health check passed ---\n')
                    log.flush()
                    marker.unlink(missing_ok=True)
                    return 0
                time.sleep(.25)
            code = process.poll()
            if code is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                reason = (f'The app did not finish its startup check within '
                          f'{STARTUP_HEALTH_TIMEOUT_SECONDS} seconds.')
            else:
                reason = f'The app exited during startup (exit code {code}).'
            log.write(f'--- Startup failed: {reason} ---\n')
            log.flush()
        try:
            details = log_path.read_text(encoding='utf-8', errors='replace')[-6000:]
        except OSError:
            details = ''
        message = f'{reason}\n\nStartup log: {log_path}'
        if details.strip():
            message += f'\n\n{details}'
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, 'InspectionSuite startup error', 0x10)
        return code if code not in (None, 0) else 1
    finally:
        marker.unlink(missing_ok=True)


def start_app(root):
    _deployment_event(root, "launch_requested")
    current_path = root / 'current.json'
    selected = json.loads(current_path.read_text(encoding='utf-8'))
    version = selected['version']
    version_tuple(version)
    if not selected.get('pending_health_check'):
        return _launch_app(root, version)

    previous = selected.get('previous')
    if not previous or not (root / 'apps' / previous / 'inspection_suite/main.py').is_file():
        selected.pop('pending_health_check', None)
        _write_json_atomic(current_path, selected)
        return _launch_app(root, version)

    data = user_data_directory(root)
    marker = data / f'.startup_ok_{version}_{uuid.uuid4().hex}.json'
    marker.unlink(missing_ok=True)
    app = root / 'apps' / version / 'inspection_suite'
    env = dict(os.environ, INSPECTION_SUITE_DATA_DIR=str(data),
               INSPECTION_SUITE_DEPLOY_ROOT=str(root),
               INSPECTION_SUITE_STARTUP_HEALTH_FILE=str(marker))
    if os.name == 'nt':
        logs = root / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / 'startup.log').open('a', encoding='utf-8') as log:
            log.write(f'\n--- OTA startup check: {version}, marker: {marker.name} ---\n')
            log.flush()
            process = subprocess.Popen([str(runtime_python(root)), str(app / 'main.py')],
                cwd=app, env=env, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    else:
        process = subprocess.Popen([str(_windowed_runtime_python(root)), str(app / 'main.py')], cwd=app, env=env)
    deadline = time.monotonic() + STARTUP_HEALTH_TIMEOUT_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        if marker.is_file():
            selected.pop('pending_health_check', None)
            _write_json_atomic(current_path, selected)
            marker.unlink(missing_ok=True)
            return process.wait()
        time.sleep(.25)

    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    failed = {'version': version, 'previous': previous, 'failed_at': int(time.time()),
              'reason': 'startup health check did not complete'}
    _write_json_atomic(root / 'last_update_failure.json', failed)
    select(root, previous)
    print(f'[OTA] {version} failed startup health check; rolled back to {previous}', file=sys.stderr)
    return _launch_app(root, previous)

def runtime_python(root, windowed=False):
    """Resolve either a venv runtime or the bundled embeddable installer runtime."""
    runtime = root / 'runtime'
    if os.name == 'nt':
        candidates = ([runtime / 'pythonw.exe', runtime / 'Scripts/pythonw.exe', runtime / 'python.exe', runtime / 'Scripts/python.exe']
                      if windowed else [runtime / 'python.exe', runtime / 'Scripts/python.exe'])
        return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    return runtime / 'bin/python'


def _windowed_runtime_python(root):
    if os.name == 'nt':
        runtime = root / 'runtime'
        candidates = (runtime / 'pythonw.exe', runtime / 'Scripts/pythonw.exe')
        return next((candidate for candidate in candidates if candidate.is_file()), runtime_python(root))
    return runtime_python(root)


def _update_unlocked(root, archive, activate=True, reuse=False):
    versions = root / 'apps'
    versions.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        entries = [item for item in z.infolist() if not item.is_dir()]
        if len(entries) > 10000 or sum(item.file_size for item in entries) > 1024 * 1024 * 1024:
            raise ValueError('Application archive exceeds extraction limits')
        if any(item.file_size > 300 * 1024 * 1024 for item in entries):
            raise ValueError('Application archive contains an oversized file')
        manifest = json.loads(z.read('manifest.json'))
        version = manifest['version']
        if not re.fullmatch(r'\d+\.\d+\.\d+', version):
            raise ValueError('Invalid version')
        version_source = ast.parse(z.read('inspection_suite/core/__init__.py').decode('utf-8-sig'))
        payload_versions = [node.value.value for node in version_source.body
                            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                            and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
        if payload_versions != [version]:
            raise ValueError('Application version does not match manifest')
        destination = versions / version
        if destination.exists():
            if not reuse:
                raise ValueError('Version already installed; no files overwritten')
            for name, digest in manifest['files'].items():
                rel = PurePosixPath(name)
                if rel.is_absolute() or '..' in rel.parts or '\\' in name or ':' in name:
                    raise ValueError('Unsafe archive path')
                if hashlib.sha256(destination.joinpath(*rel.parts).read_bytes()).hexdigest() != digest:
                    raise ValueError('Installed files changed: ' + name)
            return destination
        files = manifest['files']
        actual = [i.filename for i in entries if i.filename != 'manifest.json']
        if set(actual) != set(files) or len(actual) != len(set(actual)):
            raise ValueError('Archive manifest mismatch')
        with tempfile.TemporaryDirectory(dir=versions) as temp:
            stage = Path(temp)
            for name, digest in files.items():
                rel = PurePosixPath(name)
                if rel.is_absolute() or '..' in rel.parts or '\\' in name or ':' in name:
                    raise ValueError('Unsafe archive path')
                content = z.read(name)
                if hashlib.sha256(content).hexdigest() != digest:
                    raise ValueError('Checksum mismatch: ' + name)
                target = stage.joinpath(*rel.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            if not (stage / 'inspection_suite/main.py').is_file():
                raise ValueError('Missing application entry point')
            for attempt in range(6):
                try:
                    stage.rename(destination)
                    break
                except FileExistsError:
                    if reuse:
                        for name, digest in files.items():
                            rel = PurePosixPath(name)
                            installed_file = destination.joinpath(*rel.parts)
                            if not installed_file.is_file() or hashlib.sha256(installed_file.read_bytes()).hexdigest() != digest:
                                raise ValueError('Installed version differs from this update package: ' + name)
                        return destination
                    raise ValueError('Version appeared during installation; no files were overwritten')
                except PermissionError as exc:
                    if destination.exists():
                        if reuse:
                            for name, digest in files.items():
                                rel = PurePosixPath(name)
                                installed_file = destination.joinpath(*rel.parts)
                                if not installed_file.is_file() or hashlib.sha256(installed_file.read_bytes()).hexdigest() != digest:
                                    raise ValueError('Installed version differs from this update package: ' + name)
                            return destination
                        raise ValueError('Version appeared during installation; no files were overwritten') from exc
                    if attempt == 5:
                        raise PermissionError(
                            f'Windows could not activate version {version} in {versions}. '
                            'Close InspectionSuite and pause folder synchronization, then retry.') from exc
                    time.sleep(0.25 * (2 ** attempt))
    if activate:
        select(root, version)
    return destination


def update(root, archive, activate=True, reuse=False):
    with _installation_lock(root):
        return _update_unlocked(root, archive, activate=activate, reuse=reuse)


def select(root, version, pending_health_check=False):
    if not re.fullmatch(r'\d+\.\d+\.\d+', version) or not (root / 'apps' / version / 'inspection_suite/main.py').is_file():
        raise ValueError('Version is not installed')
    current = root / 'current.json'
    previous = json.loads(current.read_text())['version'] if current.exists() else None
    temp = root / 'current.json.tmp'
    payload = {'version': version, 'previous': previous}
    if pending_health_check:
        payload['pending_health_check'] = True
    temp.write_text(json.dumps(payload), encoding='utf-8')
    temp.replace(current)


def main(argv=None):
    parser = argparse.ArgumentParser()
    release_file = Path(__file__).resolve().parent / 'release.json'
    if release_file.is_file():
        parser.add_argument('--version', action='version', version='InspectionSuite ' + json.loads(release_file.read_text())['version'])
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('install', 'update'):
        sub.add_parser(command).add_argument('package', type=Path)
    sub.add_parser('switch').add_argument('version')
    sub.add_parser('rollback')
    check = sub.add_parser('check-ota')
    check.add_argument('--channel-url', default=DEFAULT_CHANNEL_URL)
    check.add_argument('--json', action='store_true')
    install = sub.add_parser('install-ota')
    install.add_argument('--channel-url', default=DEFAULT_CHANNEL_URL)
    sub.add_parser('start')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if args.command in ('install', 'update'):
        app = update(root, args.package, activate=args.command == "update", reuse=args.command == "install")
        if args.command == 'install':
            if sys.version_info < (3, 10):
                raise RuntimeError('Python 3.10+ required')
            if not runtime_python(root).exists():
                import venv
                venv.EnvBuilder(with_pip=True).create(root / 'runtime')
            subprocess.run([str(runtime_python(root)), '-m', 'pip', 'install', '-r', str(app / 'inspection_suite/requirements.txt')], check=True)
            select(root, app.name)
    elif args.command == 'switch':
        select(root, args.version)
    elif args.command == 'rollback':
        previous = json.loads((root / 'current.json').read_text()).get('previous')
        select(root, previous or '')
    elif args.command == 'check-ota':
        result = check_ota(root, args.channel_url)
        print(json.dumps(result, ensure_ascii=True))
    elif args.command == 'install-ota':
        result = install_ota(root, args.channel_url)
        print(json.dumps(result, ensure_ascii=True))
    elif args.command == 'start':
        return start_app(root)
    return 0


def _show_native_error_dialog(argv):
    """OTA errors are presented by the application update dialog, not a launcher popup."""
    commands = {'install', 'update', 'switch', 'rollback', 'check-ota', 'install-ota', 'start'}
    command = next((arg for arg in list(argv)[1:] if arg in commands), None)
    return command not in {'check-ota', 'install-ota'}

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        details = traceback.format_exc()
        root = Path(__file__).resolve().parent
        if '--root' in sys.argv:
            try:
                root = Path(sys.argv[sys.argv.index('--root') + 1]).resolve()
            except (IndexError, OSError):
                pass
        command = next((arg for arg in list(sys.argv)[1:]
                        if arg in {'check-ota', 'install-ota'}), None)
        if command:
            _deployment_event(root, 'ota_request_failed', action=command,
                              error=str(exc), traceback=details)
        else:
            log_path = root / 'logs' / 'startup.log'
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open('a', encoding='utf-8') as log:
                    log.write('\n--- Launcher failure ---\n' + details)
            except OSError:
                pass
        if os.name == 'nt' and _show_native_error_dialog(sys.argv):
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    None, f'InspectionSuite could not start.\n\nDetails: {log_path}\n\n{details[-6000:]}',
                    'InspectionSuite startup error', 0x10)
            except Exception:
                pass
            raise SystemExit(1)
        if not _show_native_error_dialog(sys.argv):
            if command:
                print(f'OTA_ERROR: {exc}', file=sys.stderr)
            else:
                print(details, file=sys.stderr)
            raise SystemExit(1)
        raise
