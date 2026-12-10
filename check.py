"""维护检查：check.py [ui] [prompt] [all]。改 app 或 all 会独占运行 e2e，再恢复原实例状态。"""
import base64
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = str(HERE / '.venv' / 'Scripts' / 'python.exe')
ENV = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}

def run(cmd):
    r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, encoding='utf-8', errors='replace', env=ENV)
    return r.returncode, r.stdout + r.stderr

def step(name, cmd, show=None):
    code, out = run(cmd)
    passed = code == 0
    print(('通过  ' if passed else '没过  ') + name, flush=True)
    lines = out.splitlines()
    selected = filter(show, lines) if show else ()
    if not passed:
        selected = lines[-15:]
    for line in selected:
        print('      ' + line, flush=True)
    return passed

def ps(cmd):
    enc = base64.b64encode(("$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; " + cmd).encode('utf-16le')).decode('ascii')
    return run(['powershell', '-NoProfile', '-EncodedCommand', enc])

def ps_q(s): return "'" + str(s).replace("'", "''") + "'"

def process_query():
    pyw, app_path = ps_q(HERE / '.venv' / 'Scripts' / 'pythonw.exe'), ps_q(HERE / 'app.pyw')
    base = ps_q(HERE / '.python' / 'pythonw.exe')
    return (f"$pythonw = {pyw}; $basePythonw = {base}; $quillApp = {app_path}; "
            "$fullArg = '(?i)(?:^|\\s)\"?' + [regex]::Escape($quillApp) + '\"?\\s*$'; "
            "$localArg = '(?i)(?:^|\\s)\"?app\\.pyw\"?\\s*$'; "
            "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" -ErrorAction Stop | "
            "Where-Object { ($_.ExecutablePath -in @($pythonw, $basePythonw) -and $_.CommandLine -match $fullArg) "
            "-or ($_.ExecutablePath -eq $pythonw -and $_.CommandLine -match $localArg) }")

def quill_pids():
    code, out = ps(process_query() + " | ForEach-Object { $_.ProcessId }")
    if code:
        raise RuntimeError('读取 Quill 进程失败：' + out.strip())
    return [int(pid) for pid in out.split()]

def stop_quill(pids):
    ids = ','.join(str(pid) for pid in pids)
    return ps(process_query() + f" | Where-Object {{ $_.ProcessId -in @({ids}) }} | "
              "ForEach-Object { $targetId = $_.ProcessId; "
              "try { Stop-Process -Id $targetId -Force -ErrorAction Stop } "
              "catch { if (Get-Process -Id $targetId -ErrorAction SilentlyContinue) { throw } } }")

def start_quill():
    pyw, app_path, root = ps_q(HERE / '.venv' / 'Scripts' / 'pythonw.exe'), ps_q(HERE / 'app.pyw'), ps_q(HERE)
    return ps(f"$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ "
              f"CommandLine = '\"{{0}}\" \"{{1}}\"' -f {pyw}, {app_path}; CurrentDirectory = {root} }} -ErrorAction Stop; "
              "if ($result.ReturnValue -ne 0) { throw \"Quill start failed: $($result.ReturnValue)\" }")

def python_files(all_files):
    command = (['ls-files', '-z', '--cached', '--others', '--exclude-standard'] if all_files else
               ['status', '--porcelain=v1', '-z', '--untracked-files=all'])
    result = subprocess.run(['git', *command], cwd=HERE, stdout=subprocess.PIPE, check=True)
    entries = iter(result.stdout.decode('utf-8').split('\0'))
    files = set()
    for entry in entries:
        if not entry:
            continue
        path = entry
        if not all_files:
            status, path = entry[:2], entry[3:]
            if 'R' in status or 'C' in status:
                next(entries)  # -z puts the destination first, followed by the source.
        if path.lower().endswith(('.py', '.pyw')) and (HERE / path).is_file():
            files.add(path)
    return sorted(files)

