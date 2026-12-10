"""公开推送前检查当前受控文件和 origin/main 之后每次提交中的文件。"""
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
BAD_NAMES = {'history.txt', 'words.txt', 'words_scan.json', 'settings.json', 'run.log', 'run.prev.log', 'crash.log', 'stats.tsv',
             'selftest.out', 'handoff.md', 'handoff-log.md', 'claude.md', 'sync_archive.sh'}
BAD_DIRS = ('recordings/', 'models/', 'e2e_out/', 'eval_out/', 'eval_zh/', 'artifact/', 'scratch/', '.claude/', '.venv/', '.python/')
BAD_EXT = ('.onnx', '.bin', '.gguf', '.safetensors', '.pt', '.wav', '.mp3')
MAX_BYTES = 5 * 1024 * 1024
USER = '26' + '935'
FONT_EXT = ('.ttf', '.otf', '.woff', '.woff2')
BINARY_EXT = FONT_EXT + ('.png', '.gif', '.ico', '.webp')
FONT_STYLE = re.compile(r'[-_ ](?:regular|normal|thin|light|medium|bold|black|italic|oblique|'
                        r'semibold|demibold|extrabold|ultrabold|extralight|bolditalic|variable)$')


def git(*args):
    result = subprocess.run(['git', *args], cwd=HERE, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace').strip() or f'git {args[0]} 返回 {result.returncode}')
    return result.stdout


def records(data):
    return [os.fsdecode(item) for item in data.split(b'\0') if item]


def username_line(data):
    # 用户名全是 ASCII：同时覆盖 GBK / ANSI 等兼容编码，并识别没有 BOM 的 UTF-16。
    for encoding in ('utf-8', 'utf-16-le', 'utf-16-be'):
        pos = data.find(USER.encode(encoding))
        if pos >= 0:
            return 1 + data[:pos].count('\n'.encode(encoding))
    return None


def font_licenses(names):
    licenses = {}
    for name in names:
        p = PurePosixPath(name.lower())
        if p.suffix != '.txt':
            continue
        if p.stem.startswith('ofl-'):
            family = p.stem[4:]
        elif p.stem.endswith('-ofl'):
            family = p.stem[:-4]
        else:
            continue
        if family:
            licenses.setdefault(p.parent, set()).add(re.sub('[-_ ]', '', family))
    return licenses


def check_name(name, licenses):
    low = name.lower()
    p = PurePosixPath(low)
    if p.name in BAD_NAMES or p.name.startswith('run.log.') or '.md.bak-' in low:
        return '个人数据 / 本机文件'
    if low.startswith(BAD_DIRS):
        return '本机目录'
    if low.endswith(BAD_EXT):
        return '模型 / 音频文件'
    if 'misans' in low:
        return '许可不允许分发'
    if low.endswith(FONT_EXT):
        family = FONT_STYLE.sub('', p.stem)
        if re.sub('[-_ ]', '', family) not in licenses.get(p.parent, ()):
            return '同目录没有该字体家族的 OFL 许可'
    return None


def check_size(name, size):
    if size > MAX_BYTES and not name.lower().endswith(FONT_EXT):
        return '超过 5 MiB'
    return None


def scan():
    problems = set()
    names = records(git('ls-files', '--cached', '-z'))
    if not names:
        raise RuntimeError('Git 未列出任何受控文件')
    licenses = font_licenses(n for n in names if (HERE / n).is_file() and not (HERE / n).is_symlink())
    for name in names:
        path = HERE / name
        problem = check_name(name, licenses)
        if not problem and path.is_symlink():
            problem = '链接目标含本机用户名' if USER in os.readlink(path) else None
        elif not problem and path.is_file():
            problem = check_size(name, path.stat().st_size)
            if not problem and not name.lower().endswith(BINARY_EXT):
                line = username_line(path.read_bytes())
                if line:
                    problem = f'第 {line} 行含本机用户名'
        if problem:
            problems.add(f'工作区 {name}：{problem}')

    base = 'refs/remotes/origin/main'
    has_base = git('for-each-ref', '--format=%(refname)', base).splitlines()
    span = f'{base}..HEAD' if base.encode() in has_base else 'HEAD'
    commits = git('rev-list', span).decode('ascii').splitlines()
    blob_lines = {}
    for commit in commits:
        entries = []
        for entry in records(git('ls-tree', '-rlz', '--full-tree', commit)):
            metadata, name = entry.split('\t', 1)
            mode, typ, oid, size = metadata.split()
            entries.append((name, mode, typ, oid, size))
        licenses = font_licenses(n for n, mode, typ, _, _ in entries if typ == 'blob' and mode != '120000')
        for name, _, typ, oid, size in entries:
            problem = check_name(name, licenses)
            if not problem and typ == 'blob':
                problem = check_size(name, int(size))
                if not problem and not name.lower().endswith(BINARY_EXT):
                    if oid not in blob_lines:
                        blob_lines[oid] = username_line(git('cat-file', 'blob', oid))
                    if blob_lines[oid]:
                        problem = f'第 {blob_lines[oid]} 行含本机用户名'
            if problem:
                problems.add(f'{commit[:10]} {name}：{problem}')
    for problem in sorted(problems):
        print(' ✗', problem)
    if problems:
        return 1
    print(f'通过（{len(names)} 个受控文件，{len(commits)} 个待审提交）')
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    try:
        sys.exit(scan())
    except (OSError, ValueError, RuntimeError) as error:
        print(f'公开审计失败：{error}', file=sys.stderr)
        sys.exit(1)
