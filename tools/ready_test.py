"""Offline readiness checks. The older optional project and screenshot-prefix arguments are accepted."""
from pathlib import Path
import sys
from unittest.mock import patch

from test_env import isolate, load_app


def run(project=None):
    m = load_app(project)
    isolate(m)
    for ui in ('zh', 'en'):
        m.cfg['ui'] = ui
        fix, download, install = m.L('修复', 'FIX'), m.L('下载', 'DOWNLOAD'), m.L('安装', 'INSTALL')
        with patch.object(m, 'nvidia_gpu', return_value='Test GPU'), patch.object(m, 'LLM_GPU_LAYERS', -1), \
             patch.object(m, 'ollama_installed', return_value=True) as installed, \
             patch.object(m, 'ollama_snapshot', return_value={'tripped': False}) as snapshot:
            def check(row, level, action):
                if (row[0], row[2]) != (level, action):
                    raise AssertionError((ui, row, level, action))

            for state, level, action in (
                ('ok', 'ok', None), ('loading', 'info', None), ('nogpu', 'fail', None),
                ('nolib', 'fail', fix), ('noyoudao', 'fail', download),
                ('nomodel', 'fail', download), ('error', 'fail', fix),
            ):
                m.eng.wh_state = state
                check(m.readiness('ok')[0], level, action)
            check(m.readiness('ok')[1], 'ok', None)
            check(m.readiness('no_model')[1], 'fail', download)
            down = m.readiness('down')[1]
            check(down, 'warn', None)
            snapshot.return_value = {'tripped': True}
            paused = m.readiness('down')[1]
            check(paused, 'warn', None)
            if paused[1] == down[1]:
                raise AssertionError('Paused retries need a distinct status')
            installed.return_value = False
            check(m.readiness('down')[1], 'fail', install)
    print('readiness OK (zh, en)')


if __name__ == '__main__':
    run(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
