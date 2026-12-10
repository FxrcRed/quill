"""Isolated UI language checks and ink-centering report: ui_test.py [en|zh]."""
import ctypes
import re
import sys
import time
import traceback
import tkinter as tk
from pathlib import Path

from tools.test_env import isolate, load_app

HERE = Path(__file__).resolve().parent
OUT = HERE / 'e2e_out'
OUT.mkdir(exist_ok=True)
LANG = 'zh' if 'zh' in sys.argv else 'en'
ctypes.windll.shcore.SetProcessDpiAwareness(1)
m = load_app(HERE)
isolate(m)
m.cfg.update(ui=LANG, hist=True)
m.HIST.write_text('2026-01-01 09:00\n说：Fixture one\n改：Fixture one\n译：夹具甲\n\n'
                  '2026-01-01 09:01\n说：样例乙\n改：样例乙\n\n', encoding='utf-8')
m.WORDS_FILE.write_text(m.WORDS_HEAD + 'Fixture\n样词丙\n', encoding='utf-8')
m.SCAN_FILE.write_text('{}', encoding='utf-8')
# Exempt complete fixture values only in their own scrolling content areas, plus the native language button label.
fixture_values = {('记录', '夹具甲'), ('记录', '样例乙'),
                  ('记录', '01-01 09:01  ·  Said: 样例乙'), ('常用词', '样词丙'),
                  ('设置', '中文')}
m.eng.devices = lambda: ['Test microphone']
m.eng.wh_state = 'ok'
m.llm_hello = lambda: None
m.load_fonts()
root = tk.Tk()
root.withdraw()
m.root = root
m.S = root.winfo_fpixels('1i') / 96
m.setup_fonts(root)
m.apply_theme(m.system_theme())
errors = []
original_log = m.log

def test_log(*args):
    if args and args[0] == '界面出错':  # App.poll catches dispatch exceptions itself.
        errors.append(' '.join(map(str, args)))
    original_log(*args)

m.log = test_log

def callback_error(kind, value, tb):
    errors.append(''.join(traceback.format_exception(kind, value, tb)))
root.report_callback_exception = callback_error

drawn = []
orig_flow = m.flow
def flow(runs, *a, **k):
    drawn.append(('浮窗', ''.join(r[0] for r in runs)))
    return orig_flow(runs, *a, **k)
m.flow = flow

def canvas_values(c):
    return [c.itemcget(i, 'text') for i in c.find_all() if c.type(i) == 'text']

def canvas_texts(where, c):
    drawn.extend((where, t) for t in canvas_values(c))

def shot(hwnd, name):
    path = OUT / f'ui_{LANG}_{name}.png'
    root.update()
    im = m.print_window(hwnd)
    if im is None or min(im.size) <= 0:
        errors.append(f'screenshot failed: {path}')
        return
    im.save(path)

import numpy as np
measurements = []
offs = []  # 对不齐的：(在哪, 什么, 竖直偏, 水平偏)，物理像素，正 = 偏下 / 偏右
def ink_center(im, x0, y0, x1, y1):
    reg = im[max(y0, 0):y1, max(x0, 0):x1]
    if reg.size == 0: return None
    mask = np.abs(reg - np.median(reg)) > 40; rows = mask.sum(1); cols = np.where(mask.any(0))[0]
    if not rows.any(): return None
    top = np.where(rows > 0)[0].min(); base = np.where(rows >= 0.3 * rows.max())[0].max()  # 从最高的墨迹量到基线：g / y 的下伸笔画墨迹少，不算（看着居中靠的是大写高度到基线）
    return max(y0, 0) + (top + base) / 2, max(x0, 0) + (cols.min() + cols.max()) / 2

