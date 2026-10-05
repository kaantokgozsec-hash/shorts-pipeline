"""HyperFrames companion: start the local editor and import its exports into the clip library."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from urllib.request import urlopen

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

BASE = Path(__file__).resolve().parent
CONFIG = BASE / 'data' / 'motion_config.json'
LIBRARY = BASE / 'data' / 'motion_jobs.json'
router = APIRouter()
_lock = threading.RLock()
_process = None


def config():
    return json.loads(CONFIG.read_text(encoding='utf-8'))


def health():
    settings = config()
    address = f"http://127.0.0.1:{int(settings['port'])}"
    with urlopen(address + '/api/health', timeout=1) as response:
        status = json.load(response)
    if status.get('app') != 'jupiter-motion-studio' or Path(status.get('root', '')).resolve() != Path(settings['project']).resolve():
        raise RuntimeError('A different application is using the HyperFrames port.')
    return {'ready': True, 'url': address}


def ensure_started():
    global _process
    with _lock:
        try:
            return health()
        except (OSError, ValueError, RuntimeError):
            pass
        settings = config()
        project = Path(settings['project']).resolve()
        entry = project / 'motion-server.mjs'
        node = Path(settings['node']).resolve()
        if not entry.is_file() or not node.is_file():
            raise RuntimeError('HyperFrames files or Node runtime are missing. Check data/motion_config.json.')
        if _process is None or _process.poll() is not None:
            log = open(BASE / 'data' / 'motion_studio.log', 'ab')
            try:
                _process = subprocess.Popen([str(node), str(entry)], cwd=str(project), stdin=subprocess.DEVNULL,
                                            stdout=log, stderr=log,
                                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            finally:
                log.close()
        for _ in range(35):
            try:
                return health()
            except (OSError, ValueError, RuntimeError):
                time.sleep(.1)
        raise RuntimeError('HyperFrames did not start. Check data/motion_studio.log.')


def _local_mutation(request):
    origin = request.headers.get('origin')
    if origin and origin not in {'http://127.0.0.1:8555', 'http://localhost:8555'}:
        raise HTTPException(status_code=403, detail='Use the local Shorts Studio to perform this action.')


@router.get('/api/motion/status')
def status():
    try:
        return health()
    except Exception as error:
        return {'ready': False, 'error': str(error)}


@router.post('/api/motion/start')
def start(request: Request):
    _local_mutation(request)
    try:
        return ensure_started()
    except Exception as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


class ImportRequest(BaseModel):
    id: str = Field(pattern=r'^\d+-[0-9a-f]{8}$')
    title: str = Field(min_length=1, max_length=120)
    duration: float = Field(ge=5, le=30)


def library_jobs():
    with _lock:
        if not LIBRARY.exists():
            return []
        return json.loads(LIBRARY.read_text(encoding='utf-8'))


@router.post('/api/motion/import')
def import_render(payload: ImportRequest, request: Request):
    _local_mutation(request)
    settings = config()
    source = Path(settings['project']).resolve() / 'renders' / 'jobs' / (payload.id + '.mp4')
    if not source.is_file():
        raise HTTPException(status_code=404, detail='The rendered MP4 is missing.')
    # Only completed companion jobs can be imported, never arbitrary local files.
    source_jobs = Path(settings['project']).resolve() / 'studio-data' / 'jobs.json'
    records = json.loads(source_jobs.read_text(encoding='utf-8')) if source_jobs.exists() else []
    if not any(job.get('id') == payload.id and job.get('status') == 'completed' for job in records):
        raise HTTPException(status_code=409, detail='This export is not completed yet.')
    filename = 'Jupiter_Motion_' + payload.id + '.mp4'
    destination = BASE / 'output' / filename
    with _lock:
        jobs = library_jobs()
        if any(job.get('id') == 'motion_' + payload.id for job in jobs):
            return {'filename': filename, 'imported': True}
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix('.mp4.tmp')
        shutil.copy2(source, temporary)
        temporary.replace(destination)
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        short = {'filename': filename, 'title': payload.title, 'headline_banner': settings.get('engine', 'motion').upper(), 'score': None,
                 'start_time': 0, 'end_time': payload.duration, 'upload_title': payload.title,
                 'upload_description': 'A physics-based co-op climbing adventure. Wishlist Jupiter on Steam.\nhttps://store.steampowered.com/app/3970800/Jupiter/',
                 'hashtags_text': '#Jupiter #CoopGaming #IndieGame #Steam', 'exists': True}
        jobs.insert(0, {'id': 'motion_' + payload.id, 'source': 'motion', 'title': payload.title, 'url': 'Jupiter HyperFrames',
                        'status': 'completed', 'progress': 100, 'current_stage': 'HyperFrames export ready',
                        'created_at': now, 'updated_at': now, 'shorts': [short], 'logs': [], 'error': None})
        temporary_json = LIBRARY.with_suffix('.json.tmp')
        temporary_json.write_text(json.dumps(jobs, indent=2), encoding='utf-8')
        temporary_json.replace(LIBRARY)
        destination.with_suffix('.upload.txt').write_text(short['upload_title'] + '\n\n' + short['upload_description'] + '\n\n' + short['hashtags_text'], encoding='utf-8')
    return {'filename': filename, 'imported': True}
