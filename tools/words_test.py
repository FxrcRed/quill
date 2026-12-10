r"""Offline word editing checks. Optional screenshot: words_test.py <project> <output.png>."""
import argparse
import ctypes
from pathlib import Path
import tkinter as tk
from types import SimpleNamespace

from test_env import isolate, load_app


def run(project, output):
    m = load_app(project)
    isolate(m)
    m.cfg['ui'] = 'zh'
    tmp = m.WORDS_FILE
    tmp.write_text(m.WORDS_HEAD + '# 我自己的注释\nGitHub\nClaude： cloud、 克劳德\nOllama: 奥拉玛?\n', encoding='utf-8')
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = tk.Tk()
    root.withdraw()
    try:
        if output:
            m.load_fonts()
            m.root = root
            m.S = root.winfo_fpixels('1i') / 96
            m.setup_fonts(root)
            root.geometry('400x600+1400+40')
            root.deiconify()
            app = SimpleNamespace(root=root, chrome=m.Chrome(root, R=48))
            w = m.Words(app)
            app.words_changed = lambda: w.build(keep=True)
        else:
            # Exercise the production edit/save/delete methods using a hidden entry and Tk timers.
            w = m.Words.__new__(m.Words)
            w.w, w.ent = root, tk.Entry(root)
            w.arm_del = w.arm_job = w.editing = None
            w.app = SimpleNamespace(words_changed=lambda: None)
            w.build = lambda **kwargs: None
            w.focus = lambda: None

        def ok(condition, description):
            if not condition:
                raise AssertionError(description)

        lines = lambda: tmp.read_text(encoding='utf-8').splitlines()
        ok([p[0] for l in lines() if (p := m.parse_word(l))] == ['GitHub', 'Claude', 'Ollama'], '解析：中文冒号 / 顿号 / 旧 ?')
        w.ent.insert(0, 'Mirasim: 米拉西姆'); w.submit(); ok(lines()[-1] == 'Mirasim: 米拉西姆', '加入新词')
        w.ent.insert(0, 'claude: 可劳德, cloud'); w.submit(); ok('Claude: cloud, 克劳德, 可劳德' in lines(), '已有的词：听错写法并进那行、去重')
        w.edit('GitHub'); ok(w.ent.get() == 'GitHub' and w.editing, '改：放进输入框')
        w.ent.delete(0, 'end'); w.ent.insert(0, 'GitHub: 吉特哈布'); w.submit(); ok('GitHub: 吉特哈布' in lines() and 'GitHub' not in lines(), '改：原地换掉那行')
        w.delete('Ollama: 奥拉玛?'); ok('Ollama: 奥拉玛?' in lines() and w.arm_del, '删：第一下只变红')
        w.delete('Ollama: 奥拉玛?'); ok('Ollama: 奥拉玛?' not in lines(), '删：第二下删掉')
        w.delete('GitHub: 吉特哈布'); w.delete('Mirasim: 米拉西姆'); first = w.arm_job; w.disarm()
        ok(w.arm_del is None and w.arm_job is None and first, '删：换一行再点，前一个计时作废（不会提前撤红）')
        w.save(None, 'Quil: 奎尔'); w.edit('Quil: 奎尔'); w.ent.delete(0, 'end'); w.ent.insert(0, 'mirasim: 奎尔'); w.submit()
        ok('Quil: 奎尔' not in lines() and 'Mirasim: 米拉西姆, 奎尔' in lines() and sum(l.lower().startswith('mirasim') for l in lines()) == 1, '改成已有的词：并进那行，不出两行')
        ok('# 我自己的注释' in lines() and lines()[0] == m.WORDS_HEAD.splitlines()[0], '注释行保留')
        ok([t for t in m.glossary()[0]] == ['GitHub', 'Claude', 'Mirasim'], 'glossary 重读到新词表')
        if output:
            for i in range(8):
                w.save(None, f'Word{i}: 听错{i}, 另一个很长很长很长很长的听错写法{i}')
            w.edit('Mirasim: 米拉西姆')
            w.delete('Word7: 听错7, 另一个很长很长很长很长的听错写法7')
            m.place_side(app, w.w, w.W)
            w.w.deiconify()
            root.update()
            w.w.chrome.sync()
            root.update()
            im = m.print_window(w.w.chrome.hwnd)
            if im is None or min(im.size) <= 0:
                raise RuntimeError('Words screenshot failed')
            im.save(output)
        print('word editing OK')
    finally:
        root.destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', nargs='?', type=Path)
    parser.add_argument('output', nargs='?', type=Path)
    args = parser.parse_args()
    run(args.project, args.output)
