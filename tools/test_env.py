"""Load Quill for a standalone test, with private runtime files in a temporary directory."""
import atexit
from contextlib import nullcontext
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def load_app(project=None, *, hardware=False):
    project = Path(project or Path(__file__).resolve().parents[1]).resolve()
    loader = importlib.machinery.SourceFileLoader('quill_test_app', str(project / 'app.pyw'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    read_text = Path.read_text
    settings = project / 'settings.json'

    def read_fixture(path, *args, **kwargs):
        if path == settings:
            return '{}'
        return read_text(path, *args, **kwargs)

    cpu = nullcontext() if hardware else patch.dict(os.environ, QUILL_FORCE_CPU='1')
    with cpu, patch.object(Path, 'read_text', read_fixture):
        loader.exec_module(module)
    return module


def isolate(m, *, disable_background=True):
    tmp = tempfile.TemporaryDirectory(prefix='quill-test-')
    folder = Path(tmp.name)
    m.close_log()
    m.LOG_FILE = folder / 'run.log'
    m.HIST = folder / 'history.txt'
    m.WORDS_FILE = folder / 'words.txt'
    m.SCAN_FILE = folder / 'words_scan.json'
    m.STATS = folder / 'stats.tsv'
    m.REC_DIR = folder / 'recordings'
    m.cfg['save_audio'] = False
    m.save_cfg = lambda: (folder / 'settings.json').write_text(
        json.dumps(m.cfg, ensure_ascii=False), encoding='utf-8')
    def unexpected_quit():
        raise SystemExit('Test window closed before completion')

    # Production quit_app can kill a shared Ollama and unconditionally exit 0.
    m.quit_app = unexpected_quit
    if disable_background:
        m.App.ollama_loop = lambda self: None
        m.App.words_loop = lambda self: None
        m.App.prewarm = lambda self: None
    atexit.register(tmp.cleanup)
    atexit.register(m.close_log)
    return folder
