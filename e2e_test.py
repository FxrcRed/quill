"""Local GPU end-to-end check using test audio, isolated state, and an in-memory clipboard.
Run e2e_test.py [zh|zhzh] [auto] [asr=NAME] in an isolated test copy.
Screenshots are saved under e2e_out. The recognizer and cleanup service must be available.
"""
import ctypes, re, sys, threading, time, wave
import tkinter as tk
from pathlib import Path
import numpy as np
from tools.test_env import isolate, load_app

HERE = Path(__file__).parent; OUT = HERE / 'e2e_out'; OUT.mkdir(exist_ok=True)
ctypes.windll.shcore.SetProcessDpiAwareness(1)
m = load_app(HERE, hardware=True)
isolate(m)
m.load_fonts()
root = tk.Tk(); root.withdraw(); m.root = root; m.S = root.winfo_fpixels('1i') / 96
m.setup_fonts(root); m.apply_theme(m.system_theme())  # QUILL_THEME=dark 看深色浮窗
latest = [None]; orig = m.ulw
def ulw(h, img, x, y): orig(h, img, x, y); latest[0] = img
m.ulw = ulw
LANG = 'zh' if {'zh', 'zhzh'} & set(sys.argv) else 'en'; m.cfg['lang'] = 'auto' if 'auto' in sys.argv else LANG  # e2e_test.py zh：说中文（test_zh.wav）；加 auto：主页选自动
ASR = next((x[4:] for x in sys.argv if x.startswith('asr=')), None)
copied = []
m.set_clip = copied.append
if ASR:
    m.cfg['asr'] = ASR
m.cfg['save_audio'] = False
ZHZH = 'zhzh' in sys.argv; m.cfg['zh_out'] = 'zh' if ZHZH else 'en'  # e2e_test.py zhzh：说中文 → 出中文
with wave.open(str(HERE / ('test_zh.wav' if LANG == 'zh' else 'test.wav'))) as w:
    a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
audio = np.concatenate([a, (np.random.randn(int(16000 * 0.9)) * 0.001).astype(np.float32), a])

app = m.App(root); root.deiconify()
threading.Thread(target=m.fix_worker, daemon=True).start(); threading.Thread(target=m.eng.load, daemon=True).start()

def snap(name):
    time.sleep(0.15)
    if latest[0]: latest[0].save(OUT / f'ov_{"zhzh" if ZHZH else LANG}_{name}.png')

def say(tag):
    m.eng.start('mouse'); t0 = time.time(); F = 480
    for i in range(0, len(audio), F):
        m.eng.chunks.append(audio[i:i + F, None].copy()); m.eng.peak = max(m.eng.peak, float(np.abs(audio[i:i + F]).max()))
        if abs(time.time() - t0 - 4.0) < 0.016: snap(f'{tag}_live1')
        if abs(time.time() - t0 - 10.0) < 0.016: snap(f'{tag}_live2')
        time.sleep(max(0, t0 + (i + F) / 16000 - time.time()))
    m.eng.stop(); tr = time.time(); time.sleep(0.3); snap(f'{tag}_think')
    deadline = time.monotonic() + 180
    while m.eng.busy:
        if time.monotonic() >= deadline: raise TimeoutError('no final output within 180 seconds')
        time.sleep(0.05)
    print(f'{tag}: release -> final text {time.time() - tr:.2f}s', flush=True); snap(f'{tag}_result')
    time.sleep(2.5); snap(f'{tag}_zh')

def scenario():
    try:
        if not m.eng.loaded.wait(180): raise TimeoutError('recognizer did not finish loading')
        time.sleep(4)
        if ASR and (not m.eng.wh or m.eng.wh.name != ASR): raise RuntimeError('expected recognizer ' + ASR)
        say('fast')
        text = copied[-1].strip() if copied else ''
        if not text: raise RuntimeError('no final output')
        if not re.search(r'[一-鿿]' if ZHZH else r'[A-Za-z]', text):
            raise RuntimeError('final output lacks expected language characters')
    except Exception as e:
        errors.append(e)
    finally:
        root.after(500, root.destroy)

errors = []
threading.Thread(target=scenario, daemon=True).start()
root.report_callback_exception = lambda typ, value, tb: errors.append(value)
try:
    root.mainloop()
finally:
    if m.eng.wh: m.eng.wh.close()
if errors: raise errors[0]