class LogTailer:
    """增量读取按天轮转的 run.log：跨午夜轮转后保留前半段，并补读轮转瞬间落入备份文件的尾巴。"""
    def __init__(self, path):
        self.path = Path(path)
        self.prev = self._read(self.path) or b''
        self.backups = self._scan_backups()
        self.chunks = []

    @staticmethod
    def _read(p):
        try: return p.read_bytes() if p.exists() else b''
        except OSError: return None

    def _scan_backups(self):
        out = {}
        for p in self.path.parent.glob(self.path.name + '.*'):
            try: st = p.stat(); out[p.name] = (st.st_mtime_ns, st.st_size)
            except OSError: pass
        return out

    def poll(self):
        data = self._read(self.path)
        cur_backups = self._scan_backups()
        new_names = [k for k, v in cur_backups.items() if self.backups.get(k) != v]
        if new_names:
            # 备份已落盘，再读一次 run.log 确保拿到轮转后的新文件；备份里只取 prev 之后的增量，不混入重启前旧日志
            data = self._read(self.path)
            picked = [(name, self._read(self.path.parent / name)) for name in sorted(new_names, key=lambda k: cur_backups[k][0])]
            if data is not None and all(b is not None for _, b in picked):
                self.backups = cur_backups
                for _, bdata in picked:
                    if bdata.startswith(self.prev) and len(bdata) > len(self.prev):
                        self.chunks.append(bdata[len(self.prev):])
                if data: self.chunks.append(data)
                self.prev = data
        elif data is not None:
            if data.startswith(self.prev):
                if len(data) > len(self.prev): self.chunks.append(data[len(self.prev):])
                self.prev = data
            elif data:
                self.chunks.append(data)
                self.prev = data
        return b''.join(self.chunks).decode('utf-8', errors='replace')

def restore_quill():
    if quill_pids():  # 停止失败或用户已经重新启动
        return True
    tailer = LogTailer(HERE / 'run.log')
    code, output = start_quill()
    log = ''
    if code == 0:
        for _ in range(30):
            time.sleep(1)
            log = tailer.poll()
            if '改错模型已预热' in log or '出错' in log:
                break
    passed = code == 0 and '识别模型已加载' in log and '出错' not in log
    print(('通过  ' if passed else '没过  ') + '恢复原先运行的 Quill', flush=True)
    if not passed:
        print((output or log)[-1500:], flush=True)
    return passed


def main():
    args = set(sys.argv[1:])
    files = python_files('all' in args)
    app = 'app.pyw' in files or 'all' in args
    print('检查文件：', ' '.join(files) or '（没有）', flush=True)
    ok = True
    if files:
        ok &= step('语法', [PY, '-m', 'py_compile', *files])
        launchers = [[PY]] + ([['py']] if shutil.which('py') else [])
        flakes = next((cmd for cmd in launchers if run([*cmd, '-c', 'import pyflakes'])[0] == 0), None)
        if flakes:
            ok &= step('pyflakes', [*flakes, '-m', 'pyflakes', *files])
        else:
            print('跳过  pyflakes（未安装）', flush=True)
    if app:
        for script in ('rules_test', 'ready_test', 'words_test'):
            ok &= step(script, [PY, f'tools/{script}.py'])
    original = quill_pids() if app else []
    try:
        if original:
            code, output = stop_quill(original)
            if code or quill_pids():
                raise RuntimeError('停止 Quill 失败，已中止集成检查。' + output.strip())
        if app:
            ok &= step('e2e 英文', [PY, 'e2e_test.py'])
            ok &= step('e2e 说中文出中文', [PY, 'e2e_test.py', 'zhzh'])
        if 'ui' in args:
            for lang in ('en', 'zh'):
                ok &= step(f'ui_test {lang}', [PY, 'ui_test.py', lang],
                           lambda line: line.startswith(('对齐偏移 ', '截图位置 ')) or ('漏翻' in line and '偏移' in line))
        if 'prompt' in args:
            ok &= step('eval_run all', [PY, 'eval_run.py', 'all'],
                       lambda line: line.startswith(('评测摘要 ', '评测报告 ')))
        ok &= step('check_public', [PY, 'check_public.py'])
    finally:
        if original:
            ok &= restore_quill()
    print('全部通过' if ok else '有没过的，见上面')
    return 0 if ok else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