def check_align(where, n):
    """按钮里的字 / 图标离按钮中心多远；同一行左边的标签（「Model」「快捷键」、标题）和右边按钮的中心差多少。"""
    c, S = n.c, m.S; oy = c.canvasy(0)
    shot_image = m.print_window(c.winfo_id())
    if shot_image is None:
        print(f'对齐未测量 {where} (PrintWindow)')
        return
    im = np.asarray(shot_image.convert('L')).astype(int)
    top, bottom = 0, im.shape[0]
    for bar in n.btns:
        if isinstance(bar, m.ScrollBar) and bar.pins:
            # The scroll fade masks part of the glyphs. Only measure fully visible controls.
            top, bottom = m.History.FADE * S, (bar.view - m.History.FADE_B) * S
    rows, mine = [], set()
    for b in n.btns:
        if not isinstance(b, m.Btn) or not b.lab: continue
        mine.update(b.lab); x, y, w, h = b.box
        cx, cy = (x + w / 2) * S, (y + h / 2) * S - oy
        if cy - h * S / 2 < top or cy + h * S / 2 > bottom: continue
        rows.append((cy, h * S / 2, b))
        p = ink_center(im, round(x * S) + 6, round(y * S - oy) + 4, round((x + w) * S) - 6, round((y + h) * S - oy) - 4)
        if not p: continue
        dy, dx = p[0] - cy, (p[1] - cx) if b.align == 'center' else 0
        measurements.append(max(abs(dy), abs(dx)))
        if abs(dy) > 1.1 or abs(dx) > 1.5: offs.append((where, b.text or f'图标 {b.icon!r}', dy, dx))  # 量出来是 0.5 一档，1.0 算对齐
    by_row = {}  # 标签和同一行的按钮：一行里只有一个标签才比（两行字的块，比如常用词 + 「听错：」，是整块对着按钮居中）
    for i in c.find_all():
        if c.type(i) != 'text' or i in mine or not c.itemcget(i, 'text').strip(): continue
        x0, y0, x1, y1 = c.bbox(i)
        if y1 - y0 > 1.5 * m.fnt(12).metrics('linespace'): continue  # 折成几行的字（记录正文）是整块排的，不按单行比
        p = ink_center(im, x0, round(y0 - oy), x1, round(y1 - oy))
        near = p and [(abs(p[0] - cy), cy) for cy, hh, b in rows if abs(p[0] - cy) < hh]
        if near: by_row.setdefault(min(near)[1], []).append((p[0], c.itemcget(i, 'text')))
    for cy, labs in by_row.items():
        if len(labs) == 1:
            delta = labs[0][0] - cy
            measurements.append(abs(delta))
            if abs(delta) > 1.5:
                offs.append((where, '标签 ' + labs[0][1][:20], delta, 0))


app = m.App(root)
app.ol_last = 'ok'
app.set_state('ready')
root.deiconify()

def pump(secs):
    until = time.monotonic() + secs
    while time.monotonic() < until:
        root.update()
        time.sleep(0.02)

def check_language(lang):
    expected = '识别模型' if lang == 'zh' else 'Speech model'
    if expected not in canvas_values(app.settings.n.c):
        errors.append(f'{lang}: missing rendered settings control {expected!r}')

pump(0.5)
canvas_texts('主页', app.n.c)
canvas_texts('主页常用词', app.wn.c)
shot(app.chrome.hwnd, 'main')
check_align('主页', app.n)
check_align('主页常用词', app.wn)
for attr, opener, title in (('settings', app.open_settings, '设置'), ('history', app.open_history, '记录'),
                            ('words', app.open_words, '常用词'), ('check_win', app.open_checks, '自检')):
    opener()
    pump(0.4)
    win = getattr(app, attr)
    canvas_texts(title, win.n.c)
    if attr in ('history', 'words'):
        canvas_texts(title + '固定区', win.head.c)
        check_align(title + '固定区', win.head)
    if attr == 'settings':
        check_language(LANG)
    shot(win.w.chrome.hwnd, attr)
    check_align(title, win.n)
    win.w.withdraw()
ov = app.overlay  # 浮窗各状态（只记字，样子看 e2e_test 存的图）
for f in (lambda: ov.live('', ''), lambda: ov.think(''), lambda: ov.result('I go there.', 'I went there.', None, True),
          lambda: ov.notice(m.L('按得太短了：按住说完一整句再松开。', 'Too short: hold the key until you finish the sentence.'), 'warn')):
    f(); pump(0.4)
for st in ('loading', 'ready', 'rec', 'busy'):  # 主页圆盘下面那行
    app.state = st; drawn.append(('主页提示', app.sub_text()))


bad = [(where, t) for where, t in drawn if LANG == 'en' and re.search(r'[一-鿿]', t)
       and (where, t) not in fixture_values]
for where, t in bad:
    errors.append(f'漏翻 {where} | {t!r}')
app.state = 'ready'
app.open_settings()
target = 'zh' if LANG == 'en' else 'en'
app.settings.set_ui(target)
pump(2)
check_language(target)
if m.ui_lang() != target:
    errors.append(f'language switch failed: {target}')
order = list(m.LANGS)
start = order.index(m.cfg['lang'])
for step in range(1, 4):
    app.next_lang()
    expected = order[(start + step) % len(order)]
    if m.cfg['lang'] != expected or app.lang_btn.text != m.LANGS[expected]:
        errors.append(f'language button step {step}: expected {expected}')
root.destroy()
for where, t, dy, dx in offs:
    print(f'对齐偏移 {where} | {t!r} 竖直 {dy:+.1f}px 水平 {dx:+.1f}px')
maximum = f'{max(measurements):.1f}px' if measurements else '未测得'
print(f'{LANG}：画出 {len(drawn)} 段；漏翻 {len(bad)} 处；对齐超阈值 {len(offs)} 处，最大实测偏移 {maximum}')
print(f'截图位置 {OUT / f"ui_{LANG}_*.png"}')
for error in errors:
    print(error, file=sys.stderr)
sys.exit(1 if errors else 0)
