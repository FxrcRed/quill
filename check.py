"""改完一键检查：.venv\\Scripts\\python.exe check.py [ui] [prompt] [all]
按 git 里改过的 .py / .pyw 挑着跑：语法 + pyflakes → 动了 app.pyw（或 all）就停掉 Quill 跑 e2e 英文 / 中文
→ ui：ui_test en / zh → prompt：eval_run all → check_public → 动了 app.pyw 就重启 Quill 看 run.log。
每步一行「通过 / 没过」，没过的打出输出的最后几行；全过 exit 0。"""
import base64, json, os, re, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent; PY = str(HERE / '.venv' / 'Scripts' / 'python.exe')
ENV = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
args, ok = set(sys.argv[1:]), True

def run(cmd): r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, encoding='utf-8', errors='replace', env=ENV); return r.returncode, r.stdout + r.stderr

def step(name, cmd, good=lambda c, o: c == 0):
    global ok
    c, out = run(cmd); passed = bool(good(c, out)); ok &= passed
    print(('通过  ' if passed else '没过  ') + name, flush=True)
    if not passed: print('\n'.join('      ' + l for l in out.strip().splitlines()[-15:]), flush=True)

def ps(cmd):
    enc = base64.b64encode(("$ProgressPreference = 'SilentlyContinue'; " + cmd).encode('utf-16le')).decode('ascii')
    return run(['powershell', '-NoProfile', '-EncodedCommand', enc])

def ps_q(s): return "'" + str(s).replace("'", "''") + "'"

def stop_quill():
    pyw, app_path = ps_q(HERE / '.venv' / 'Scripts' / 'pythonw.exe'), ps_q(HERE / 'app.pyw')
    return ps(f"$pythonw = {pyw}; $quillApp = {app_path}; "
              "$appArg = '(?i)(?:^|\\s)\"?(?:app\\.pyw|' + [regex]::Escape($quillApp) + ')\"?\\s*$'; "
              "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" -ErrorAction Stop | "
              "Where-Object { $_.ExecutablePath -eq $pythonw -and $_.CommandLine -match $appArg } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop }")

def start_quill():
    pyw, app_path, root = ps_q(HERE / '.venv' / 'Scripts' / 'pythonw.exe'), ps_q(HERE / 'app.pyw'), ps_q(HERE)
    return ps(f"$result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{ "
              f"CommandLine = '\"{{0}}\" \"{{1}}\"' -f {pyw}, {app_path}; CurrentDirectory = {root} }} -ErrorAction Stop; "
              "if ($result.ReturnValue -ne 0) { throw \"Quill start failed: $($result.ReturnValue)\" }")

def eval_ok():
    """eval_run 每次存一份 eval_out\\<时间>.json：每套用例没过的条数不比上一次跑这套时多（zhzh 有 3 条不送模型的同音字用例一直没过）。"""
    runs = [json.loads(f.read_text(encoding='utf-8'))['sets'] for f in sorted((HERE / 'eval_out').glob('2*.json'))]
    bad = lambda s: sum(bool(r.get('bad')) for r in s['rows'])
    for w, s in runs[-1].items():
        old = next((r[w] for r in reversed(runs[:-1]) if w in r), None)
        if old is not None and bad(s) > bad(old): return False
    return True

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

def main():
    global ok
    files = [l[3:].strip('"') for l in run(['git', 'status', '--porcelain'])[1].splitlines() if l[:2].strip() != 'D' and l.rstrip('"').endswith(('.py', '.pyw'))]
    app = 'app.pyw' in files or 'all' in args
    print('改过的：', ' '.join(files) or '（没有）', flush=True)
    if files:
        step('语法', [PY, '-m', 'py_compile', *files])
        flakes = next((p for p in ([PY], ['py']) if run([*p, '-c', 'import pyflakes'])[0] == 0), None)  # venv 里没有就借系统 Python 的
        if flakes: step('pyflakes', [*flakes, '-m', 'pyflakes', *files])
        else: print('跳过  pyflakes（没装：py -m pip install pyflakes）')
    if app:
        stop_quill()  # e2e / ui_test 要独占麦克风和快捷键
        e2e = lambda c, o: c == 0 and 'release -> english' in o and '出错' not in o
        step('e2e 英文', [PY, 'e2e_test.py'], e2e)
        step('e2e 说中文出中文', [PY, 'e2e_test.py', 'zhzh'], e2e)
    if 'ui' in args:
        for lg in ('en', 'zh'): step(f'ui_test {lg}（没对齐若是常用词窗口最底一条，看截图，常是误报）', [PY, 'ui_test.py', lg], lambda c, o: re.search(r'漏翻 0 处，没对齐 0 处', o))
    if 'prompt' in args:
        step('eval_run all（和上次比，没过的检查没变多）', [PY, 'eval_run.py', 'all'], lambda c, o: c == 0 and eval_ok())
    step('check_public', [PY, 'check_public.py'])
    if app:
        tailer = LogTailer(HERE / 'run.log')
        sc, sout = start_quill()  # 经 WMI 起：不在 Claude 的作业对象里
        log = ''
        if sc == 0:
            for _ in range(30):
                time.sleep(1)
                log = tailer.poll()
                if '改错模型已预热' in log or '出错' in log: break
        passed = sc == 0 and '识别模型已加载' in log and '出错' not in log; ok &= passed
        print(('通过  ' if passed else '没过  ') + '重启 Quill，run.log 没有「出错」')
        if not passed: print('\n'.join('      ' + l for l in (sout if sc != 0 else log).strip().splitlines()[-15:]))
    print('全部通过' if ok else '有没过的，见上面')
    sys.exit(0 if ok else 1)

if __name__ == '__main__':
    main()
