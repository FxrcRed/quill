"""本地英文语音输入（图形界面版）：按住快捷键或界面按钮说英文 → Whisper 识别 → Qwen 改语病 + 中文翻译 → 粘贴到光标处。
双击桌面「Quill」图标启动（pythonw，无黑框）。--selftest：无人值守自检，结果写 run.log 后退出。"""
import base64, http.client, io, logging, logging.handlers, math, ctypes, ctypes.wintypes, difflib, itertools, json, os, queue, re, shutil, socket, subprocess, sys, threading, time, traceback, urllib.error, urllib.request, wave
from datetime import datetime, timedelta
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont

import numpy as np
import sounddevice as sd
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageTk

HERE = Path(__file__).parent
# A test worker shares its parent's fixture directory; model files still live under HERE.
WORKER_DATA = Path(sys.argv[3]) if sys.argv[1:3] == ['--asr-worker', '--data-dir'] and len(sys.argv) == 4 else HERE
TITLE = 'Quill'
LLM_URL = 'http://127.0.0.1:11434'
LLM_MODEL = 'qwen3:4b'  # 设置「改错模型」里选（cfg['llm']）：4B 约 2.9GB 显存、快约 35%；8B 约 4.5GB，很乱的话（重说、改口）改得更准
LLM_MODELS = (('qwen3:4b', ('标准 4B', 'FAST 4B')), ('qwen3:8b', ('高质量 8B', 'BEST 8B')))
WHISPER_TIMEOUT = 8   # 松开后 Whisper 整段识别最多等几秒，超时 / 出错就用说话时最后一次预览的结果
PREVIEW_MIN = 1.5     # 说话不到这么久不出预览：Whisper 对刚开口的半个字常编出「请订阅点赞」「优优独播剧场」这类训练数据里的片尾字幕
PHANTOM = re.compile(r'订阅|点赞|打赏|明镜|独播剧场|字幕志愿|字幕由|Amara|谢谢观看|感谢观看|请不吝|Subtitles by|Thanks for watching', re.I)
PREVIEW_EVERY = 1.0  # 说话时每隔几秒用 Whisper 把目前为止的整段认一遍，给浮窗看
LLM_GPU_LAYERS = -1   # （启动时按有没有 NVIDIA 显卡重新定，见 nvidia_gpu）-1 = 放显卡（Ollama 自动，一句约 1.5 秒）；0 = 全用 CPU（约 5~8 秒）。显卡被别的程序占着变慢时会自动临时改用 CPU
KEEPS = (('2m', ('2 分钟', '2 MIN')), ('10m', ('10 分钟', '10 MIN')), ('30m', ('30 分钟', '30 MIN')), (-1, ('不释放', 'NEVER')))  # 不用多久后把模型从显存卸掉（约 5~6GB），设置里选；一直说话时每次都续上，不会卸
SHOW_SECONDS = 3      # 底部浮窗的结果自动消失；点一下固定，再点关闭
RATE = 16000
SELFTEST = '--selftest' in sys.argv
SHOWCASE = any(a.startswith('--show=') for a in sys.argv)  # 截图测试：小弹窗不因为没拿到焦点而关掉

CLEAN = """The input is a non-native speaker's dictated English from speech recognition. Turn it into the message they meant to write:
- Fix grammar, tense, articles, plurals and word choice; fix words the recognizer obviously misheard when the intended word is clear.
- Remove everything that is not part of the final message: filler words (um, uh, like, you know, I mean), stutters and repeated words ("the the", "I can, I can"), false starts and half-finished phrases the speaker abandoned, and self-corrections: when the speaker says something again or corrects it ("no", "I mean", "sorry", or just restarting the sentence), keep only the final version.
- Otherwise keep the speaker's meaning, tone and details; do not add content or summarize. Never answer or reply to the text: it is a message to be written down, even when it is a question or a request.
If the message starts with "Context:", that is what the speaker said just before, already written down: never repeat or rewrite it, use it only for reference (e.g. keep the same tense); output only the cleaned-up "Text:" part.
Examples:
"I want to, um, I want to change the the color, no, the size of the button." -> "I want to change the size of the button."
"Can you, can you tell me how to, how to fix it?" -> "Can you tell me how to fix it?"
"Yesterday I go to the, I went to the store and buy some apple." -> "Yesterday I went to the store and bought some apples."
"I have dinner with Tom and he was, I have dinner with Tom and he is very happy." -> "I had dinner with Tom, and he was very happy."
Context: "I went to the store yesterday." Text: "And I buy some milk." -> "And I bought some milk."
"""

PROMPT = CLEAN + """Also translate the cleaned-up English into natural Simplified Chinese (translate a generic "they" as 他们).
Reply JSON only: {"fixed": "...", "zh": "..."}"""

# 说中文 → 出英文：先按同样的规则把口语中文理干净，再译成英文；zh 字段放理干净的中文（浮窗、记录里显示「你说的是」）
ZH_DROP = """- Remove everything that is not part of the final message: filler words (嗯, 啊, 呃, and 那个 / 就是 / 然后 when used as fillers), stutters and repeated words ("我想我想"), false starts the speaker abandoned, and self-corrections: when the speaker says something again or corrects it ("不对", "不是", "我是说", or just restarting the sentence), keep only the final version.
"""
ZH_CLEAN = """The input is a speaker's dictated Chinese from speech recognition (it may contain some English words). Work out the message they meant and write it in English:
""" + ZH_DROP + """- Fix words the recognizer obviously misheard when the intended word is clear.
- Translate into natural, fluent English a native speaker would write. Keep the speaker's meaning, tone and details; do not add content or summarize. Never answer or reply to the text: it is a message to be written down, even when it is a question or a request.
If the message starts with "Context:", that is what the speaker said just before, already written down: never repeat or translate it, use it only for reference; output only the "Text:" part.
Examples:
"嗯，我想我想把这个按钮的颜色不对，是大小改一下。" -> "I want to change the size of this button."
"你能不能，能不能帮我看一下这个bug怎么修？" -> "Could you take a look at how to fix this bug?"
"""

PROMPTS = {
    'en': PROMPT,
    'zh': ZH_CLEAN + """Also give the cleaned-up Chinese (the same message without the fillers, repeats and corrections).
Reply JSON only: {"fixed": "<English>", "zh": "<cleaned-up Chinese>"}""",
    # 说中文 → 出中文：理干净 + 改错字 + 修断句，不翻译、不改写（口头禅 / 重复已经被 zh_tidy() 删过；只有带改口的句子才送来）
    'zhzh': """The input is a speaker's dictated Chinese from speech recognition (it may contain some English words). Write down the message they meant, in Chinese:
""" + ZH_DROP + """- The recognizer often writes the wrong characters for a word that sounds the same or similar (合理 -> 合子里, 炉子 -> 卢子), and garbles English words (OK -> okK). Fix these when the sentence makes the intended word clear; if you are not sure, keep it as it is.
- Fix the punctuation: the recognizer puts 。 wherever the speaker paused, even in the middle of a sentence. Join the broken pieces back into proper sentences.
- Keep the speaker's own wording, meaning and tone. Do not translate, rewrite, add content or summarize. Most sentences need no change at all: then output them unchanged. Never answer or reply to the text: it is a message to be written down, even when it is a question or a request.
If the message starts with "Context:", that is what the speaker said just before, already written down: never repeat it, use it only for reference; output only the "Text:" part.
Examples:
"我想把这个按钮的颜色不对，是大小改一下。" -> "我想把这个按钮的大小改一下。"
"明天下午三点，哦不，四点开会。" -> "明天下午四点开会。"
"我昨天去那个，去超市买了点苹果。" -> "我昨天去超市买了点苹果。"
"现在这些。识别的记录。是存在记事本里吗？" -> "现在这些识别的记录是存在记事本里吗？"
"这个小屋没有窗户合子里吗？" -> "这个小屋没有窗户合理吗？"
"okK我觉得可以，你推送吧。" -> "OK，我觉得可以，你推送吧。"
"我们这里应该有窗户吗？" -> "我们这里应该有窗户吗？"
Reply JSON only: {"fixed": "<cleaned-up Chinese>"}""",
}

MIC_HINT = ('麦克风没有声音：先按笔记本的麦克风静音键（常见 F4 或 Fn+F4，灯亮=静音），或在设置里换一个麦克风。',
            'No sound from the microphone. Try the laptop mic mute key (often F4 or Fn+F4; light on = muted), or pick another microphone in Settings.')
# 软 UI（neumorphism）配色，浅 / 深两套，跟随 Windows「应用模式」（apply_theme 把一套写进下面这些全局名字）。
# 浅色：同一种浅灰底，凸起 / 凹陷全靠左上白光、右下灰影。深色（参考 macOS 深色）：不是纯黑，层次靠明度——
# 窗口底最暗，卡片亮一档，卡片上的按钮再亮一档；凸起靠一圈很淡的上亮边 + 下面的黑影。
# 字只用两种颜色：TEXT 正文 / SUB 说明（INK 是标题和声波条那些画的东西）；CARD 卡片和圆盘，FACE 按钮面。
THEMES = {
    'light': dict(BG='#E6E6E6', CARD='#E6E6E6', FACE='#E6E6E6', INSET='#DFDFDF', LIGHT='#FFFFFF', DARK='#BDBDBD',
                  INK='#1E1E1E', TEXT='#444444', SUB='#8C8C8C', TICK='#C6C6C6', TICK_MAJ='#8F8F8F', ICON_C='#555555',
                  GREEN='#2F9E5B', ORANGE='#D9822B', RED='#D64541', YELLOW='#E5B93C',
                  PRESSED='#D8D8D8', RULE='#DCDCDC', THUMB='#9A9A9E', BALL='#EEEEF0', SHADOW=(40, 40, 48),
                  BARS=('#4A4A50', '#0E0E10'), BAR_ERR=('#FF9186', '#D64541'), GLASS=(247, 247, 249)),
    'dark': dict(BG='#1C1C1E', CARD='#262628', FACE='#303033', INSET='#18181A', LIGHT='#38383B', DARK='#070708',  # 纯黑 + #3C3C40 用户嫌凹凸太强，#0E0E10 又嫌阴影浅，取中间（2026-11-03）
                 INK='#F2F2F7', TEXT='#D1D1D6', SUB='#8E8E93', TICK='#3A3A3C', TICK_MAJ='#7C7C80', ICON_C='#AEAEB2',
                 GREEN='#30D158', ORANGE='#FF9F0A', RED='#FF453A', YELLOW='#FFD60A',
                 PRESSED='#3A3A3C', RULE='#3A3A3C', THUMB='#636366', BALL='#2C2C2E', SHADOW=(0, 0, 0),
                 BARS=('#C7C7CC', '#FFFFFF'), BAR_ERR=('#FF9186', '#FF453A'), GLASS=(30, 30, 32)),
}
THEME = 'light'

def system_theme():
    """Windows 设置里「选择默认应用模式」：AppsUseLightTheme=0 是深色。环境变量 QUILL_THEME=light / dark 可以强制（截图测试用）。"""
    if os.environ.get('QUILL_THEME') in THEMES: return os.environ['QUILL_THEME']
    if cfg.get('theme') in THEMES: return cfg['theme']  # 主页右上角手动切过（App.toggle_theme）
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as k:
            return 'light' if winreg.QueryValueEx(k, 'AppsUseLightTheme')[0] else 'dark'
    except OSError: return 'light'

def apply_theme(name):
    """换一套配色：改全局颜色名，按颜色画好的缓存换成这套的（每套各存一份，切回来不用重画，重建快 ~1/3）。
    已经画出来的窗口要 App.rebuild() 重建才会变。"""
    global THEME
    if name != THEME:
        caches = {c: globals()[c] for c in ('_sprites', '_grads') if c in globals()}
        caches.update({a: getattr(globals()[c], a) for c, a in (('History', '_fades'), ('Overlay', '_badges')) if c in globals()})  # 记录 / 常用词的渐隐带、浮窗的小图标
        for k, c in caches.items():  # 原地换（Words 和 History 共用同一个 _fades）
            _theme_caches[THEME, k] = dict(c); c.clear(); c.update(_theme_caches.get((name, k), {}))
    THEME = name; globals().update(THEMES[name])

_theme_caches = {}

(BG, CARD, FACE, INSET, LIGHT, DARK, INK, TEXT, SUB, TICK, TICK_MAJ, ICON_C, GREEN, ORANGE, RED, YELLOW,
 PRESSED, RULE, THUMB, BALL, SHADOW, BARS, BAR_ERR, GLASS) = THEMES['light'].values()  # 先按浅色；启动时 apply_theme(system_theme())
FONT, FONT_BOLD = 'Microsoft YaHei UI', None  # 启动时有 fonts\NotoSansSC 就换成 Noto Sans SC Medium / Bold（思源黑体，SIL OFL 开源）
DISPLAY, ICON = 'Bahnschrift', 'Segoe MDL2 Assets'  # 启动时换成项目里的 Michroma 宽体 / Segoe Fluent Icons（有的话）
I_SET, I_COPY, I_HIST, I_OK, I_CHECK = '', '', '', '', ''
I_MIN, I_CLOSE, I_MIC, I_BALL = '\uE921', '\uE8BB', '\uE720', '\uE73F'
I_DOWN, I_UP = '\uE70D', '\uE70E'  # 记录里展开 / 收起原话
I_EDIT, I_DEL = '\uE70F', '\uE74D'  # 常用词窗口：改 / 删
I_PIN = '\uE718'  # 浮窗固定后右边的图钉
I_OPEN = ''  # 记录 / 常用词标题行「用记事本打开」
I_MOON, I_SUN = '', ''  # 主页右上角切深 / 浅色
ICON_NUDGE = {I_MOON: (-1.1, -0.7)}  # 字形墨迹不在字框中心的图标，按 100% 补回（月牙重心偏右下，PIL 量的）
HIST_DY = 4
NAV_DY = -4  # 导航按钮里宽体字比按钮中线低 4 像素（实测：按钮身 656~700，字心 682.5），整排上提
S = 1.0  # 屏幕缩放（150% = 1.5），界面坐标都按 100% 写，画的时候乘 S。按主屏（系统）缩放，之后不变，别的屏由 Windows 拉伸：
         # 窗口拖到缩放不同的屏上保持同样的像素大小（用户要的，2026-11-01；不跟着那块屏放大缩小）

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.MonitorFromWindow.argtypes, user32.MonitorFromWindow.restype = [ctypes.wintypes.HWND, ctypes.wintypes.DWORD], ctypes.wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = [ctypes.wintypes.HMONITOR, ctypes.c_void_p]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', ctypes.wintypes.DWORD), ('rcMonitor', ctypes.wintypes.RECT), ('rcWork', ctypes.wintypes.RECT), ('dwFlags', ctypes.wintypes.DWORD)]


user32.MonitorFromPoint.argtypes, user32.MonitorFromPoint.restype = [ctypes.wintypes.POINT, ctypes.wintypes.DWORD], ctypes.wintypes.HMONITOR
user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
user32.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
ctypes.windll.shcore.GetDpiForMonitor.argtypes = [ctypes.wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]

def monitor(hmon):
    """一块屏的 (工作区, 缩放)：工作区不含任务栏。进程是系统级 DPI 感知，坐标、缩放都按主屏的算（别的屏 Windows 换算好）。"""
    mi = _MONITORINFO(); mi.cbSize = ctypes.sizeof(mi); user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
    if ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)): dx.value = 96  # 0 = MDT_EFFECTIVE_DPI；失败按 100%
    return mi.rcWork, dx.value / 96

def rect(r): return r.left, r.top, r.right, r.bottom

def monitor_at(x, y): return monitor(user32.MonitorFromPoint(ctypes.wintypes.POINT(int(x), int(y)), 2))  # 包含这个点的那块屏（不在任何屏上就取最近的）
def monitor_of(hwnd): return monitor(user32.MonitorFromWindow(hwnd, 2))

def monitors():
    """所有屏：[(整块屏的矩形（含任务栏）, 缩放), ...]。"""
    hm = []; cb = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.wintypes.HMONITOR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(lambda h, *_: hm.append(h) or 1)
    user32.EnumDisplayMonitors(None, None, cb, None); out = []
    for h in hm:
        mi = _MONITORINFO(); mi.cbSize = ctypes.sizeof(mi); user32.GetMonitorInfoW(h, ctypes.byref(mi)); out.append((rect(mi.rcMonitor), monitor(h)[1]))
    return out

def active_monitor():
    """正在用的那块屏（前台窗口所在；没有前台窗口就看光标）。"""
    hwnd = user32.GetForegroundWindow()
    if hwnd: return monitor_of(hwnd)
    pt = ctypes.wintypes.POINT(); user32.GetCursorPos(ctypes.byref(pt)); return monitor_at(pt.x, pt.y)


# ---- 快捷键名字 ----
NAMES = {0xA5: '右 Alt', 0xA4: '左 Alt', 0xA3: '右 Ctrl', 0xA2: '左 Ctrl', 0xA1: '右 Shift', 0xA0: '左 Shift',
         0x5B: '左 Win', 0x5C: '右 Win', 0x5D: '菜单键', 0x14: '大写锁定', 0x20: '空格', 0x09: 'Tab', 0x1B: 'Esc',
         0x2D: 'Insert', 0x13: 'Pause', 0x91: 'ScrollLock', 0x0D: '回车'}
SCAN = [v for v in range(0x08, 0xFF) if v not in (0x10, 0x11, 0x12, 0xE7, 0xE8)]  # 0x10~0x12 是不分左右的重复项

NAMES_EN = {0xA5: 'Right Alt', 0xA4: 'Left Alt', 0xA3: 'Right Ctrl', 0xA2: 'Left Ctrl', 0xA1: 'Right Shift', 0xA0: 'Left Shift',
            0x5B: 'Left Win', 0x5C: 'Right Win', 0x5D: 'Menu', 0x14: 'Caps Lock', 0x20: 'Space', 0x0D: 'Enter'}

def key_name(vk):
    if vk in NAMES: return L(NAMES[vk], NAMES_EN.get(vk, NAMES[vk]))
    if 0x70 <= vk <= 0x87: return f'F{vk - 0x6F}'
    if 0x30 <= vk <= 0x5A: return chr(vk)
    return L(f'按键 {vk:#04x}', f'Key {vk:#04x}')

def key_down(vk): return bool(user32.GetAsyncKeyState(vk) & 0x8000)

def tap(vk):
    user32.keybd_event(vk, 0, 0, 0); user32.keybd_event(vk, 0, 2, 0)


# ---- 日志 / 设置 ----
LOG_FILE = HERE / 'run.log'  # 按天轮转（保留 7 天），测试脚本可指向临时文件以隔离现场
_log_lock = threading.Lock()
_log_state = [None, None]  # [Path, _DailyLogHandler]
_log_to_stderr = False  # --asr-worker 子进程置为 True，经 stderr 交给主进程统一写盘，避免 Windows 跨天轮转锁文件

class _DailyLogHandler(logging.handlers.TimedRotatingFileHandler):
    def doRollover(self):
        try:
            super().doRollover()
        except PermissionError:
            # Windows 下若 run.log 恰好被别的程序占着，延后重试轮转并继续写入当前文件
            if self.stream is None: self.stream = self._open()
            self.rolloverAt = int(time.time()) + 60

def _log_handler():
    path = Path(LOG_FILE)
    if _log_state[0] != path or _log_state[1] is None:
        old = _log_state[1]
        if old is not None:
            try: old.close()
            except Exception: pass
        path.parent.mkdir(parents=True, exist_ok=True)
        h = _DailyLogHandler(str(path), when='midnight', interval=1, backupCount=7, encoding='utf-8', delay=True)
        h.setFormatter(logging.Formatter('%(asctime)s %(message)s', '%Y-%m-%d %H:%M:%S'))
        _log_state[:] = [path, h]
    return _log_state[1]

def close_log():
    with _log_lock:
        old = _log_state[1]
        _log_state[:] = [None, None]
        if old is not None:
            try: old.close()
            except Exception: pass

def log(*a):
    msg = ' '.join(map(str, a))
    if _log_to_stderr:
        if sys.stderr:
            try: sys.stderr.buffer.write((msg + '\n').encode('utf-8', errors='replace')); sys.stderr.buffer.flush()
            except Exception: pass
        return
    with _log_lock:
        h = _log_handler()
        rec = logging.LogRecord('quill', logging.INFO, '', 0, msg, (), None)
        if sys.stdout: print(h.format(rec), flush=True)
        h.handle(rec)

_SYS_UI = 'zh' if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x04 else 'en'  # Windows 显示语言是中文就用中文界面
def ui_lang(): return cfg.get('ui') or _SYS_UI  # 界面语言：设置里选过就用选的，没选跟随系统
def L(zh, en): return en if ui_lang() == 'en' else zh  # 界面上的字：中英写在一起
LANGS = {'auto': 'AUTO', 'en': 'EN', 'zh': 'CN'}  # 说哪种语言，主页按钮按这个顺序循环

cfg = {'hotkey': 0xA3, 'device': None, 'lang': 'auto', 'zh_out': 'en', 'keep': '2m', 'hist': True, 'hist_days': 0}  # hist：存不存记录；hist_days：只留最近几天（0 = 永久）；keep：不用多久释放显存（见 KEEPS）；lang：auto 自动 / en 说英文 / zh 说中文；zh_out：说中文时出英文 / 出中文
try: cfg.update(json.loads((WORKER_DATA / 'settings.json').read_text(encoding='utf-8')))
except Exception: pass
if cfg.get('llm') in dict(LLM_MODELS): LLM_MODEL = cfg['llm']

def save_cfg():
    try: (HERE / 'settings.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
    except Exception: log('保存设置失败', traceback.format_exc())

# ---- 显卡 / Whisper 用的 cuBLAS ----
_gpu_name = []
def nvidia_gpu():
    """NVIDIA 显卡型号，没有返回 ''（nvidia-smi 查一次，缓存）。QUILL_FORCE_CPU=1：假装没有显卡，测降级用。"""
    if not _gpu_name:
        name = ''
        if not os.environ.get('QUILL_FORCE_CPU'):
            exe = shutil.which('nvidia-smi') or r'C:\Windows\System32\nvidia-smi.exe'
            try:
                r = subprocess.run([exe, '--query-gpu=name', '--format=csv,noheader'], capture_output=True, text=True, timeout=8, creationflags=0x08000000)
                if r.returncode == 0 and r.stdout.strip(): name = r.stdout.strip().splitlines()[0].strip()
            except Exception: pass
        _gpu_name.append(name)
    return _gpu_name[0]

def cublas_dirs():
    """Whisper 要的 cuBLAS 12 在哪：先找 .venv 里 pip 装的（nvidia-cublas-cu12，setup.ps1 会装），找不到再借 Ollama 自带的（老用户）。
    QUILL_HIDE_CUBLAS=1：假装都没有，测缺库提示用。"""
    if os.environ.get('QUILL_HIDE_CUBLAS'): return []
    ds = [Path(p) / 'nvidia' / 'cublas' / 'bin' for p in sys.path]
    ds.append(Path(os.path.expandvars(r'%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v12')))
    return [d for d in ds if (d / 'cublas64_12.dll').exists()]

LLM_GPU_LAYERS = -1 if nvidia_gpu() else 0  # 没有 NVIDIA 显卡：改错直接用 CPU，别让 watch_gpu 去测速

WORDS_FILE = WORKER_DATA / 'words.txt'  # 常用词表（人名、项目名、中英混说的词），一行一个，# 开头是注释；识别听错时模型按它的写法改
WORDS_HEAD = ('# 常用词：一行一个（人名、项目名、中英混说的词）。存盘后下一句就生效。\n'
              '# 只写词：大小写统一成这里的写法（github → GitHub），也提示改错模型。\n'
              '# 「正确写法: 听错的写法, 另一种听错的写法」：识别出听错的写法时看上下文决定换不换（cloud 也可能真是云；每次多约 0.2 秒），例如  Claude: cloud\n')
def term_rx(a):
    """词表里一个写法的正则：中间有空格的，识别结果里那处是空格 / 句号 / 逗号都算；英文前后不能挨着别的字母（que 不匹配 queil）。"""
    rx = r'[\s。，,]*'.join(re.escape(p) for p in a.split())
    if re.match(r'[A-Za-z0-9]', a): rx = r'(?<![A-Za-z0-9])' + rx
    if re.search(r'[A-Za-z0-9]$', a): rx += r'(?![A-Za-z0-9])'
    return re.compile(rx, re.I)

_glossary = [None, [], '', []]
def glossary():
    """(词表, 提示词里加的那段, [(正则, 正确写法, 听错的写法 / None)])。按文件修改时间缓存，用户改了存盘下一句就生效。
    听错的写法不靠改错模型（8B 给了词表也不敢把 cloud 改成 Claude，2026-10-21 试过三种放法），每条单独问一次 is_term()；
    正确写法本身（听错的写法 None）只统一大小写，直接换。"""
    try: mt = WORDS_FILE.stat().st_mtime
    except OSError: return [], '', []
    if mt != _glossary[0]:
        terms, subs, asks = [], [], []
        try: lines = WORDS_FILE.read_text(encoding='utf-8-sig').splitlines()
        except Exception: lines = []
        for ln in lines:
            if not (p := parse_word(ln)): continue
            term, alts = p
            terms.append(term)
            for a in [term] + alts:  # 以前要加 ? 才看上下文，现在都看，? 照样认（parse_word 去掉了）
                if a is not term and a.lower() == term.lower(): continue
                if a is term:
                    if term != term.lower(): subs.append((term_rx(a), term, None))  # 全小写的（skill）不统一，不然句首的 Skill 也变小写
                else: asks.append((term_rx(a), term, a))
        asks.sort(key=lambda x: -len(x[2]))  # 长的先：cloud code 先判，不然 cloud 先被挖掉
        hint = ('\nThe speaker often talks about these names and terms: ' + ', '.join(terms) + '. Keep them written exactly like this.') if terms else ''
        _glossary[:] = [mt, terms, hint, asks + subs]
    return _glossary[1], _glossary[2], _glossary[3]

# 把听错的词挖空让模型填：直接问「这个 cloud 是不是 Claude」它会认死字面全答否（term_test.py：直接问 9/18，挖空 + 拿不准选名字 26/28）
TERM_PROMPT = ('One word in this sentence was replaced by ___. It is either "{term}" (a name: a tool, app, product or person the speaker uses, talks to or works with every day) '
               'or the ordinary word "{heard}". The speaker talks about {term} far more often than about {heard}. '
               'Choose "{heard}" only when the sentence clearly uses its ordinary meaning; if unsure, choose "{term}". '
               'Answer only JSON {{"word": "{term}"}} or {{"word": "{heard}"}}.')
_term_memo = {}
def is_term(t, rx, term, heard, *, strict=False):
    """句子里的 heard 是不是 term（cloud 可能真是云）。约 0.2 秒；同一句只问一次；出错算是 term（和以前直接替换一样）。"""
    q = rx.sub('___', t)
    if strict or (q, term) not in _term_memo:
        # format 只给 'json' 时模型常自己编一大段 JSON（复述题目 + 分析，几百 token、4~13 秒，读不到 word 才碰巧按 term 算）；限死成两个选项
        body = {'model': LLM_MODEL, 'stream': False, 'think': False, 'keep_alive': cfg.get('keep', '2m'),
                'format': {'type': 'object', 'properties': {'word': {'enum': [term, heard]}}, 'required': ['word']},
                'options': {**llm_opts()[0], 'temperature': 0, 'num_predict': 20},  # num_ctx 要和改错一样：不一样 Ollama 每次都重新载入模型（踩过，一句慢到 10 秒）
                'messages': [{'role': 'system', 'content': TERM_PROMPT.format(term=term, heard=heard)}, {'role': 'user', 'content': q}]}
        try:
            with urllib.request.urlopen(urllib.request.Request(LLM_URL + '/api/chat', json.dumps(body).encode(), {'Content-Type': 'application/json'}), timeout=10) as r:
                w = str(json.loads(json.loads(r.read())['message']['content']).get('word', ''))
            if strict and w.lower() not in (term.lower(), heard.lower()):
                raise ValueError('invalid word in term response')
        except Exception as e:
            if strict: raise
            log('判断易混词失败：', repr(e)); return True
        if len(_term_memo) > 200: _term_memo.clear()
        _term_memo[q, term] = w.lower() != heard.lower()
        log(f'易混词 {heard} → {term if _term_memo[q, term] else heard}')
    return _term_memo[q, term]

def apply_glossary(t):
    for rx, term, heard in glossary()[2]:
        if heard is None or (rx.search(t) and is_term(t, rx, term, heard)): t = rx.sub(lambda m: term, t)  # 用函数：写法里有 \ 时 sub 会当转义
    return pinyin_fix(t, [w for w in glossary()[0] if re.fullmatch(r'[一-鿿]{2,}', w)])

_PY_INI = ('zh', 'ch', 'sh', 'b', 'p', 'm', 'f', 'd', 't', 'n', 'l', 'g', 'k', 'h', 'j', 'q', 'x', 'r', 'z', 'c', 's', 'y', 'w')
def _py_split(s):
    """'zhong1' → ('z', 'on', '1')：平翘舌、前后鼻音（zh/z、ing/in、eng/en、ang/an）当一样。"""
    tone, s = s[-1], s[:-1]
    ini = next((i for i in _PY_INI if s.startswith(i)), '')
    fin = s[len(ini):]
    ini = {'zh': 'z', 'ch': 'c', 'sh': 's'}.get(ini, ini)
    return ini, re.sub(r'(?<=[aei])ng$', 'n', fin), tone

_py_cache = {}
def pinyin_fix(t, words):
    """中文词表的同音字：识别成「临终小屋」「老云山」时按拼音换回「林中小屋」「云杉」（Whisper 的提示只是倾向，同音时照样选错）。
    两字词要拼音连声调一模一样；三字以上允许一个字声调不同。思路取自 CapsWriter-Offline 的音素热词。"""
    if not words or not re.search(r'[一-鿿]', t): return t
    from pypinyin import lazy_pinyin, Style  # 用到才载（约 0.2 秒）
    py = lambda s: _py_cache.get(s) or _py_cache.setdefault(s, [_py_split(p) for p in lazy_pinyin(s, style=Style.TONE3, neutral_tone_with_five=True)])
    for w in sorted(words, key=len, reverse=True):  # 长的先
        wp, n = py(w), len(w)
        def sub(m):
            s, sp, out, i = m[0], py(m[0]), [], 0
            while i < len(s):
                if i + n <= len(s) and s[i:i + n] != w:
                    cost = 0
                    for a, b in zip(sp[i:i + n], wp):
                        if a != b: cost += 1 if n > 2 and a[:2] == b[:2] else 9  # 只对上声母的不算（「在对话框」会换成「子对话框」）
                    if cost <= (1 if n > 2 else 0): out.append(w); i += n; continue
                out.append(s[i]); i += 1
            return ''.join(out)
        t = re.sub(r'[一-鿿]+', sub, t)
    return t

def parse_word(ln):
    """词表一行 → (正确写法, [听错的写法])；注释 / 空行 / 没有正确写法的返回 None。中文冒号、逗号、顿号也认，结尾 ? 是旧写法。"""
    ln = ln.strip()
    if not ln or ln.startswith('#'): return None
    term, _, alts = ln.replace('：', ':').partition(':')
    return (term.strip(), [a for a in (a.strip().rstrip('?？').strip() for a in re.split(r'[,，、]', alts)) if a]) if term.strip() else None

def glossary_known():
    """词表里已有的写法（正确的、听错的），小写。"""
    return {t.lower() for t in glossary()[0]} | {h.lower() for _, _, h in glossary()[2] if h}


# ---- 找可能听错的词：闲着时每天扫一次新记录，说过 ≥2 次的放到记录窗口的「常用词」卡片里，用户点「加入 / 忽略」（不自动加：模型猜的正确写法会错，如奥拉玛 → 阿拉马）----
SCAN_FILE = HERE / 'words_scan.json'  # 扫到哪条记录了、找到的候选、忽略过的（不进 git）
scan_lock = threading.Lock()  # 后台扫词和界面点「忽略」都读改写 SCAN_FILE
SCAN_CHARS, SCAN_MIN = 1200, 2  # 每批约 1200 字：太多会超出 num_ctx，模型停不下来；说过几次才提示
SCAN_PROMPT = ('These are raw speech-recognition transcripts from one speaker, a programmer who mixes Chinese and English and often talks about '
               'AI tools, apps, coding and their own projects. Find words that are probably MISRECOGNIZED: names of tools / apps / products / '
               'people / technical terms written wrong (e.g. "cloud" for Claude, "archK factsects" for Artifacts), or Chinese homophone errors. '
               '"heard" must be copied exactly from the text. Skip ordinary words that are already correct. Only list ones you are fairly sure about. '
               'Answer only JSON {"items": [{"heard": "...", "correct": "..."}]}.')

def scan_load():
    try: return {'done': '', 'at': 0, 'cands': {}, 'ignored': [], **json.loads(SCAN_FILE.read_text(encoding='utf-8'))}
    except Exception: return {'done': '', 'at': 0, 'cands': {}, 'ignored': []}

def scan_save(st):
    try: SCAN_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding='utf-8')
    except Exception: log('存候选词失败', traceback.format_exc())

def scan_batches(items, key=lambda x: x):
    """按字数分批（每批约 SCAN_CHARS 字）。"""
    out, cur, n = [], [], 0
    for it in items:
        k = min(len(key(it)), SCAN_CHARS)
        if cur and n + k > SCAN_CHARS: out.append(cur); cur, n = [], 0
        cur.append(it); n += k
    return out + ([cur] if cur else [])

def find_candidates(part):
    """一批识别原话 → 模型觉得听错的 [(听到的写法, 正确写法, 例句)]。听到的写法要真在原话里（模型会编），已在词表里的不要。"""
    body = {'model': LLM_MODEL, 'stream': False, 'think': False, 'format': 'json', 'keep_alive': cfg.get('keep', '2m'),
            'options': {**llm_opts()[0], 'temperature': 0, 'num_predict': 400},  # num_ctx 和改错一样，不然要重新载入模型
            'messages': [{'role': 'system', 'content': SCAN_PROMPT}, {'role': 'user', 'content': '\n'.join(t[:SCAN_CHARS] for t in part)}]}
    with urllib.request.urlopen(urllib.request.Request(LLM_URL + '/api/chat', json.dumps(body).encode(), {'Content-Type': 'application/json'}), timeout=60) as r:
        reply = json.loads(r.read())['message']['content']
    known, out = glossary_known(), []
    for h, c in re.findall(r'"heard"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"correct"\s*:\s*"((?:[^"\\]|\\.)*)"', reply):  # 不整个 json.loads：输出到 num_predict 被截断时前面写完的几条照样能用
        h, c = json.loads(f'"{h}"').strip(), json.loads(f'"{c}"').strip()
        if not h or not c or h.lower() == c.lower() or h.lower() in known: continue
        if ' ' in c and c == c.lower(): continue  # 全小写的短语（round → run out）是语法，改错会管，不是听错的名字
        if len(h) > 12 or re.search(r'[。，？！,.?!]', h): continue  # 模型有时把整句中文的改写当成听错
        src = next((s for s in part if term_rx(h).search(s)), None)
        if src: out.append((h, c, src))
    return out

def said_lines(blocks):
    return [(b[:16], l[2:].strip()) for b in blocks for l in b.split('\n') if l.startswith('说：') and len(l) > 4]

_sugs = [None, []]
def word_sugs():
    """记录窗口常用词卡片里要提示的候选词 [(听到, 正确写法, 说过几次, 例句)]：说过 ≥ SCAN_MIN 次、没忽略过、还没进词表的，次数多的在前。"""
    if not cfg.get('hist', True): return []
    try: key = (SCAN_FILE.stat().st_mtime, WORDS_FILE.stat().st_mtime if WORDS_FILE.exists() else 0)
    except OSError: return []
    if _sugs[0] != key:
        st, known = scan_load(), glossary_known()
        said, out = [t for _, t in said_lines(hist_blocks())], []
        for k, (h, c, src) in st['cands'].items():
            if k in st['ignored'] or h.lower() in known: continue
            n = sum(len(term_rx(h).findall(s)) for s in said)
            if n >= SCAN_MIN: out.append((h, c, n, src))
        _sugs[:] = [key, sorted(out, key=lambda x: -x[2])]
    return _sugs[1]

ui = queue.Queue()  # 后台线程 → 界面线程
def post(*m): ui.put(m)
SEG_NO = itertools.count()  # 每句一个编号：英文和中文翻译按它配对（按原话配，连说两句一样的话会配错）
def notify(text, level='warn', toast=False, tag=None): post('notice', text, level, toast, tag)


# ---- 改错（Ollama）----
FIELDS = ('fixed', 'zh')
gpu = {'off_until': 0.0, 'slow': 0}  # 显卡变慢（被别的程序占着）时暂时改用 CPU
last_llm = [0.0]
llm_stat = {}  # 上一次改错：用了几秒、是不是显卡
lat = {}  # 松开后各阶段的时间点（分段计时日志用，见 Engine._work）
def mark(k): lat[k] = time.time()

def llm_opts():
    on_gpu = LLM_GPU_LAYERS != 0 and time.time() > gpu['off_until']
    layers = {} if on_gpu and LLM_GPU_LAYERS < 0 else {'num_gpu': LLM_GPU_LAYERS if on_gpu else 0}
    return {'temperature': 0, 'num_ctx': 2048, **layers}, on_gpu  # 改错不要随机性：0.2 时同一句线上每次可能不同，评测固定 seed 才稳

def with_glossary(p):
    """常用词表插在例子前面（放最后模型常不理）。"""
    g = glossary()[1]; i = p.find('\nExamples:')
    return p if not g else p + g if i < 0 else p[:i] + g + p[i:]

_APOS = re.compile(r"\b(?:(do|does|did|is|are|was|were|ca|could|would|should|wo|have|has|had|need|must)n|(can)): (t)\b|\b(it|that|there|what|he|she|let|I|you|we|they): (s|m|re|ll|ve|d)\b", re.I)
def fix_apos(t):
    """qwen 在 JSON 模式下偶尔把撇号写成「: 」（didn't → didn: t，history 里有过）：只认常见缩写，换回撇号。"""
    return _APOS.sub(lambda m: (m.group(1) and m.group(1) + 'n' or m.group(2) or m.group(4)) + "'" + (m.group(3) or m.group(5)), t)

def llm(text, on_field=None, timeout=60, watch=True, lang='en', *, strict=False):  # watch=False：预热那种很短的请求不算进显卡测速
    """流式调 Ollama：JSON 里每个字段一写完就回调 on_field(名字, 内容)，英文不用等中文翻译生成完。返回所有字段。"""
    keys, (opts, on_gpu) = ('fixed',) if lang == 'zhzh' else FIELDS, llm_opts()
    body = {'model': LLM_MODEL, 'stream': True, 'think': False, 'keep_alive': cfg.get('keep', '2m'), 'format': 'json', 'options': opts,
            'messages': [{'role': 'system', 'content': with_glossary(PROMPTS[lang])}, {'role': 'user', 'content': text}]}
    req = urllib.request.Request(LLM_URL + '/api/chat', json.dumps(body).encode(), {'Content-Type': 'application/json'})
    buf, got, stats, t0 = '', {}, {}, time.time()
    def give(k, v):
        if k == 'fixed' and lang != 'zhzh': v = fix_apos(v)
        got[k] = v
        if k == 'fixed': mark('llm_en')
        if on_field: on_field(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for line in r:
            if not line.strip(): continue
            m = json.loads(line); buf += m.get('message', {}).get('content', '')
            if buf and 'llm_first' not in lat: mark('llm_first')
            for k in keys:
                hit = k not in got and re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % k, buf)
                if hit: give(k, json.loads('"' + hit.group(1) + '"').strip())
            if m.get('done'): stats = m
    try: full = json.loads(buf)
    except Exception: full = {}
    if strict and (not stats or not isinstance(full, dict) or
                   any(not isinstance(full.get(k), str) or not full[k].strip() for k in keys)):
        raise ValueError('incomplete cleanup response')
    for k in keys:
        if k not in got: give(k, str(full.get(k) or ('' if k == 'zh' else text)).strip())
    last_llm[0] = time.time()
    if watch: llm_stat.update(secs=time.time() - t0, gpu=on_gpu); watch_gpu(stats, on_gpu, time.time() - t0)
    return got

def llm_hello():
    """预热：用下一句真会用的那套提示词（语言 + 输出，和 Job 一样算）跑一次；Ollama 只缓存一份提示词，用错了第一句照样慢。"""
    if ollama_status() != 'ok': return
    lang = 'zh' if cfg['lang'] == 'auto' else cfg['lang']  # 自动：多半说中文，按中文的提示词预热
    sl = 'zhzh' if lang == 'zh' and cfg.get('zh_out', 'en') == 'zh' else lang
    try: llm('hello', watch=False, lang=sl); return True
    except Exception as e: log('预热改错失败：', e)

def watch_gpu(st, on_gpu, secs):
    """显卡上每秒不到 15 个字（正常约 45），连着两次就 15 分钟内改用 CPU（CPU 约 9 个/秒，但稳定）。"""
    n, d = st.get('eval_count', 0), st.get('eval_duration', 0)
    if not (on_gpu and n > 10 and d): return
    tps = n / (d / 1e9)
    if tps >= 15: gpu['slow'] = 0; return
    gpu['slow'] += 1; log(f'显卡改错偏慢：{tps:.1f} 字/秒，{secs:.1f} 秒')
    if gpu['slow'] >= 2:
        gpu['off_until'], gpu['slow'] = time.time() + 900, 0
        log('显卡太慢，15 分钟内改用 CPU'); notify(L('显卡被别的程序占着，改错先换成 CPU（慢一点），15 分钟后再试显卡。', 'Another program is using the GPU, so cleanup runs on the CPU for now (slower). The GPU is tried again in 15 minutes.'), 'warn')

def keep_secs():
    k = cfg.get('keep', '2m')
    try: return float('inf') if k == -1 else float(str(k).rstrip('mh')) * (3600 if str(k).endswith('h') else 60)
    except ValueError: return 120.0

def llm_warm():
    """只把模型载入内存（不生成），说话的同时就能载好。"""
    try:
        body = {'model': LLM_MODEL, 'keep_alive': cfg.get('keep', '2m'), 'options': llm_opts()[0]}
        urllib.request.urlopen(urllib.request.Request(LLM_URL + '/api/generate', json.dumps(body).encode(), {'Content-Type': 'application/json'}), timeout=60).read()
        last_llm[0] = time.time()
    except Exception as e: log('预热改错失败：', repr(e))

def keep_minutes():
    """设置里时间按钮上显示几分钟：cfg['keep'] 是 'Nm'（Ollama 的 keep_alive 写法）；不释放（-1）时显示默认 2。"""
    k = cfg.get('keep', '2m')
    return int(k[:-1]) if isinstance(k, str) and k.endswith('m') and k[:-1].isdigit() else 2

def apply_keep():
    """释放显存的时间改了：模型正在显存里就用新时间重新计时（没载着就不去载）。"""
    try:
        with urllib.request.urlopen(LLM_URL + '/api/ps', timeout=2) as r:
            if not any(m['name'].split(':latest')[0] == LLM_MODEL for m in json.loads(r.read()).get('models', [])): return
        body = {'model': LLM_MODEL, 'keep_alive': cfg.get('keep', '2m')}
        urllib.request.urlopen(urllib.request.Request(LLM_URL + '/api/generate', json.dumps(body).encode(), {'Content-Type': 'application/json'}), timeout=30).read()
    except Exception as e: log('更新释放显存时间失败：', repr(e))

def set_llm(name):
    """换改错模型：先把旧的从显存卸掉（两个一起载着 8GB 显存放不下），再把新的载上。"""
    global LLM_MODEL
    old, LLM_MODEL = LLM_MODEL, name; cfg['llm'] = name; save_cfg(); log('改错模型：', name)
    def go():
        try: urllib.request.urlopen(urllib.request.Request(LLM_URL + '/api/generate', json.dumps({'model': old, 'keep_alive': 0}).encode(), {'Content-Type': 'application/json'}), timeout=30).read()
        except Exception as e: log('卸载旧改错模型失败：', repr(e))
        llm_warm()
    threading.Thread(target=go, daemon=True).start()

def llm_error(e):
    if isinstance(e, (socket.timeout, TimeoutError)) or 'timed out' in str(e): return L('改错太慢超时了，已直接用原话。', 'Cleanup timed out; your words were typed as is.')
    if isinstance(e, urllib.error.HTTPError) and e.code == 404: return L(f'改错服务里没有 {LLM_MODEL} 模型，已直接用原话。', f'Model {LLM_MODEL} is missing from the cleanup service; your words were typed as is.')
    if isinstance(e, (urllib.error.URLError, ConnectionError)): return L('改错服务没开（去设置里点「启动」），已直接用原话。', 'The cleanup service is off (click Start in Settings); your words were typed as is.')
    return L('改错出错了，已直接用原话。', 'Cleanup failed; your words were typed as is.')

def ollama_status():
    try:
        with urllib.request.urlopen(LLM_URL + '/api/tags', timeout=2) as r:
            names = [m['name'] for m in json.loads(r.read()).get('models', [])]
        return 'ok' if any(n.split(':latest')[0] == LLM_MODEL for n in names) else 'no_model'
    except Exception:
        return 'down'

def llm_vram():
    """改错模型现在占多少显存（GB）；没载着（释放了）返回 0，查不到返回 None。设置里改错服务那行说明用。"""
    try:
        with urllib.request.urlopen(LLM_URL + '/api/ps', timeout=2) as r:
            return next((round(m.get('size_vram', 0) / 2**30, 1) for m in json.loads(r.read()).get('models', []) if m['name'].split(':latest')[0] == LLM_MODEL), 0)
    except Exception: return None

OLLAMA_BACKOFF = (5, 15, 45)  # 自动启动失败后的指数退避秒数；走完后再次失败则熔断，等手动重试或 setup.ps1 结束后复位
ollama_proc = [None]  # Quill 自己拉起的 Ollama 进程；退出时只关它，不动用户本来开着的
ollama_owned = [False]  # 这台机器上 Ollama 只给 Quill 用：启动时已经在跑的也算 Quill 的，退出一起关
ollama_state = {'fails': 0, 'next_at': 0.0, 'delay': 0, 'tripped': False, 'starting': False, 'gen': 0}
ollama_lock = threading.Lock()
ollama_op_lock = threading.Lock()  # 串行化 ensure_ollama，避免后台自动重试与手动点击并发起两份进程
ollama_wake = threading.Event()

def ollama_snapshot():
    with ollama_lock: return dict(ollama_state)

def reset_ollama_retry(wake=True):
    """清零退避与熔断状态（手动点击重试或 setup.ps1 结束后调用），并立刻唤醒后台检查线程。"""
    with ollama_lock:
        ollama_state.update(fails=0, next_at=0.0, delay=0, tripped=False)
        ollama_state['gen'] += 1
        gen = ollama_state['gen']
    if wake: ollama_wake.set()
    return gen

def ollama_poll_delay():
    with ollama_lock:
        if ollama_state['next_at'] > 0 and not ollama_state['tripped']:
            rem = ollama_state['next_at'] - time.time()
            return 0.1 if rem <= 0 else min(8.0, max(0.5, rem))
    return 8.0

def ol_retry_info(snap, now=None):
    """设置页「改错服务」重试等待文案：按 next_at 算剩余秒数，已到点或正在拉起时显示正在重试。"""
    now = time.time() if now is None else now
    fails = snap['fails']
    rem = max(0, math.ceil(snap['next_at'] - now)) if snap['next_at'] > 0 else 0
    if snap['starting'] or rem <= 0:
        return L(f'自动启动失败 {fails} 次，正在重试…', f'Auto-start failed {fails}×; retrying now…')
    return L(f'自动启动失败 {fails} 次，{rem} 秒后重试', f'Auto-start failed {fails}×; retrying in {rem}s')

def start_ollama(quiet=False):
    """拉起 ollama serve，成功启动进程返回 True。quiet：自动重试时不再弹提示（第一次失败已经提示过）。"""
    exe = shutil.which('ollama') or os.path.expandvars(r'%LOCALAPPDATA%\Programs\Ollama\ollama.exe')
    try: ollama_proc[0] = subprocess.Popen([exe, 'serve'], creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); return True
    except Exception:
        log('启动 Ollama 失败', traceback.format_exc())
        if not quiet: notify(L('找不到改错服务 Ollama，可能没装好。', 'Cannot find the cleanup service Ollama. It may not be installed.'), 'err', tag='ollama')
        return False

def stop_ollama():
    """退出时关掉 Ollama。只关 Quill 拉起的那个；启动时就已经在跑的（ollama_owned）也关——这机器上只有 Quill 用它。"""
    p = ollama_proc[0]
    try:
        if p is not None and p.poll() is None:
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(p.pid)], creationflags=0x08000000, capture_output=True, timeout=10)
        elif ollama_owned[0]:
            subprocess.run(['taskkill', '/F', '/T', '/IM', 'ollama.exe'], creationflags=0x08000000, capture_output=True, timeout=10)
        log('已关闭改错服务')
    except Exception: log('关闭 Ollama 失败', traceback.format_exc())

def ensure_ollama(wait=20):
    """改错服务没开就自己拉起（用户不该管这个）。失败按 OLLAMA_BACKOFF 指数退避（5s → 15s → 45s），连续失败后熔断暂停自动重试；
    可在设置里手动点「重试」，或外部自行启动后自动恢复。"""
    with ollama_op_lock:
        st = ollama_status()
        if st != 'down':
            with ollama_lock:
                ollama_owned[0] = True
                ollama_state.update(fails=0, next_at=0.0, delay=0, tripped=False, starting=False)
            return st
        with ollama_lock:
            if ollama_state['tripped'] or time.time() < ollama_state['next_at']:
                return st
            if not ollama_installed():
                first = ollama_state['fails'] == 0
                ollama_state.update(fails=len(OLLAMA_BACKOFF) + 1, next_at=0.0, delay=0, tripped=True, starting=False)
                if first: log('未找到改错服务 Ollama，已暂停自动启动')
                return st
            quiet, start_gen = ollama_state['fails'] > 0, ollama_state['gen']
            ollama_state['starting'] = True
        old = ollama_proc[0]
        alive = old is not None and callable(getattr(old, 'poll', None)) and old.poll() is None
        if alive:
            log('改错服务暂未响应（进程仍在运行），等待恢复')
            started = True
        else:
            log('改错服务没开，自动启动')
            started = start_ollama(quiet=quiet)
        if started:
            end = time.time() + wait
            while time.time() < end:
                time.sleep(min(1.0, max(0.0, end - time.time())))
                st = ollama_status()
                if st != 'down':
                    with ollama_lock:
                        ollama_owned[0] = True
                        ollama_state.update(fails=0, next_at=0.0, delay=0, tripped=False, starting=False)
                    log('改错服务已恢复' if alive else '改错服务已自动启动')
                    return st
                p = ollama_proc[0]
                if p is not None and callable(getattr(p, 'poll', None)) and p.poll() is not None:
                    break
        with ollama_lock:
            if ollama_state['gen'] != start_gen:
                ollama_state['starting'] = False
                return st
            fails = ollama_state['fails'] + 1
            if fails <= len(OLLAMA_BACKOFF):
                delay = OLLAMA_BACKOFF[fails - 1]
                ollama_state.update(fails=fails, next_at=time.time() + delay, delay=delay, tripped=False, starting=False)
                log(f'自动启动改错服务没成功（第 {fails} 次），{delay} 秒后重试')
            else:
                ollama_state.update(fails=fails, next_at=0.0, delay=0, tripped=True, starting=False)
                log(f'自动启动改错服务连续失败 {fails} 次，已熔断暂停自动重试（可在设置里手动重试）')
                notify(L('改错服务连续启动失败，已暂停自动重试：去设置里点「重试」。',
                         'Cleanup service failed to start repeatedly; auto-retry paused. Click Retry in Settings.'), 'warn', tag='ollama')
        return st


# ---- 录音 / 识别 ----
def gpu_note():
    """识别慢的时候记一笔：显存、显卡占用率、占 CPU 最多的程序（查是谁把显卡 / 整机占住了）。"""
    try:
        g = subprocess.run(['nvidia-smi', '--query-gpu=memory.used,memory.total,utilization.gpu', '--format=csv,noheader'], capture_output=True, text=True, timeout=3, creationflags=0x08000000).stdout.strip()
        p = subprocess.run(['powershell', '-NoProfile', '-Command', "(Get-Process | Sort-Object CPU -Descending | Select-Object -First 4 | ForEach-Object { $_.ProcessName }) -join ','"], capture_output=True, text=True, timeout=5, creationflags=0x08000000).stdout.strip()
        return f'| 显卡 {g} | CPU 累计最多 {p}'
    except Exception as e: return f'| 查显卡失败 {e!r}'

def has_speech(a): return len(a) > RATE * 0.3 and float(np.abs(a).max()) > 0.01

CJK = re.compile(r'[一-鿿]')

# 说中文 → 出中文的快速路线：口头禅、口吃、重复按规则直接删（不到 1 毫秒）；只有带改口的才交给改错模型
ZH_FILLER = re.compile(r'(^|[，,。？！?!、])\s*(?:(?:[嗯呃额啊]|那个|就是)\s*[，,、]\s*)+')  # 句首 / 逗号后单独成一截的「嗯，」「那个，」
ZH_HMM = re.compile(r'[嗯呃]+[，,、]?')
ZH_STUTTER = re.compile(r'([一-鿿])(?:[，,、]?\1){2,}|([一-鿿])[，,、]\2')  # 我我我 / 我，我
ZH_REPEAT = re.compile(r'([一-鿿][^。？！?!]{1,15}?)(?:[，,、]?\1)+')  # 我想我想 / 但是，但是 / 整句重说
ZH_KEEP = set('研究 讨论 休息 考虑 商量 学习 了解 介绍 检查 收拾 打听 活动 锻炼 整理 准备 尝试 体验 熟悉 打扫 认识 比较 练习 哈哈 呵呵 嘿嘿 嘻嘻'.split())  # 本来就叠着说的词（还有「一步一步」这种「一」开头的）
ZH_FIX = re.compile(r'不对(?=[，,、])|我是说|我的意思是|说错|重说|哦不|噢不|算了|(?:^|[，,。？！?!])\s*(?:不是|应该是)')  # 「大小不对。」是原话，后面跟逗号才是改口
ZH_RESTART = re.compile(r'([一-鿿]{1,2})[^，,。？！?!]{0,5}(?<![了的吗呢吧])[，,]\s*\1')  # 「去那个，去超市」：说一半从头再来；「就放不下了，就不行」前半句说完了，不算

def zh_tidy(t):
    t = re.sub(r'(?<=[一-鿿，。？！、])\s+(?=[一-鿿])', '', t.strip())  # 中文段之间不要空格
    t = ZH_FILLER.sub(lambda m: m.group(1), t)
    t = ZH_HMM.sub('', t)
    t = ZH_REPEAT.sub(lambda m: m.group(0) if m.group(1) in ZH_KEEP or m.group(1)[0] == '一'
                      or m.group(1) in ('这个', '那个') and m.group(0) != m.group(1) * 2 else m.group(1), t)  # 先合重复的词，「谢谢谢谢」才不会被当成口吃；「做这个，这个是开源的」可能是两个意思，交给模型看

    t = ZH_STUTTER.sub(lambda m: m.group(1) or m.group(2), t)
    t = re.sub(r'[，,、]\s*(?=[，,、。？！?!])', '', t)  # 删完剩下的空逗号
    return zh_num(t.lstrip('，,、。 ') or t)

_ZD = dict(zip('零〇一二两三四五六七八九', '001223456789'))
def _zh_int(s):
    """「十二」→ 12、「五」→ 5（只管 1~99）。"""
    a, _, b = s.partition('十')
    return (int(_ZD[a]) if a else 1) * 10 + (int(_ZD[b]) if b else 0) if '十' in s else int(_ZD[s])

def zh_num(t):
    """Whisper 把日期、整百的数写成汉字（二六年五月、一百五），换成阿拉伯数字。「三四年」「七十块」「一下」这种不动。"""
    t = re.sub(r'(?:([二〇零一][〇零一二三四五六七八九]{3})|([〇零一二三四五六七八九]{2}))年(?=[一二三四五六七八九十]{1,2}月)|([二〇零一][〇零一二三四五六七八九]{3})年',
               lambda m: ''.join(_ZD[c] for c in (m[1] or m[2] or m[3])) + '年', t)  # 四位年份，或后面跟着月份的两位年份
    t = re.sub(r'(?<=\d年)([一二三四五六七八九十]{1,3})(?=月)', lambda m: str(_zh_int(m[1])), t)
    t = re.sub(r'(?<=\d月)([一二三四五六七八九十]{1,3})(?=[号日])', lambda m: str(_zh_int(m[1])), t)
    def hundred(m):
        r = m[2] or ''
        return str(int(_ZD[m[1]]) * 100 + (int(_ZD[r[1]]) if r[:1] == '零' else _zh_int(r) if '十' in r else int(_ZD[r]) * 10 if r else 0))
    return re.sub(r'([一二两三四五六七八九])百(零[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?|[一二三四五六七八九](?!十))?(?![分万千亿十零一二三四五六七八九])',
                  hundred, t)  # 一百五 → 150、两百 → 200、一百零五 → 105、一百五十三 → 153；百分之、一百万不动

def zh_needs_llm(t):
    """出中文这段要不要送模型：只送带改口的。每句都送改错字反而更差（cer_eval：CER 2.37% → 6.19%，会删原话、改出错字）。"""
    return bool(ZH_FIX.search(t) or ZH_RESTART.search(t))

def zh_punct(t):
    """Whisper 出中文时标点是英文半角（逗号、问号），换成全角；中文字之间的空格去掉。数字里的小数点不动。"""
    t = re.sub(r'(?<=[一-鿿])\s*([,?!:;])\s*', lambda m: {',': '，', '?': '？', '!': '！', ':': '：', ';': '；'}[m.group(1)], t)
    return re.sub(r'(?<=[一-鿿，。？！：；])\s+(?=[一-鿿])', '', t).strip()


class Seg:
    """一句话：识别好的原文 + 改错结果（后台改，每个字段一出来就能用）。"""
    def __init__(self, raw, lang='en', *, enqueue=True):
        self.raw, self.lang, self.out, self.cv = raw, lang, {}, threading.Condition()
        self.text = raw  # 送去改的文字，prep() 在后台换词 / 理干净
        self.failed = False  # 改错服务出错、原样输出了（浮窗左边显示橙色「!」）
        if lang == 'zhzh': self.out['zh'] = ''  # 说中文 → 出中文：没有翻译那行
        if enqueue: fixq.put(self)

    def prep(self):
        """后台（fix_worker）里做：先按常用词表换掉听错的词，出中文再用规则删口头禅 / 重复。返回还要不要送模型改。
        不放在 __init__：易混词要问一次模型（is_term），Ollama 正忙 / 在载入时要排队。"""
        self.text = apply_glossary(self.raw)
        if self.lang == 'zhzh':
            self.text = zh_tidy(self.text)
            if not zh_needs_llm(self.text): self.put('fixed', self.text); return False  # 没有改口、不用改错字：不等模型
        return True

    def put(self, k, v):
        with self.cv: self.out[k] = v; self.cv.notify_all()

    def get(self, k, timeout=120):
        with self.cv: self.cv.wait_for(lambda: k in self.out, timeout)
        return self.out.get(k, '' if k == 'zh' else self.text)

fixq = queue.Queue()
def fix_worker():
    while True:
        s = fixq.get()
        try:
            if s.prep(): llm(s.text, s.put, lang=s.lang)
        except Exception as e:
            log('改错失败：', repr(e)); err = '（' + llm_error(e) + '）'; s.failed = True
            if s.lang == 'zhzh': notify(llm_error(e), 'warn')  # 没有翻译那行可以放提示
            for k in FIELDS:
                if k not in s.out: s.put(k, err if k == 'zh' else s.text)


REC_DIR, REC_KEEP = HERE / 'recordings', 1000
def save_rec(audio):
    """settings.json 里 "save_audio": true 时把每句录音存成 wav（拿来对比识别模型；不进 git，只留最近 REC_KEEP 句）。"""
    try:
        REC_DIR.mkdir(exist_ok=True); name = f'{datetime.now():%Y%m%d-%H%M%S}'
        with wave.open(str(REC_DIR / f'{name}.wav'), 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes((np.clip(audio.reshape(-1), -1, 1) * 32767).astype(np.int16).tobytes())
        for old in sorted(REC_DIR.glob('*.wav'))[:-REC_KEEP]: old.unlink()
        return name
    except Exception: log('存录音失败', traceback.format_exc())
REC_OF = {}  # 识别原文 → 录音名，写记录时带上（harvest.py 靠它配录音）

class Job:
    """一次录音。说话时每隔约 1 秒用 Whisper 把目前为止的整段认一遍给浮窗看（heard）；松开后整段再认一次，结果当一句去改。"""
    def __init__(self, by_key, lang='en', out='en'):
        self.by_key, self.auto, self.out, self.heard = by_key, lang == 'auto', out, ''
        self.asr_policy = cfg.get('asr', 'auto')
        self.stream_lock = threading.Lock()
        self.prefix, self.transcript, self.consumed, self.token_limit = '', '', 0, 10
        self.stream_error = None
        self.lang = 'zh' if self.auto else lang  # 自动：先按中文认。说的是英文时，按中文认出来的照样是英文（715 段真实录音 + 40 段英文只判错 1 段），不用再认一遍
        self.seg_lang = 'zhzh' if self.lang == 'zh' and out == 'zh' else self.lang  # 改错用哪套提示词

    def finish(self, a):
        """松开后整段给 Whisper（最多等 WHISPER_TIMEOUT 秒），出错 / 超时就用最后一次预览的字。没声音不送（Whisper 对着静音会编一句）。"""
        speech = has_speech(a)
        if not speech:
            self.miss = False
            return None
        text = eng.final_text(self, a)
        self.miss = speech and not text  # 整段识别超时 / 出错，用的是预览（stats.tsv 记一笔）
        text = text or self.heard
        mark('wh')
        if not re.search(r'\w', text): return None  # 只有标点（「。 。 。」）：当没听清，别粘出去
        if self.auto and not re.search(r'[一-鿿]', text): self.lang = self.seg_lang = 'en'
        return Seg(text, self.seg_lang)


def youdao_dir():
    folder = HERE / 'models/r2t2'
    files = ('model.gguf', 'mmproj.gguf', 'tokenizer.json', 'llama/llama-server.exe', 'llama/.b10950-ready')
    return folder if all((folder / f).is_file() for f in files) else None

def own_server(process):
    """A Windows job closes our server even if the GUI is force-closed."""
    from ctypes import wintypes as wt
    class Basic(ctypes.Structure):
        _fields_ = [('times', ctypes.c_int64 * 2), ('flags', wt.DWORD), ('minimum', ctypes.c_size_t),
                    ('maximum', ctypes.c_size_t), ('processes', wt.DWORD), ('affinity', ctypes.c_size_t),
                    ('priority', wt.DWORD), ('scheduling', wt.DWORD)]
    class Extended(ctypes.Structure):
        _fields_ = [('basic', Basic), ('io', ctypes.c_uint64 * 6), ('memory', ctypes.c_size_t * 4)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes, kernel.CreateJobObjectW.restype = [ctypes.c_void_p, wt.LPCWSTR], wt.HANDLE
    kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle: raise ctypes.WinError(ctypes.get_last_error())
    info = Extended(); info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info))
            and kernel.AssignProcessToJobObject(handle, int(process._handle))):
        err = ctypes.get_last_error(); kernel.CloseHandle(handle); raise ctypes.WinError(err)
    return lambda: kernel.CloseHandle(handle)

class Youdao:
    name = 'youdao'
    step = 10240  # 640 ms at 16 kHz; the first block has 160 ms extra lookahead

    def __init__(self):
        from tokenizers import Tokenizer
        folder = youdao_dir()
        if folder is None: raise RuntimeError('noyoudao')
        self.tokens = Tokenizer.from_file(str(folder / 'tokenizer.json'))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); self.port = sock.getsockname()[1]
        self.key = os.urandom(32).hex()
        cmd = [str(folder / 'llama/llama-server.exe'), '-m', str(folder / 'model.gguf'), '--mmproj', str(folder / 'mmproj.gguf'),
               '--host', '127.0.0.1', '--port', str(self.port), '--api-key', self.key, '--offline', '-ngl', '99', '-c', '4096', '-np', '1', '--log-disable']
        env = os.environ.copy()
        env['PATH'] = os.pathsep.join([str(p) for p in cublas_dirs()] + [env.get('PATH', '')])
        self.p = subprocess.Popen(cmd, env=env, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, creationflags=0x08000000)
        self.close_job = None
        try:
            self.close_job = own_server(self.p)
            deadline = time.monotonic() + 60
            while self.p.poll() is None and time.monotonic() < deadline:
                try:
                    props = self.request('/props', timeout=1)
                    if props.get('modalities', {}).get('audio'):
                        self.marker = props['media_marker']
                        self.decode(np.zeros(6400, np.float32), 'en', '', 4)
                        return
                except (ConnectionError, TimeoutError, http.client.HTTPException): pass
                time.sleep(0.15)
            raise RuntimeError('Youdao server failed to start')
        except Exception:
            self.close()
            raise

    def close(self):
        if self.close_job:
            self.close_job(); self.close_job = None
        try: self.p.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.p.kill(); self.p.wait(timeout=5)

    def request(self, path, data=None, timeout=WHISPER_TIMEOUT):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=timeout)
        try:
            conn.request('POST' if data is not None else 'GET', path, None if data is None else json.dumps(data),
                         {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.key})
            resp = conn.getresponse()
            if resp.status == 503 and path == '/props': raise ConnectionError('loading')
            if resp.status != 200: raise RuntimeError(f'Youdao HTTP {resp.status}')
            return json.loads(resp.read())
        finally: conn.close()

    def decode(self, audio, lang, prefix, limit):
        terms = glossary()[0]
        if lang == 'en':
            terms = [t for t in terms if t.isascii()]
            hint = 'Glossary: ' + ', '.join(terms) + '.' if terms else ''
        else:
            hint = ('以下是普通话的句子，使用简体中文。' if lang == 'zh' else '') + ('常用词：' + '、'.join(terms) + '。' if terms else '')
        tag = {'en': 'language English<asr_text>', 'zh': 'language Chinese<asr_text>', 'auto': ''}[lang]
        prompt = f'<|im_start|>system\n{hint}<|im_end|>\n<|im_start|>user\n{self.marker}<|im_end|>\n<|im_start|>assistant\n{tag}{prefix}'
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as w:
            w.setparams((1, 2, RATE, 0, 'NONE', 'not compressed'))
            w.writeframes(np.clip(audio * 32768, -32768, 32767).astype(np.int16).tobytes())
        blob = base64.b64encode(buf.getvalue()).decode('ascii')
        reply = self.request('/completion', {'prompt': {'prompt_string': prompt, 'multimodal_data': [blob]},
                             'temperature': 0, 'repeat_penalty': 1, 'n_predict': limit, 'cache_prompt': False, 'seed': 42})
        return (prefix + reply['content']).replace('\ufffd', '').split('|')[0]

    def advance(self, job, audio, final=False):
        lang = 'auto' if job.auto else job.lang
        end = len(audio) if final else job.consumed + (self.step if job.consumed else self.step + 2560)
        if end > len(audio) or (not final and end <= job.consumed): return job.transcript
        # If the hotkey was released before previews caught up, allow enough tokens for the unprocessed tail.
        limit = max(32, (end - job.consumed) // 800 + 8) if final else job.token_limit
        raw = self.decode(audio[:end], lang, job.prefix, min(2048, limit))
        text = raw.partition('<asr_text>')[2] if job.auto else raw
        ids = self.tokens.encode(raw, add_special_tokens=False).ids[:-1]
        stable = self.tokens.decode(ids, skip_special_tokens=False)
        while ids and '\ufffd' in stable:
            ids.pop(); stable = self.tokens.decode(ids, skip_special_tokens=False)
        if job.auto and not text: stable = ''
        job.token_limit = 8 if len(stable) > len(job.prefix) else min(16, job.token_limit + 1)
        job.consumed, job.prefix, job.transcript = end, stable, text.strip()
        return job.transcript

WH_ERRORS = {'nogpu': ('没有 NVIDIA 显卡：语音识别需要 NVIDIA 显卡。', 'Speech recognition needs an NVIDIA GPU.'),
             'noyoudao': ('缺少有道识别模型或运行程序。', 'Youdao model or runtime is missing.'),
             'nolib': ('缺显卡运行库（cuBLAS）：去设置里识别模型那张卡片点「修复」。', 'Missing GPU runtime (cuBLAS): click Fix on the Speech model card in Settings.'),
             'nomodel': ('没有识别模型（models\\whisper）：去设置里识别模型那张卡片点「下载」。', 'No speech model (models\\whisper): click Download on the Speech model card in Settings.'),
             'error': ('识别模型加载失败，详情见 run.log。', 'The speech model failed to load. See run.log.')}

class Engine:
    def __init__(self):
        self.wh, self.load_error, self.loaded = None, '', threading.Event()  # Whisper 识别子进程，载不了就是 None
        self.wh_state = 'loading'  # loading / ok / nogpu 没有 NVIDIA 显卡 / nolib 缺 cuBLAS / nomodel 没下 Whisper 模型 / error
        self.switch_lock, self.gate = threading.Lock(), threading.Lock()
        self.spare_since, self.retry_youdao = None, 0.
        self.retry_pending = False
        self.stream, self.rec, self.src, self.chunks, self.probe, self.peak = None, False, None, [], None, 0.0
        self.key_paused, self.busy, self.job, self.tried = False, False, None, False  # tried：已经试过打开麦克风

    def _cb(self, d, *_):
        self.peak = max(self.peak, float(np.abs(d).max()))
        if self.rec: self.chunks.append(d.copy())
        if self.probe is not None: self.probe.append(d.copy())

    def devices(self):
        try:
            return [d['name'] for d in sd.query_devices() if d['hostapi'] == 0 and d['max_input_channels'] > 0
                    and '映射' not in d['name'] and 'Mapper' not in d['name']]
        except Exception: return []

    def open(self, name):
        self.tried = True
        if self.stream:
            try: self.stream.close()
            except Exception: pass
            self.stream = None
        dev = None
        if name:
            for i, d in enumerate(sd.query_devices()):
                if d['hostapi'] == 0 and d['max_input_channels'] > 0 and d['name'] == name: dev = i; break
        try:
            self.stream = sd.InputStream(device=dev, samplerate=RATE, channels=1, dtype='float32', callback=self._cb)
            self.stream.start(); log('麦克风：', name or '系统默认'); return True
        except Exception:
            log('麦克风打不开', name, traceback.format_exc()); self.stream = None
            notify(L('这个麦克风打不开：换一个试试，或检查 Windows 设置 → 隐私和安全性 → 麦克风。', "Can't open this microphone. Try another one, or check Windows Settings → Privacy & security → Microphone."), 'err'); return False

    def target_model(self):
        mode = cfg.get('asr', 'auto')
        if mode in ('whisper', 'youdao'): return mode
        now = time.monotonic()
        current = getattr(self.wh, 'name', None)
        if youdao_dir() is None or now < self.retry_youdao: return 'whisper'
        try:
            smi = subprocess.run(['nvidia-smi', '-i', '0', '--query-gpu=memory.free', '--format=csv,noheader,nounits'],
                                 capture_output=True, text=True, timeout=3, creationflags=0x08000000, check=True)
            free = int(smi.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            self.spare_since = None
            return 'whisper'
        # Free memory excludes resident models. Credit the current ASR and reserve only the missing part of Qwen.
        reserve = max(0, (4608 if LLM_MODEL.endswith(':8b') else 3072) - 1024 * (llm_vram() or 0)) if llm_opts()[1] else 0
        budget = free + {'youdao': 3584, 'whisper': 1024}.get(current, 0) - reserve
        if budget < (3840 if current == 'youdao' else 4224):
            self.spare_since = None
            return 'whisper'
        if self.spare_since is None: self.spare_since = now
        return 'youdao' if current != 'whisper' or now - self.spare_since >= 24 else 'whisper'

    def replace_model(self, target):
        old, self.wh = self.wh, None
        if old: old.close()
        if not nvidia_gpu(): raise RuntimeError('nogpu')
        if target == 'youdao': self.wh = Youdao()
        else:
            if not (HERE / 'models/whisper/model.bin').is_file(): raise RuntimeError('nomodel')
            self.wh = AsrProc()
        self.wh_state, self.load_error = 'ok', ''
        log('识别模型已加载', self.wh.name)

    def reconcile(self, initial=False, retry=False):
        with self.switch_lock:
            self.retry_pending |= retry
            if not initial and (not self.loaded.is_set() or self.busy or self.rec): return
            target = self.target_model()
            if self.wh and self.wh.name == target and self.wh.p.poll() is None:
                self.retry_pending = False
                return
            if not initial and not self.retry_pending and self.wh_state not in ('loading', 'ok'): return
            with self.gate:
                if not initial and (self.rec or self.busy): return
                self.retry_pending = False
                self.loaded.clear(); self.wh_state = 'loading'
            post('mode')
            try:
                try: self.replace_model(target)
                except Exception:
                    if target != 'youdao' or cfg.get('asr', 'auto') != 'auto': raise
                    log('有道不可用，回退 Whisper', traceback.format_exc())
                    self.retry_youdao = time.monotonic() + 60
                    self.replace_model('whisper')
            except Exception as e:
                k = str(e).lower()
                self.wh_state = k if k in WH_ERRORS else 'error'
                self.load_error = L(*WH_ERRORS[self.wh_state]); log('识别模型没加载：', traceback.format_exc())
            finally:
                self.loaded.set()
            if not self.rec and not self.busy: post('state', self.idle_state())
            post('mode')

    def load(self):
        self.reconcile(initial=True)
        if self.wh and llm_hello(): log('改错模型已预热', '（显卡）' if llm_opts()[1] else '（CPU）')

    def idle_state(self): return 'ready' if self.wh else 'error' if self.loaded.is_set() else 'loading'

    def recognize(self, a, lang='en', preview=False):
        """lang：en 说英文 / zh 说中文（Whisper language=zh，标点换全角）。preview：说话时的预览（解码从简，见 asr_worker）。"""
        if not self.wh: return ''
        backend = self.wh
        if isinstance(backend, Youdao):
            t = backend.advance(Job(False, lang), a, final=True)
        else: t = backend.recognize(a, zh=lang == 'zh', preview=preview)
        return zh_punct(t) if lang == 'zh' else t

    def final_text(self, job, audio):
        backend = self.wh
        if isinstance(backend, Youdao):
            try:
                with job.stream_lock:
                    if job.stream_error: raise job.stream_error
                    text = backend.advance(job, audio, final=True)
                    if text: return zh_punct(text) if job.lang == 'zh' else text
                    raise ValueError('empty Youdao transcript')
            except Exception as e:
                log('有道本句未完成', repr(e))
                if job.asr_policy != 'auto': return ''
            # The microphone buffer belongs to the job and survives unloading the failed backend.
            with self.switch_lock:
                self.retry_youdao = time.monotonic() + 60; self.spare_since = None
                try: self.replace_model('whisper')
                except Exception:
                    self.wh_state = 'error'; self.load_error = L(*WH_ERRORS['error'])
                    log('Whisper 回退失败', traceback.format_exc()); post('mode'); return ''
                log('保留本句录音，用 Whisper 重试'); post('mode')
        return self.whisper_start(audio, job.lang)()

    def whisper_start(self, a, lang='en'):
        """在后台开跑，返回 wait()：最多等 WHISPER_TIMEOUT 秒；出错 / 超时返回 ''。"""
        got = []; t = time.time(); backend = self.wh
        def run():
            try: got.append(self.recognize(a, lang))
            except Exception as e: log('Whisper 出错：', repr(e))
        th = threading.Thread(target=run, daemon=True); th.start()
        def wait():
            th.join(max(0.0, WHISPER_TIMEOUT - (time.time() - t)))
            if not got:
                log(f'Whisper 没出结果（{time.time() - t:.1f}s），用预览的', gpu_note())
                if backend is self.wh and isinstance(backend, AsrProc): backend.abort()
                return ''
            dt = time.time() - t; log(f'Whisper {dt:.1f}s', gpu_note() if dt > 3 else ''); return got[0]
        return wait

    def audio(self):
        ch = list(self.chunks)
        return np.concatenate(ch)[:, 0] if ch else np.zeros(0, np.float32)

    def start(self, src):
        with self.gate:
            if self.rec or self.busy: return
            self.chunks.clear(); self.src, self.rec = src, True
            self.job = job = Job(src == 'key', cfg['lang'], cfg.get('zh_out', 'en'))
        log('开始录音', src); post('state', 'rec', src == 'key')
        threading.Thread(target=self.live, args=(job,), daemon=True).start()
        if time.time() - last_llm[0] > min(1200, keep_secs() - 10): threading.Thread(target=llm_warm, daemon=True).start()  # 闲到快被卸掉（或已卸掉）：边说边把模型载回来；释放显存设 2 分钟时原来要闲 20 分钟才预热，2~20 分钟之间松开后要现载模型（多 2~5 秒）

    def live(self, job):
        """说话时的预览：每隔 PREVIEW_EVERY 秒把目前为止的整段给 Whisper 认一遍（显卡上一次零点几秒）。
        说得长、一次认得比间隔还久时，间隔拉到上次耗时的两倍：预览最多占一半显卡，松开后的整段识别不用排长队。"""
        self.loaded.wait()
        backend = self.wh
        if isinstance(backend, Youdao):
            while self.rec and self.job is job:
                size = job.consumed + (backend.step if job.consumed else backend.step + 2560)
                # Avoid copying the whole recording while waiting for a new block.
                if sum(len(c) for c in self.chunks) < size:
                    time.sleep(0.025); continue
                with job.stream_lock:
                    if not self.rec or self.job is not job: return
                    audio = self.audio()
                    if not has_speech(audio[:size]):
                        job.consumed = size
                        continue
                    try: text = backend.advance(job, audio)
                    except Exception as e:
                        job.stream_error = e; return
                if self.rec and self.job is job and re.search(r'\w', text) and not PHANTOM.search(text):
                    job.heard = text; post('live', text, '')
            return
        t, gap = time.time(), PREVIEW_EVERY
        while True:
            time.sleep(max(0.05, t + gap - time.time()))
            if not self.rec or self.job is not job: return
            t = time.time(); a = self.audio()
            if not self.wh or not has_speech(a) or len(a) < RATE * PREVIEW_MIN: continue
            try: text = self.recognize(a, job.lang, preview=True); gap = max(PREVIEW_EVERY, 2 * (time.time() - t))
            except Exception: log('预览识别出错', traceback.format_exc()); continue
            if PHANTOM.search(text) or not re.search(r'\w', text): continue
            if self.rec and self.job is job: job.heard = text; post('live', text, '')

    def stop(self):
        with self.gate:
            if not self.rec: return
            self.rec = False; self.busy = self.job; lat.clear(); mark('rel')
        threading.Thread(target=self.work, args=(self.audio(), self.job), daemon=True).start()

    def work(self, audio, job):
        try: self._work(audio, job)
        except Exception:
            log('出错：', traceback.format_exc())
            notify(L('出了点问题，已记到 run.log。再试一次；还不行就把 run.log 发给 Claude 看。', 'Something went wrong (saved to run.log). Try again; if it keeps happening, send run.log to Claude.'), 'err', True)
        finally:
            if self.busy is job: self.busy = False; post('state', self.idle_state())

    def _work(self, audio, job):
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        log(f'录到 {len(audio) / RATE:.1f}s，音量峰值 {peak:.4f}')
        if len(audio) < RATE * 0.3: return notify(L('按得太短了：按住说完一整句再松开。', 'Too short: hold the key until you finish the sentence.'), 'warn', True)
        if peak < 0.003: post('mic_bad'); return notify(L(*MIC_HINT), 'err', True)
        rec = save_rec(audio) if cfg.get('save_audio') else None
        post('state', 'busy', job.by_key)
        self.loaded.wait()
        if not self.wh: return notify(self.load_error, 'err', True)
        t = time.time(); seg = job.finish(audio)
        if not seg: save_stat(job, audio, None, rec); return notify(L('没听清，再说一次（靠近麦克风、说慢一点）。', "Didn't catch that. Try again, a bit closer and slower."), 'warn', True)
        raw = seg.raw; post('thinking', raw)
        if rec: REC_OF[raw] = rec
        fixed = seg.get('fixed')
        log('识别：', *((raw, '| 改后：', fixed) if cfg.get('hist', True) else ('（记录已关，不记内容）',)), f'| 松开后 {time.time() - t:.1f}s')
        if job.by_key: paste(fixed)
        else: root.after(0, lambda: set_clip(fixed))
        if not job.by_key: mark('paste')
        r0 = lat.get('rel', t)  # 分段计时（松开后第几秒）：Whisper / 改错首字 / 英文写完 / 粘贴
        log('计时 ' + ' '.join(f'{n}={lat[k] - r0:.2f}' for n, k in ((active_asr(), 'wh'), ('首字', 'llm_first'), ('英文', 'llm_en'), ('粘贴', 'paste')) if k in lat))
        save_stat(job, audio, seg, rec)
        n = next(SEG_NO); post('fixed', n, raw, fixed, job.by_key, seg.failed)
        if self.busy is job: self.busy = False; post('state', 'ready')  # 中文翻译还在后台出，不耽误说下一句
        post('zh', n, seg.get('zh'))

    def probe_record(self, secs):
        self.probe = []; time.sleep(secs); p, self.probe = self.probe, None
        return (max((float(np.abs(c).max()) for c in p), default=0.0), sum(len(c) for c in p))

    def wait_any_key(self, timeout):
        """等用户按下任意一个键，返回它的键码（不监听键盘内容，只看哪个键被按住）。"""
        held = {v for v in SCAN if key_down(v)}; end = time.time() + timeout
        while time.time() < end:
            for v in SCAN:
                if key_down(v):
                    if v not in held: return v
                else: held.discard(v)
            time.sleep(0.015)
        return None

    def hotkey_loop(self):
        """每 20ms 查一次快捷键是否按住（GetAsyncKeyState），不用低级键盘钩子，钩子被系统摘掉也不受影响。"""
        down = False
        while True:
            time.sleep(0.02)
            if self.key_paused: down = False; continue
            vk = cfg['hotkey']; d = key_down(vk)
            try:  # 出一次错（比如 run.log 被别的程序锁住）线程就退了、快捷键永久失灵 → 记下来接着查
                if d and not down and vk in (0xA4, 0xA5, 0x5B, 0x5C): tap(0xE8)  # 垫一个空键：单按 Alt 松开会激活菜单栏、单按 Win 会弹开始菜单
                if d and not down:
                    self.start('key')
                elif not d and down and self.src == 'key':
                    self.stop()
            except Exception:
                try: log('快捷键出错', traceback.format_exc())
                except Exception: pass
            down = d

# Whisper 偶尔陷进循环，同一截一直重复到长度上限（「为什么要用这个：Claude、Claude、…、Claud」）。连着 5 次以上、重复部分满 12 字才算：
# 「快点快点快点快点」「100000」不动。只留一次，末尾被截断的半截也删掉
LOOP = re.compile(r'(.{1,30}?)\1{4,}(?:(.{0,29})$)?')
def unloop(t):
    def one(m):
        u, tail = m.group(1), m.group(2) or ''
        if len(m.group(0)) - len(tail) < 12: return m.group(0)
        if u.startswith(tail): tail = ''
        return (u if tail else u.rstrip('、，, ')) + tail
    return LOOP.sub(one, t.replace('�', ''))  # �：循环里半个字的字节，夹在中间会把一串重复切碎

# ---- 识别子进程 ----
# CUDA / ctranslate2 初始化慢、占 GIL，放在界面进程里刚打开的窗口就点不动 → 识别放在单独的子进程里
# （app.pyw --asr-worker），这边只用管道送音频、收文字。父 → 子：4 字节样本数 + float32；子 → 父：4 字节长度 + UTF-8（启动时先回 OK 或出错信息）。
def asr_worker():
    """Whisper large-v3-turbo（faster-whisper，显卡，约 1GB 显存），带上常用词当提示。"""
    global _log_to_stderr
    _log_to_stderr = True  # 子进程不直接打开 run.log，经 stderr 交给主进程统一写盘轮转
    inp = sys.stdin.buffer; sys.stdout = None  # log() 别往管道里打印
    out = os.fdopen(os.dup(1), 'wb')  # 协议走 fd 1 的副本；fd 1 本身指到 devnull：CUDA / ctranslate2 在 C 层往 stdout 打的字不会混进管道
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    def send(s): b = s.encode('utf-8'); out.write(len(b).to_bytes(4, 'little') + b); out.flush()
    try:
        if not nvidia_gpu(): return send('NOGPU')
        ds = cublas_dirs()  # 要放进 PATH（只 add_dll_directory 不够）
        if ds: os.environ['PATH'] = str(ds[0]) + os.pathsep + os.environ['PATH']
        from faster_whisper import WhisperModel
        m = WhisperModel(str(HERE / 'models' / 'whisper'), device='cuda', compute_type='int8_float16')
        list(m.transcribe(np.random.default_rng(0).normal(0, 0.05, RATE * 2).astype(np.float32), language='en')[0])  # 先真跑一次（transcribe 返回生成器，不取结果就什么都没算）：缺 cuBLAS 在这里就报出来，第一句也不用等编译
        for lg, bm in (('en', 1), ('zh', 5), ('zh', 1)):  # 再各用 20 秒的静音跑一次英文 / 中文的解码设置：第一句真话不用再等 CUDA 初始化（结果不要）
            try: list(m.transcribe(np.zeros(RATE * 20, np.float32), language=lg, beam_size=bm, condition_on_previous_text=False)[0])
            except Exception: pass
        def rec(a, zh=False, preview=False):
            terms = [t for t in glossary()[0] if zh or t.isascii()]  # 中文提示带中文词，英文提示只带英文词
            if zh: prompt, kw = '以下是普通话的句子，使用简体中文。' + ('常用词：' + '、'.join(terms) + '。' if terms else ''), dict(language='zh', beam_size=1 if preview else 5)  # 预览只给浮窗看，贪心解码就够，松开后的整段才用束搜索
            else: prompt, kw = ('Glossary: ' + ', '.join(terms) + '.') if terms else None, dict(language='en', beam_size=1)
            # 温度回退默认 0→1.0 六档，置信度低时整段重解码最多 6 次：真实录音（cer_eval auto，147 段）上限改 0.2 后字错率不变，总耗时 77s → 53s、最慢一段 2.4s → 1.2s
            segs, _ = m.transcribe(a, condition_on_previous_text=False, initial_prompt=prompt, temperature=0.0 if preview else (0.0, 0.2), **kw)
            parts = [t for s in segs if (t := s.text.strip())]
            if not zh: return unloop(' '.join(parts))
            return unloop(''.join(' ' + p if i and parts[i - 1][-1].isascii() and p[0].isascii() else p for i, p in enumerate(parts)))  # 中文段之间不加空格；自动模式按中文认英文时，两段英文之间要空格（「wantsYesterday」）
    except Exception as e:
        log('识别子进程加载失败', traceback.format_exc())
        return send('NOLIB' if 'cublas' in str(e).lower() else 'models\\whisper 里的文件可能缺了')
    send('OK')
    while len(h := inp.read(4)) == 4:  # 主程序退出、管道关掉就结束
        n = int.from_bytes(h, 'little'); zh, pv = bool(n >> 31), bool(n >> 30 & 1); n &= 0x3FFFFFFF  # 长度最高位 = 这段是中文，次高位 = 预览
        a = np.frombuffer(inp.read(n * 4), np.float32)
        try: send(rec(a, zh, pv).strip() if len(a) else '')
        except Exception: log('识别出错', traceback.format_exc()); send('')

class AsrProc:
    """识别子进程的代理（几个线程都会调，排队）。"""
    name = 'whisper'

    def __init__(self):
        self.closed = False
        self.lock, self.aborted = threading.Lock(), False
        self.spawn()

    def abort(self):
        """超时了：杀掉子进程。正在等结果的那次调用读到 EOF，会重开子进程、不再重试这段。"""
        self.aborted = True
        try: self.p.kill()
        except Exception: pass

    def close(self):
        self.closed = True
        self.p.stdin.close()
        try: self.p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.p.kill(); self.p.wait()

    def spawn(self):
        exe = Path(sys.executable).with_name('pythonw.exe')
        env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        cmd = [str(exe), str(HERE / 'app.pyw'), '--asr-worker']
        if WORDS_FILE.parent != HERE:
            cmd.extend(['--data-dir', str(WORDS_FILE.parent.resolve())])
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=HERE, env=env, creationflags=0x08000000)  # CREATE_NO_WINDOW
        threading.Thread(target=self._drain_stderr, args=(self.p.stderr,), daemon=True).start()
        if (msg := self._recv()) != 'OK': raise RuntimeError(msg)

    @staticmethod
    def _drain_stderr(stream):
        """子进程 stderr（含 log 和未捕获异常）转发到主进程 run.log，避免子进程持有日志文件句柄导致 Windows 跨天轮转失败。"""
        try:
            for raw in stream:
                line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
                if line: log('[asr-worker]', line)
        except Exception: pass
        finally:
            try: stream.close()
            except Exception: pass

    def _recv(self):
        h = self.p.stdout.read(4)
        if len(h) < 4: raise RuntimeError('识别子进程退出了')
        return self.p.stdout.read(int.from_bytes(h, 'little')).decode('utf-8')

    def recognize(self, a, zh=False, preview=False):
        a = np.ascontiguousarray(a, np.float32); msg = (len(a) | zh << 31 | preview << 30).to_bytes(4, 'little') + a.tobytes()  # 最高位 = 说中文，次高位 = 预览（见 asr_worker）
        with self.lock:
            if self.closed: return ''
            try:
                self.p.stdin.write(msg); self.p.stdin.flush(); return self._recv()
            except (OSError, RuntimeError):  # 子进程没了（被杀 / 崩了）：重开一个再试一次，不然之后每句都识别不了
                if self.closed: return ''
                log('识别子进程断了，重开'); self.p.kill(); self.spawn()
                if self.aborted: self.aborted = False; return ''  # 是超时杀掉的：这段已经用了预览的字，不再认
                self.p.stdin.write(msg); self.p.stdin.flush(); return self._recv()

eng = Engine()

def active_asr():
    return L('有道', 'Youdao') if isinstance(eng.wh, Youdao) else 'Whisper'

def mode_summary():
    """当前是哪种模式，对速度 / 质量有什么影响（自检用）：返回 (ok|warn, 一句人话)。"""
    g, st = nvidia_gpu(), eng.wh_state
    ai = L('AI 改错用显卡', 'cleanup on the GPU') if g and LLM_GPU_LAYERS else L('AI 改错用 CPU，每句约 5~8 秒', 'cleanup on the CPU, about 5–8 s per sentence') if not g else L('AI 改错暂时用 CPU', 'cleanup on the CPU for now')
    if st == 'ok': return 'ok', L(f'{active_asr()} 识别（{g}），{ai}', f'{active_asr()} on {g}; {ai}')
    if st == 'loading': return 'ok', L('识别模型载入中…', 'Loading speech model…')
    return 'warn', eng.load_error

HIST = HERE / 'history.txt'
HIST_DAYS = ((7, ('7 天', '7 DAYS')), (30, ('30 天', '30 DAYS')), (0, ('永久', 'FOREVER')))

def save_history(raw, fixed, zh):
    if not cfg.get('hist', True): return  # 用户关了记录：什么都不写
    with open(HIST, 'a', encoding='utf-8') as f:
        rec = REC_OF.pop(raw, '')
        f.write(f'{datetime.now():%Y-%m-%d %H:%M}\n说：{raw}\n改：{fixed}\n译：{zh}\n' + (f'录：{rec}\n' if rec else '') + '\n')

STATS = HERE / 'stats.tsv'
def save_stat(job, audio, seg, rec):
    """每句一行、不含文字（记录关了也写）：延迟、超时、没出字有没有变好，harvest.py 按天汇总。秒数都从松开算起，改错秒从识别完算起。"""
    f = lambda k, a='rel': f'{lat[k] - lat[a]:.2f}' if k in lat and a in lat else ''
    row = (f'{datetime.now():%Y-%m-%d %H:%M:%S}', seg.lang if seg else job.lang, f'{len(audio) / RATE:.1f}', f('wh'), f('llm_en', 'wh'), f('paste'),
           int(job.miss), int(bool(seg and seg.failed)), int(not seg), rec or '')
    try:
        new = not STATS.exists()
        with open(STATS, 'a', encoding='utf-8') as fh:
            if new: fh.write('时间\t语言\t录音秒\t识别秒\t改错秒\t粘贴秒\t识别没出结果\t改错失败\t没出字\t录音\n')
            fh.write('\t'.join(map(str, row)) + '\n')
    except OSError as e: log('stats.tsv 写不了：', repr(e))


def set_clip(text):
    root.clipboard_clear(); root.clipboard_append(text); root.update()

# 粘贴前整份备份原剪贴板（tk 的 clipboard_get 只认文字，图片、文件会被这句覆盖找不回来）。只在界面线程调。
# 只备份 HGLOBAL 格式；GDI 句柄类（位图、调色板、图元文件、私有/GDI 对象段）跳过——复制图片的程序一般同时给 CF_DIB，系统会从它合成位图
_W = ctypes.wintypes
for _f, _a, _r in ((user32.OpenClipboard, [_W.HWND], _W.BOOL), (user32.CloseClipboard, [], _W.BOOL), (user32.EmptyClipboard, [], _W.BOOL),
                   (user32.EnumClipboardFormats, [_W.UINT], _W.UINT), (user32.GetClipboardData, [_W.UINT], _W.HANDLE),
                   (user32.SetClipboardData, [_W.UINT, _W.HANDLE], _W.HANDLE), (kernel32.GlobalSize, [_W.HGLOBAL], ctypes.c_size_t),
                   (kernel32.GlobalLock, [_W.HGLOBAL], ctypes.c_void_p), (kernel32.GlobalUnlock, [_W.HGLOBAL], _W.BOOL),
                   (kernel32.GlobalAlloc, [_W.UINT, ctypes.c_size_t], _W.HGLOBAL), (kernel32.GlobalFree, [_W.HGLOBAL], _W.HGLOBAL),
                   (user32.GetClipboardOwner, [], _W.HWND), (user32.GetClipboardSequenceNumber, [], _W.DWORD), (user32.GetWindowThreadProcessId, [_W.HWND, ctypes.POINTER(_W.DWORD)], _W.DWORD)):
    _f.argtypes, _f.restype = _a, _r

def _clip_open():
    for _ in range(10):  # 别的程序正占着剪贴板时稍等
        if user32.OpenClipboard(root.winfo_id()): return True
        time.sleep(0.02)
    return False

def clip_save():
    """返回 [(格式, 数据)]；打不开返回 None。"""
    if not _clip_open(): return None
    out, f = [], 0
    try:
        while True:
            f = user32.EnumClipboardFormats(f)
            if not f: break
            if f in (2, 3, 9, 14, 0x82, 0x83, 0x8E) or 0x200 <= f <= 0x3FF: continue
            h = user32.GetClipboardData(f)
            p = kernel32.GlobalLock(h) if h else None
            if not p: continue
            try: out.append((f, ctypes.string_at(p, kernel32.GlobalSize(h))))
            finally: kernel32.GlobalUnlock(h)
    finally: user32.CloseClipboard()
    return out

def clip_restore(saved):
    if not _clip_open(): return
    try:
        user32.EmptyClipboard()
        for f, b in saved:
            h = kernel32.GlobalAlloc(0x0002, max(1, len(b)))  # GMEM_MOVEABLE
            p = kernel32.GlobalLock(h) if h else None
            if not p: continue
            ctypes.memmove(p, b, len(b)); kernel32.GlobalUnlock(h)
            if not user32.SetClipboardData(f, h): kernel32.GlobalFree(h)
    finally: user32.CloseClipboard()

_last_paste = {'hwnd': None, 'text': '', 't': 0.0}

def paste(text):
    """借剪贴板粘贴到光标处，结束后恢复原剪贴板文字。
    英文接着上一句说（同一个窗口、2 分钟内、上一句末尾不是空白、两头都是英文）时，前面自动补一个空格。"""
    hwnd, last = user32.GetForegroundWindow(), _last_paste
    prev = last['text']
    if (hwnd == last['hwnd'] and time.time() - last['t'] < 120 and prev and text
            and prev[-1].isascii() and not prev[-1].isspace() and text[0].isascii() and not text[0].isspace()):
        text = ' ' + text
    last.update(hwnd=hwnd, text=text, t=time.time())
    ev, box = threading.Event(), {}
    def put():
        box['old'] = clip_save()
        set_clip(text); box['seq'] = user32.GetClipboardSequenceNumber(); ev.set()
    root.after(0, put)
    if not ev.wait(2):  # 界面线程卡住：这时按 Ctrl+V 粘出去的是原剪贴板 → 不粘，这句等界面缓过来放进剪贴板
        log('粘贴：界面 2 秒没响应，没按 Ctrl+V'); return notify(L('这句已复制，按 Ctrl+V 粘贴。', 'Copied. Press Ctrl+V to paste.'), 'warn', True)
    time.sleep(0.05)
    for vk, fl in ((0x11, 0), (0x56, 0), (0x56, 2), (0x11, 2)): user32.keybd_event(vk, 0, fl, 0)
    mark('paste')
    def restore():  # 等目标程序读完剪贴板再还原；放后台，不拖着浮窗出结果 / 回到 ready
        time.sleep(1.0)  # 0.5 秒时卡顿的程序（Electron、远程桌面）会粘出旧内容
        def back():  # 这期间剪贴板又被写过（用户复制了东西）就不还原，免得盖掉
            if user32.GetClipboardSequenceNumber() != box['seq']: return log('粘贴：剪贴板被改过，不还原')
            clip_restore(box['old'])
        if box.get('old'): root.after(0, back)
    threading.Thread(target=restore, daemon=True).start()


# ---- 自检 ----
CHECKS = [('识别模型', 'Speech model'), ('麦克风', 'Microphone'), ('快捷键', 'Hotkey'), ('语音识别', 'Recognition'), ('改错服务', 'Cleanup service')]

def run_checks(report, interactive):
    """report(序号, 'run'|'ok'|'fail'|'warn', 说明, 附加按钮)；返回是否全部通过。"""
    ok = True
    report(0, 'run', L('加载中…', 'Loading…')); eng.loaded.wait(180)
    if eng.wh:
        lv, msg = mode_summary(); report(0, lv, L('已加载 · ', 'Loaded · ') + msg)
    else: report(0, 'fail', eng.load_error or L('还没加载完', 'Not loaded yet')); ok = False

    secs = 3 if interactive else 1
    report(1, 'run', L('请对着麦克风说一句话（3 秒）…', 'Say something into the microphone (3 s)…') if interactive else L('录 1 秒…', 'Recording 1 s…'))
    peak, n = eng.probe_record(secs) if eng.stream else (0.0, 0)
    if n == 0: report(1, 'fail', L('麦克风打不开：在设置里换一个，或检查 Windows 设置 → 隐私和安全性 → 麦克风。', "Can't open the microphone. Pick another one in Settings, or check Windows Settings → Privacy & security → Microphone.")); ok = False
    elif peak < 0.003: report(1, 'fail', L(f'几乎没声音（{peak:.4f}）。', f'Almost no sound ({peak:.4f}). ') + L(*MIC_HINT)); ok = False
    elif peak < 0.02: report(1, 'warn', L(f'有声音但偏小（{peak:.3f}），靠近一点说。', f'Sound is quiet ({peak:.3f}). Move a bit closer.'))
    else: report(1, 'ok', L(f'有声音（{peak:.2f}）', f'Sound OK ({peak:.2f})'))

    vk = cfg['hotkey']; name = key_name(vk)
    report(2, 'run', L(f'请按一下「{name}」（8 秒内）…', f'Press {name} once (within 8 s)…') if interactive else L(f'模拟按「{name}」…', f'Simulating {name}…'))
    eng.key_paused = True
    if not interactive: threading.Timer(0.5, lambda: (user32.keybd_event(vk, 0, 0, 0), time.sleep(0.2), user32.keybd_event(vk, 0, 2, 0))).start()
    got = eng.wait_any_key(8); time.sleep(0.4); eng.key_paused = False
    if got == vk: report(2, 'ok', L(f'收到「{name}」', f'Got {name}'))
    elif got is None: report(2, 'fail', L(f'8 秒内没收到按键。如果按了「{name}」还是这样：在设置里点「录制」换一个键（比如 F8）。', f'No key within 8 s. If you did press {name}, click Record in Settings and pick another key (e.g. F8).')); ok = False
    else: report(2, 'fail', L(f'收到的是「{key_name(got)}」，不是「{name}」。', f'Got {key_name(got)}, not {name}.'), got); ok = False

    report(3, 'run', L('识别测试录音…', 'Recognizing a test recording…'))
    try:
        with wave.open(str(HERE / 'test.wav')) as w:
            a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
        t = time.time()
        with eng.switch_lock:
            raw = eng.recognize(a)
        if raw: report(3, 'ok', f'{time.time() - t:.1f} ' + L(f'秒：{raw}', f's: {raw}'))
        else: report(3, 'fail', L('没识别出文字', 'No text recognized')); ok = False
    except Exception:
        log(traceback.format_exc()); report(3, 'fail', L('识别测试录音失败，详情见 run.log。', 'Test recording failed. See run.log.')); ok = False

    report(4, 'run', L('让 Qwen 改一句话（第一次要十几秒）…', 'Asking Qwen to clean up a sentence (10+ s the first time)…'))
    st = ollama_status()
    if st == 'down': report(4, 'fail', L('改错服务没开：点设置里的「启动」，等几秒再自检。', 'The cleanup service is off. Click Start in Settings, wait a few seconds and run the self-test again.')); ok = False
    elif st == 'no_model': report(4, 'fail', L(f'改错服务里没有 {LLM_MODEL} 模型，请让 Claude 重新导入。', f'Model {LLM_MODEL} is missing from the cleanup service. Ask Claude to import it again.')); ok = False
    else:
        try:
            t = time.time(); r = llm('i has a apple yesterday', timeout=120); fixed, zh = r['fixed'], r['zh']
            report(4, 'ok', f'{time.time() - t:.1f} ' + L(f'秒：{fixed} / {zh}', f's: {fixed} / {zh}'))
        except Exception as e:
            log('自检改错失败', repr(e)); report(4, 'fail', llm_error(e)); ok = False
    return ok


# ---- 界面：软 UI（neumorphism）----
# 凸起 / 凹陷的形状用 PIL 画进一张底图（带模糊阴影），文字和图标是 Canvas 上的文字项。
# 按钮平时的样子画在底图里，按下时在原位置盖一张「凹下去」的小图。
def px(v): return round(v * S)

_fonts = {}
def fnt(size, weight='normal', family=None):
    fam = family or FONT
    if weight == 'bold' and fam == FONT and FONT_BOLD: fam = FONT_BOLD  # Noto 的 Bold 在系统里叫「Noto Sans SC」，按 bold 取
    key = (fam, -px(size), weight)
    if key not in _fonts: _fonts[key] = tkfont.Font(family=key[0], size=key[1], weight=weight)
    return _fonts[key]

_ref_fonts = {}
def ref_fnt(size):
    """按固定 200% 缩放的字体，只用来量宽度（截断结果和当前在哪块屏无关，见 App.build_words）。"""
    if size not in _ref_fonts: _ref_fonts[size] = tkfont.Font(family=FONT, size=-round(size * 2))
    return _ref_fonts[size]

def wrap(text, f, width):
    """按像素宽度折行：英文按词、中文按字。width 是物理像素。"""
    out, line = [], ''
    for tok in re.findall(r"[A-Za-z0-9'’.,!?;:()\-\"]+\s*|\s+|.", text):
        if not line or f.measure(line + tok) <= width: line += tok
        else: out.append(line.rstrip()); line = tok.lstrip()
    if line.strip(): out.append(line.rstrip())
    return out

def fit(text, f, width, n=1):
    """折行后最多 n 行，超出的用 … 截断。"""
    ls = wrap(text, f, width)
    if len(ls) > n:
        ls, last = ls[:n], ls[n - 1]
        while last and f.measure(last + '…') > width: last = last[:-1]
        ls[-1] = last.rstrip() + '…'
    return '\n'.join(ls)

def excerpt(text, word, f, width):
    """一行里放得下的、以 word 为中心的一段原话，两头截掉的用 … 标出；找不到 word 就从头截。"""
    text = ' '.join(text.split()); i = text.lower().find(word.lower())
    if i < 0: return fit(text, f, width)
    l, r = i, i + len(word)
    show = lambda l, r: ('…' if l else '') + text[l:r] + ('…' if r < len(text) else '')
    while l > 0 or r < len(text):  # 左右轮流各加一个字，放不下就停
        grew = False
        for nl, nr in ((l - 1, r), (l, r + 1)) if r - i - len(word) >= i - l else ((l, r + 1), (l - 1, r)):
            if 0 <= nl and nr <= len(text) and f.measure(show(nl, nr)) <= width: l, r, grew = nl, nr, True; break
        if not grew: break
    return show(l, r)

def _shape(size, box, r, ss=1, off=0.0):
    """圆角矩形蒙版（ss 倍超采样再按块缩小 = 抗锯齿，比 LANCZOS 快）。"""
    m = Image.new('L', (size[0] * ss, size[1] * ss), 0)
    x0, y0, x1, y1 = (v + off for v in box)
    ImageDraw.Draw(m).rounded_rectangle((x0 * ss, y0 * ss, x1 * ss - 1, y1 * ss - 1), r * ss, fill=255)
    return m if ss == 1 else m.reduce(ss)

def _blur(m, rad):
    """大半径模糊先缩小再放大：快好几倍，阴影本来就是糊的，看不出差别。"""
    f = 4 if rad >= 16 else 2 if rad >= 6 else 1
    if f == 1: return m.filter(ImageFilter.GaussianBlur(rad))
    return m.reduce(f).filter(ImageFilter.GaussianBlur(rad / f)).resize(m.size, Image.BILINEAR)

_sprites = {}
def _sprite(kind, w, h, r, d, fill):
    """凸起 / 凹陷形状连阴影画成一张 RGBA 小图，按尺寸缓存：同样大小的按钮、卡片只画一次，之后直接贴。"""
    key = (kind, round(w * S), round(h * S), r, d, fill, S)
    if key not in _sprites:
        W, H = key[1], key[2]; R, D = min(r, w / 2, h / 2) * S, d * S
        p = math.ceil(D * 3) + 2; size = (W + 2 * p, H + 2 * p); box = (p, p, p + W, p + H)
        if kind == 'raised':  # 左上白光、右下灰影
            sp = Image.new('RGBA', size, (0, 0, 0, 0))
            for off, col in ((D, DARK), (-D, LIGHT)):
                layer = Image.new('RGBA', size, col); layer.putalpha(_blur(_shape(size, box, R, 1, off), D * 1.1)); sp.alpha_composite(layer)
            layer = Image.new('RGBA', size, fill); layer.putalpha(_shape(size, box, R, 4)); sp.alpha_composite(layer)
        else:  # 凹陷：内侧左上灰影、右下白光
            base = Image.new('RGB', size, fill)
            for off, col in ((-D * 0.7, LIGHT), (D, DARK)):
                base.paste(col, (0, 0, *size), _blur(ImageChops.invert(_shape(size, box, R, 1, off)), D))
            sp = base.convert('RGBA'); sp.putalpha(_shape(size, box, R, 4))
        _sprites[key] = (sp, p)
    return _sprites[key]

def _stamp(img, kind, x, y, w, h, r, d, fill):
    sp, p = _sprite(kind, w, h, r, d, fill)
    ox, oy = round(x * S) - p, round(y * S) - p
    patch = img.crop((ox, oy, ox + sp.width, oy + sp.height)).convert('RGBA'); patch.alpha_composite(sp)
    img.paste(patch if img.mode == 'RGBA' else patch.convert(img.mode), (ox, oy))

def raised(img, x, y, w, h, r, d=8, fill=None): _stamp(img, 'raised', x, y, w, h, r, d, fill or CARD)  # 默认值不能直接写颜色：换主题后颜色名指向新值
def inset(img, x, y, w, h, r, d=5, fill=None): _stamp(img, 'inset', x, y, w, h, r, d, fill or INSET)

def ring(img, cx, cy, rad, color, width=1.1, fill=None):
    """抗锯齿的描边小圆（右上角的状态章）。"""
    ss, X0, Y0 = 4, math.floor((cx - rad - 2) * S), math.floor((cy - rad - 2) * S)
    n = math.ceil((cx + rad + 2) * S) - X0
    m = Image.new('L', (n * ss, n * ss), 0); dr = ImageDraw.Draw(m)
    box = [((cx - rad) * S - X0) * ss, ((cy - rad) * S - Y0) * ss, ((cx + rad) * S - X0) * ss, ((cy + rad) * S - Y0) * ss]
    if fill: dr.ellipse(box, fill=255); img.paste(fill, (X0, Y0, X0 + n, Y0 + n), m.resize((n, n), Image.LANCZOS)); m.paste(0, (0, 0, n * ss, n * ss))
    dr.ellipse(box, outline=255, width=round(width * S * ss))
    img.paste(color, (X0, Y0, X0 + n, Y0 + n), m.resize((n, n), Image.LANCZOS))


class Neu:
    """一块画布：底图 + 文字 + 按钮。build 时先画形状、加文字和按钮，最后 commit。"""
    def __init__(self, master, w, h, view=None):
        self.w, self.h = w, h
        self.c = tk.Canvas(master, width=px(w), height=px(view or h), bg=BG, highlightthickness=0, bd=0)
        self.c.bind('<ButtonPress-1>', self._press); self.c.bind('<ButtonRelease-1>', self._release); self.c.bind('<Motion>', self._motion)
        self.c.bind('<B1-Motion>', self._drag); self.drag = None
        self.btns, self.active = [], None
        self.reset(h)

    def reset(self, h=None):
        if h: self.h = h
        self.c.delete('all'); self.btns.clear(); self.active, self.ready = None, False
        self.img = Image.new('RGB', (px(self.w), px(self.h)), BG)

    def raised(self, *a, **k): raised(self.img, *a, **k)
    def inset(self, *a, **k): inset(self.img, *a, **k)

    def text(self, x, y, text, size=13, color=None, weight='normal', family=None, anchor='nw', width=None, lines=None):
        f, color = fnt(size, weight, family), color or TEXT
        if width and lines: text, width = fit(text, f, px(width), lines), None
        return self.c.create_text(px(x), px(y), text=text, fill=color, font=f, anchor=anchor, tags='txt', **({'width': px(width)} if width else {}))

    def button(self, *a, **k):
        b = Btn(self, *a, **k); self.btns.append(b)
        if self.ready: b.make(); self.c.tag_raise('txt')
        return b

    def remove(self, b):
        if b in self.btns: self.btns.remove(b); b.destroy()

    def commit(self):
        self.photo = ImageTk.PhotoImage(self.img)
        self.bg = self.c.create_image(0, 0, anchor='nw', image=self.photo); self.c.tag_lower(self.bg)
        self.ready = True
        for b in self.btns: b.make()
        self.c.tag_raise('txt')

    def _hit(self, e):
        x, y = self.c.canvasx(e.x) / S, self.c.canvasy(e.y) / S
        return next((b for b in reversed(self.btns) if b.visible and b.contains(x, y)), None)

    def _press(self, e):
        b = self.active = self._hit(e); top = self.c.winfo_toplevel()
        if b:
            b.set_down(True)
            if b.hold: b.hold[0]()
        elif hasattr(top, 'chrome'):
            self.drag = (e.x_root - top.winfo_x(), e.y_root - top.winfo_y())
            if getattr(top, 'on_press', None): top.on_press()  # 主窗口：后台先备好跨屏替身（App.on_press）

    def _drag(self, e):
        if self.active and hasattr(self.active, 'motion'): return self.active.motion(e)
        if self.drag:
            top = self.c.winfo_toplevel(); top.geometry(f'+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}'); top.chrome.sync()
            if getattr(top, 'on_drag', None): top.on_drag(e.x_root, e.y_root)  # 主窗口：跨屏替身跟着走（App.on_drag）

    def _release(self, e):
        b, d, self.active, self.drag = self.active, self.drag, None, None
        if d and getattr(self.c.winfo_toplevel(), 'on_drop', None): self.c.winfo_toplevel().on_drop()  # 主窗口：松手后按落点那块屏重建（App.on_drop）
        if not b: return
        b.set_down(False)
        if b.hold: b.hold[1]()
        elif b.cmd and self._hit(e) is b: b.cmd()

    def _motion(self, e): self.c.configure(cursor='hand2' if self._hit(e) else '')


class CardBtn:
    """整张卡片当一个按钮（主页常用词卡片）：按下时把画布底图换成卡片凹下去的那张，里面的按钮在那张图里照样凸着。
    不用 Btn：Btn 按下是贴一块图盖住，会把卡片里画在底图上的按钮也盖掉。放在 btns 最前面，里面的按钮先被点到。"""
    hold, visible = None, True
    def __init__(self, n, box, down, cmd): self.n, self.box, self.cmd, self.ph = n, box, cmd, (n.photo, ImageTk.PhotoImage(down))
    def make(self): pass
    def contains(self, x, y): bx, by, w, h = self.box; return bx <= x <= bx + w and by <= y <= by + h
    def set_down(self, v): self.n.c.itemconfigure(self.n.bg, image=self.ph[v])


def ink_up(text, size):
    """思源黑体里汉字、大写字母、数字的墨迹比行框中心低（150% 下实测：12 号 +1~1.5px，11 号 0~1px），竖直居中时往上挪这么多（逻辑像素）。
    带小写的（Run self-test）不挪。按钮里的字、和按钮同一行的标签都用它。"""
    return 0 if not text or any(ch.islower() for ch in text) else 0.7 if size >= 12 else 0.35

class Btn:
    """软 UI 按钮。kind：raised 凸起 / inset 凹槽（底栏「设置」）/ ring 描边小圆章。
    on=True 是选中（画成凹下去）。live=True 的按钮整张是贴图，可以隐藏、换颜色。"""
    def __init__(self, n, x, y, w, h, r=None, cmd=None, text='', icon='', size=13, d=None, color=None, kind='raised',
                 on=False, live=False, hold=None, weight='normal', family=None, align='center'):
        self.n, self.box, self.r = n, (x, y, w, h), min(w, h) / 2 if r is None else r
        self.cmd, self.hold, self.text, self.icon, self.size, self.color = cmd, hold, text, icon, size, color or TEXT
        self.d = ELEV if d is None else d  # 默认和主页一样高
        self.kind, self.on, self.live, self.weight, self.family, self.align = kind, on, live or n.ready, weight, family, align
        self.visible, self.down, self.tile, self.lab = True, False, None, []
        if not self.live: self.draw(n.img, x, y, False)

    def draw(self, img, x, y, pressed):
        w, h = self.box[2:]
        if self.kind == 'ring':
            ring(img, x + w / 2, y + h / 2, w / 2 - 1, self.color, fill=PRESSED if pressed else None)
        elif self.kind == 'inset' or self.on or pressed:
            inset(img, x, y, w, h, self.r, self.d * INSET_K)  # 凹下去的深度 = 凸起的 INSET_K 倍（同样的深度，凹的比凸的看着更重）
        else:
            raised(img, x, y, w, h, self.r, self.d, FACE)

    def make(self):
        x, y, w, h = self.box
        pad = 1.5 if not self.live or self.kind == 'ring' else self.d * 3 + 3
        X0, Y0 = math.floor((x - pad) * S), math.floor((y - pad) * S)
        self.base = self.n.img.crop((X0, Y0, math.ceil((x + w + pad) * S), math.ceil((y + h + pad) * S)))
        self.lx, self.ly = x - X0 / S, y - Y0 / S
        self.tile = self.n.c.create_image(X0, Y0, anchor='nw')
        self.render(); self.layout()

    def render(self):
        self.ph = []
        for pressed in (False, True):
            if not self.live and not pressed: self.ph.append(None); continue
            im = self.base.copy(); self.draw(im, self.lx, self.ly, pressed); self.ph.append(ImageTk.PhotoImage(im))
        self.sync()

    def layout(self):
        c = self.n.c
        for it in self.lab: c.delete(it)
        x, y, w, h = self.box; cy = px(y + h / 2)
        up = ink_up(self.text, self.size)
        ty = (y + h / 2 - up) * S if up else cy  # 按小数算，别先取整
        fi, ft = fnt(self.size + 1, family=ICON), fnt(self.size, self.weight, self.family)
        if self.align == 'left':
            self.lab = [c.create_text(px(x + 18), ty, text=fit(self.text, ft, px(w - 60)), font=ft, fill=self.color, anchor='w', tags='txt')]
            if self.icon: self.lab.append(c.create_text(px(x + w - 32), cy, text=self.icon, font=fi, fill=self.color, anchor='center', tags='txt'))
        else:
            wi, wt = fi.measure(self.icon) if self.icon else 0, ft.measure(self.text) if self.text else 0
            gap = px(8) if self.icon and self.text else 0; left = px(x + w / 2) - (wi + gap + wt) / 2
            self.lab = []
            nx, ny = ICON_NUDGE.get(self.icon, (0, 0))
            if self.icon: self.lab.append(c.create_text(left + wi / 2 + px(nx), cy + px(ny), text=self.icon, font=fi, fill=self.color, anchor='center', tags='txt'))
            if self.text: self.lab.append(c.create_text(left + wi + gap + wt / 2, ty, text=self.text, font=ft, fill=self.color, anchor='center', tags='txt'))
        self.sync()

    def sync(self):
        if self.tile is None: return
        ph = self.ph[1] if self.down else self.ph[0]
        self.n.c.itemconfigure(self.tile, image=ph or '', state='normal' if self.visible and ph else 'hidden')
        for it in self.lab: self.n.c.itemconfigure(it, state='normal' if self.visible else 'hidden')

    def contains(self, px_, py_):
        x, y, w, h = self.box
        if self.kind == 'ring' or self.r >= min(w, h) / 2 - 0.5 and w == h:
            return (px_ - x - w / 2) ** 2 + (py_ - y - h / 2) ** 2 <= (w / 2) ** 2
        return x <= px_ <= x + w and y <= py_ <= y + h

    def set_down(self, v): self.down = v; self.sync()
    def show(self, v): self.visible = v; self.sync()
    def set(self, text=None, icon=None, color=None):
        if text is not None: self.text = text
        if icon is not None: self.icon = icon
        if color is not None and color != self.color:
            self.color = color
            if self.kind == 'ring' and self.tile is not None: self.render()
        if self.tile is not None: self.layout()

    def destroy(self):
        for it in [self.tile, *self.lab]:
            if it is not None: self.n.c.delete(it)


CHROMES = []

class Chrome:
    """无边框圆角窗口：Tk 窗口本身裁成圆角（SetWindowRgn，边缘有锯齿、往里缩 1 像素），
    后面垫一张跟着走的分层窗口画抗锯齿的圆角边和柔和阴影。阴影窗口当它的「主人」，系统会让阴影一直紧贴在它下面。
    拖窗口里任何空白处都能移动（见 Neu._press）。"""
    M = 30  # 阴影留边（逻辑像素）

    def __init__(self, win, owner=None, taskbar=False, R=48):
        self.R = R  # 圆角半径：= 里面卡片的圆角 + 卡片离窗口边的距离，内外两圈同心
        self.win = win; win.overrideredirect(True); win.update_idletasks()
        self.hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        sh = tk.Toplevel(win); sh.title('Quill shadow'); sh.overrideredirect(True); sh.geometry('1x1+-300+-300'); sh.update()
        self.shwnd = user32.GetParent(sh.winfo_id()) or sh.winfo_id()
        ex = user32.GetWindowLongW(self.shwnd, -20) | 0x08000000 | 0x80 | 0x20  # 不抢焦点 / 不进任务栏 / 鼠标穿透
        user32.ShowWindow(self.shwnd, 0)
        user32.SetWindowLongW(self.shwnd, -20, ex & ~0x80000); user32.SetWindowLongW(self.shwnd, -20, ex | 0x80000)
        if owner: user32.SetWindowLongPtrW(self.shwnd, -8, owner)
        user32.SetWindowLongPtrW(self.hwnd, -8, self.shwnd)
        if taskbar:
            user32.SetWindowLongW(self.hwnd, -20, (user32.GetWindowLongW(self.hwnd, -20) & ~0x80) | 0x40000)  # 任务栏里要有按钮
        self.geo, self.shown, self.taskbar = None, False, taskbar
        win.chrome = self; CHROMES.append(self)

    def sync(self):
        """跟着窗口挪阴影；最小化 / 隐藏时把阴影也藏起来。尺寸变了就重新裁圆角、重画阴影。"""
        h = self.hwnd
        if not user32.IsWindowVisible(h) or user32.IsIconic(h):
            if self.shown: user32.ShowWindow(self.shwnd, 0); self.shown = False
            return
        if getattr(self, 'hidden', False):  # 拖动跨屏时主窗口由 Proxy 替身顶着，阴影也藏
            if self.shown: user32.ShowWindow(self.shwnd, 0); self.shown = False
            return
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(h, ctypes.byref(r)); x, y, w, hh = r.left, r.top, r.right - r.left, r.bottom - r.top
        M = px(self.M)
        if self.geo is None or self.geo[2:] != (w, hh):
            self.clip(); ulw(self.shwnd, self.frame_img(w, hh, S), x - M, y - M)
        elif self.geo[:2] != (x, y):
            user32.SetWindowPos(self.shwnd, None, x - M, y - M, 0, 0, 0x15)
        self.geo = (x, y, w, hh)
        if not self.shown: user32.ShowWindow(self.shwnd, 8); self.shown = True
        if self.taskbar: set_win_icon(h)

    def clip(self):
        """按窗口现在的大小、缩放裁圆角（同样的就不重设，重设会重画一遍）。"""
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(self.hwnd, ctypes.byref(r)); w, hh = r.right - r.left, r.bottom - r.top; R = px(self.R)
        if getattr(self, 'rgn', None) == (w, hh, R): return
        self.rgn = (w, hh, R); user32.SetWindowRgn(self.hwnd, gdi32.CreateRoundRectRgn(1, 1, w - 1, hh - 1, 2 * R - 2, 2 * R - 2), True)

    _frames = {}
    def frame_img(self, w, hh, s):
        """w × hh 的窗口按缩放 s 画的阴影 + 圆角底（四周留 M 给阴影）。按尺寸 / 缩放 / 主题缓存（大图模糊要上百毫秒，拖动跨屏时现画会卡，App.prewarm 先画好）。"""
        key = (w, hh, round(s, 2), THEME, self.R)
        if key not in Chrome._frames:
            if len(Chrome._frames) > 12: Chrome._frames.clear()
            Chrome._frames[key] = self._frame_img(w, hh, s)
        return Chrome._frames[key].copy()

    def _frame_img(self, w, hh, s):
        p = lambda v: round(v * s); M, R = p(self.M), p(self.R)
        size, box = (w + 2 * M, hh + 2 * M), (M, M, M + w, M + hh)
        img = Image.new('RGBA', size, (0, 0, 0, 0)); sm = Image.new('L', size, 0)
        ImageDraw.Draw(sm).rounded_rectangle((M + p(6), M + p(12), M + w - p(6), M + hh + p(4)), R, fill=110)
        shadow = Image.new('RGBA', size, SHADOW + (0,)); shadow.putalpha(_blur(sm, p(14))); img.alpha_composite(shadow)
        bg = Image.new('RGBA', size, BG); bg.putalpha(_shape(size, box, R, 2))
        img.alpha_composite(bg)  # 不能用 paste(mask)：它把底色和阴影层的深色 RGB 直接按 mask 混，圆角边缘会出一圈深灰（阴影全透明处也会）
        return img

def sync_chromes():
    for c in CHROMES[:]:
        try:
            if c.win.winfo_exists(): c.sync(); continue
        except tk.TclError: pass
        CHROMES.remove(c)

_icons = {}
def set_win_icon(hwnd):
    """任务栏 / Alt+Tab 里的图标，跟着主题换（深色用 icon_dial_dark.ico，tools\\make_dial_icon.py 生成）。Tk 显示窗口时会把它换回自己的羽毛，
    所以 sync 里发现被换了就再设一次；窗口类的默认图标也换成我们的，Tk 退回默认时也是它。"""
    if THEME not in _icons:
        f = HERE / ('icon_dial_dark.ico' if THEME == 'dark' else 'icon_dial.ico')
        if not f.exists(): f = HERE / 'icon_dial.ico'
        _icons[THEME] = [user32.LoadImageW(None, str(f), 1, user32.GetSystemMetrics(m), user32.GetSystemMetrics(m), 0x10) for m in (11, 49)]  # 大 SM_CXICON / 小 SM_CXSMICON；IMAGE_ICON, LR_LOADFROMFILE
    big, small = _icons[THEME]
    if not big or user32.SendMessageW(hwnd, 0x7F, 1, 0) == big: return  # WM_GETICON：已经是我们的
    user32.SendMessageW(hwnd, 0x80, 1, big); user32.SendMessageW(hwnd, 0x80, 0, small)  # WM_SETICON 大 / 小
    user32.SetClassLongPtrW(hwnd, -14, big); user32.SetClassLongPtrW(hwnd, -34, small)  # GCLP_HICON / GCLP_HICONSM

def sub_window(app, title, w):
    """设置 / 自检 / 记录 / 常用词：无边框圆角窗口，先藏着，由 App._open 摆好位置再显示。"""
    t = tk.Toplevel(app.root); t.withdraw(); t.title(title); t.configure(bg=BG)
    Chrome(t, owner=app.chrome.hwnd, R=48); t.chrome.side = True  # 子窗口卡片 r28 离边 20
    return t

def place_side(app, t, w):
    """新开的子窗口放在最左边，和开着的子窗口、主窗口排成一排（从左到右按现在的位置，间隔 20，顶边对齐主窗口）。
    左边放不下就整排挪到屏幕正中；还放不下就缩小间隔。四个窗口（主页 / 设置 / 记录 / 常用词）都开着也不重叠。"""
    side = sorted((c.win for c in CHROMES if getattr(c, 'side', False) and c.win is not t and c.win.winfo_exists() and c.win.winfo_viewable()),
                  key=lambda v: v.winfo_x())
    row = [(t, px(w))] + [(v, v.winfo_width()) for v in side] + [(app.root, app.root.winfo_width())]
    wa = monitor_of(app.chrome.hwnd)[0]  # 主窗口那块屏
    total, gap, k = sum(ww for _, ww in row), px(20), len(row) - 1
    right = app.root.winfo_x() + app.root.winfo_width()
    if right - total - gap * k < wa.left:
        gap = max(0, min(gap, (wa.right - wa.left - total) // max(1, k)))
        right = min(wa.right, (wa.left + wa.right + total + gap * k) // 2)  # 实在放不下也别把主窗口推到别的屏上（会换缩放、整个重建）
    x, y, moves = right, app.root.winfo_y(), []
    for v, ww in reversed(row):
        x -= ww
        if v is t: t.geometry(f'+{x}+{y}')
        elif v.winfo_x() != x: moves.append((v, x, v.winfo_y()))
        x -= gap
    move_together(moves)

def move_together(moves):
    """几个窗口连阴影一次挪好（DeferWindowPos，系统一起合成）。一个个 geometry() 会闪：Tk 等空闲才真挪，
    阴影紧跟着 sync 时窗口还在原地，下一帧才追上，几个窗口先后跳一下。"""
    if not moves: return
    d = user32.BeginDeferWindowPos(2 * len(moves))
    for v, x, y in moves:
        c = v.chrome; M = px(c.M)
        d = user32.DeferWindowPos(d, c.hwnd, None, x, y, 0, 0, 0x15)  # NOSIZE | NOZORDER | NOACTIVATE
        if c.shown: d = user32.DeferWindowPos(d, c.shwnd, None, x - M, y - M, 0, 0, 0x15)
    user32.EndDeferWindowPos(d)
    for v, x, y in moves:
        v.geometry(f'+{x}+{y}')  # Tk 记的位置也改过来（已经在那儿了，不会再挪），不然它以后重排时会挪回去
        if v.chrome.geo: v.chrome.geo = (x, y) + v.chrome.geo[2:]

BAR_BASE = (0.34, 0.68, 1.0, 0.55, 0.84, 0.40)  # 苹果 SpeechAnalyzer 图标那种 6 根圆头声波条，平时的高矮

def bar_heights(state, lv, t, sm):
    """每根条现在的高度（0~1，已平滑）：rec 随音量跳，busy 波浪流过，loading 慢慢起伏，ready 轻轻呼吸。"""
    for i, b in enumerate(BAR_BASE):
        if state == 'rec': g = 0.16 + min(1.0, lv * 1.7) * b * (0.72 + 0.28 * math.sin(t * 9 + i * 1.3))
        elif state == 'busy': g = 0.22 + 0.62 * max(0.0, math.sin(t * 5.5 - i * 0.75))
        elif state == 'loading': g = 0.2 + 0.25 * max(0.0, math.sin(t * 3 - i * 0.7))
        elif state == 'error': g = b * 0.55
        else: g = b * (0.9 + 0.1 * math.sin(t * 1.5 + i * 0.9))
        sm[i] += (g - sm[i]) * (0.45 if g > sm[i] else 0.22)
    return [max(0.12, min(1.0, v)) for v in sm]

_grads = {}
def _grad(size, y0, y1, top, bot):
    """竖向渐变（上 top 下 bot），按尺寸缓存。"""
    key = (size, round(y0), round(y1), top, bot)
    if key not in _grads:
        ys = np.clip((np.arange(size[1]) - y0) / max(1.0, y1 - y0), 0, 1) * 255
        m = Image.fromarray(ys.astype(np.uint8)[:, None]).resize(size, Image.NEAREST)
        _grads[key] = Image.composite(Image.new('RGBA', size, bot), Image.new('RGBA', size, top), m)
    return _grads[key]

def paint_bars(img, cx, cy, height, state, lv, t, sm, cols=None):
    """在 RGBA 图上画 6 根渐变声波条（主页圆盘和浮窗共用），坐标、高度都是像素。颜色是主题的 BARS（浅色上深灰下黑，深色反过来）；
    浮窗按玻璃深浅自己传 cols。"""
    n = len(BAR_BASE); bw = height * 0.13; gap = bw * 0.78; x0 = cx - (n * bw + (n - 1) * gap) / 2
    m = Image.new('L', img.size, 0); d = ImageDraw.Draw(m)
    for i, h in enumerate(bar_heights(state, lv, t, sm)):
        hh = max(bw, h * height) / 2; x = x0 + i * (bw + gap)
        d.rounded_rectangle((x, cy - hh, x + bw, cy + hh), bw / 2, fill=255)
    img.paste(_grad(img.size, cy - height / 2, cy + height / 2, *(BAR_ERR if state == 'error' else cols or BARS)), (0, 0), m)



# ---- 底部浮窗：分层窗口（UpdateLayeredWindow），整张图自己用 PIL 画，阴影是真半透明 ----
gdi32 = ctypes.windll.gdi32
_vp, _u32 = ctypes.c_void_p, ctypes.c_uint32
for _fn, _res, _args in ((gdi32.CreateCompatibleDC, _vp, [_vp]), (gdi32.CreateDIBSection, _vp, [_vp, _vp, _u32, ctypes.POINTER(_vp), _vp, _u32]),
                         (gdi32.SelectObject, _vp, [_vp, _vp]), (gdi32.DeleteObject, ctypes.c_int, [_vp]), (gdi32.DeleteDC, ctypes.c_int, [_vp]),
                         (gdi32.CreateRoundRectRgn, _vp, [ctypes.c_int] * 6), (user32.SetWindowRgn, ctypes.c_int, [_vp, _vp, ctypes.c_int]),
                         (user32.SetWindowLongPtrW, _vp, [_vp, ctypes.c_int, _vp]),
                         (user32.LoadImageW, _vp, [_vp, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]),
                         (user32.SendMessageW, _vp, [_vp, ctypes.c_uint, _vp, _vp]), (user32.SetClassLongPtrW, _vp, [_vp, ctypes.c_int, _vp]),
                         (user32.SetWindowPos, ctypes.c_int, [_vp, _vp] + [ctypes.c_int] * 4 + [_u32]),  # HWND_TOPMOST=-1 要按指针传，按 int 传在 64 位上会坏
                         (user32.GetDC, _vp, [_vp]), (user32.ReleaseDC, ctypes.c_int, [_vp, _vp]),
                         (user32.BeginDeferWindowPos, _vp, [ctypes.c_int]), (user32.DeferWindowPos, _vp, [_vp, _vp, _vp] + [ctypes.c_int] * 4 + [_u32]),
                         (user32.EndDeferWindowPos, ctypes.c_int, [_vp]),
                         (user32.UpdateLayeredWindow, ctypes.c_int, [_vp, _vp, _vp, _vp, _vp, _vp, _u32, _vp, _u32])):
    _fn.restype, _fn.argtypes = _res, _args

class _BLEND(ctypes.Structure): _fields_ = [(n, ctypes.c_ubyte) for n in ('op', 'flags', 'alpha', 'fmt')]
class _BMIH(ctypes.Structure):
    _fields_ = [('size', _u32), ('w', ctypes.c_int32), ('h', ctypes.c_int32), ('planes', ctypes.c_uint16), ('bits', ctypes.c_uint16),
                ('comp', _u32), ('isize', _u32), ('xp', ctypes.c_int32), ('yp', ctypes.c_int32), ('cu', _u32), ('ci', _u32)]

def ulw(hwnd, img, x, y):
    """把 RGBA 图整张贴成分层窗口的样子（每个像素带透明度）。"""
    w, h = img.size; r, g, b, a = img.split()
    ulw_bytes(hwnd, Image.merge('RGBA', [ImageChops.multiply(c, a) for c in (r, g, b)] + [a]).tobytes('raw', 'BGRA'), w, h, x, y)  # 要预乘透明度

def ulw_bytes(hwnd, data, w, h, x, y):
    """同 ulw，data 是已经预乘好透明度的 BGRA（换主题的 Wipe 每帧自己用 numpy 算）。"""
    sdc = user32.GetDC(None); mdc = gdi32.CreateCompatibleDC(sdc); bits = _vp()
    bi = _BMIH(ctypes.sizeof(_BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bmp = gdi32.CreateDIBSection(mdc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
    ctypes.memmove(bits, data, len(data)); old = gdi32.SelectObject(mdc, bmp)
    pt, sz, src = ctypes.wintypes.POINT(x, y), ctypes.wintypes.SIZE(w, h), ctypes.wintypes.POINT(0, 0)
    if not user32.UpdateLayeredWindow(hwnd, sdc, ctypes.byref(pt), ctypes.byref(sz), mdc, ctypes.byref(src), 0, ctypes.byref(_BLEND(0, 0, 255, 1)), 2) and not ulw.warned:
        ulw.warned = True; log('浮窗画不出来：UpdateLayeredWindow 错误', ctypes.windll.kernel32.GetLastError())
    gdi32.SelectObject(mdc, old); gdi32.DeleteObject(bmp); gdi32.DeleteDC(mdc); user32.ReleaseDC(None, sdc)

ulw.warned = False

for _fn, _res, _args in ((gdi32.CreateCompatibleBitmap, _vp, [_vp, ctypes.c_int, ctypes.c_int]), (gdi32.SetStretchBltMode, ctypes.c_int, [_vp, ctypes.c_int]),
                         (gdi32.StretchBlt, ctypes.c_int, [_vp] + [ctypes.c_int] * 4 + [_vp] + [ctypes.c_int] * 4 + [_u32]),
                         (gdi32.GetDIBits, ctypes.c_int, [_vp, _vp, _u32, _u32, _vp, _vp, _u32])):
    _fn.restype, _fn.argtypes = _res, _args

def grab_small(box, k=6, rop=0x00CC0020):
    """把屏幕上 box（物理像素，副屏的负坐标也行）直接缩小 k 倍截下来。比 ImageGrab 快 8 倍：
    ImageGrab 不管 box 多小都要先截整个桌面（两块屏约 100ms），这里只拷要的那块（约 13ms）。"""
    x0, y0, x1, y1 = box; w, h = x1 - x0, y1 - y0; sw, sh = max(1, w // k), max(1, h // k)
    sdc = user32.GetDC(None); mdc = gdi32.CreateCompatibleDC(sdc); bmp = gdi32.CreateCompatibleBitmap(sdc, sw, sh); old = gdi32.SelectObject(mdc, bmp)
    gdi32.SetStretchBltMode(mdc, 4)  # HALFTONE：缩小时取平均，不是丢像素
    gdi32.StretchBlt(mdc, 0, 0, sw, sh, sdc, x0, y0, w, h, rop)
    bi = _BMIH(ctypes.sizeof(_BMIH), sw, -sh, 1, 32, 0, 0, 0, 0, 0, 0); buf = ctypes.create_string_buffer(sw * sh * 4)
    gdi32.GetDIBits(mdc, bmp, 0, sh, buf, ctypes.byref(bi), 0)
    gdi32.SelectObject(mdc, old); gdi32.DeleteObject(bmp); gdi32.DeleteDC(mdc); user32.ReleaseDC(None, sdc)
    return Image.frombuffer('RGBA', (sw, sh), buf, 'raw', 'BGRA', 0, 1).convert('RGB')

_gdi = ctypes.WinDLL('gdi32')  # 另一份：设 argtypes 不影响别处用 gdi32 的调用
_gdi.CreateCompatibleDC.argtypes, _gdi.CreateCompatibleDC.restype = [ctypes.wintypes.HDC], ctypes.wintypes.HDC
_gdi.CreateCompatibleBitmap.argtypes, _gdi.CreateCompatibleBitmap.restype = [ctypes.wintypes.HDC, ctypes.c_int, ctypes.c_int], ctypes.wintypes.HBITMAP
_gdi.SelectObject.argtypes, _gdi.SelectObject.restype = [ctypes.wintypes.HDC, ctypes.wintypes.HGDIOBJ], ctypes.wintypes.HGDIOBJ
_gdi.GetDIBits.argtypes = [ctypes.wintypes.HDC, ctypes.wintypes.HBITMAP, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
_gdi.DeleteObject.argtypes, _gdi.DeleteDC.argtypes = [ctypes.wintypes.HGDIOBJ], [ctypes.wintypes.HDC]
_u32 = ctypes.WinDLL('user32')
_u32.GetDC.argtypes, _u32.GetDC.restype = [ctypes.wintypes.HWND], ctypes.wintypes.HDC
_u32.ReleaseDC.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC]
_u32.PrintWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.HDC, ctypes.c_uint]

def print_window(hwnd):
    """窗口自己的画面（PW_RENDERFULLCONTENT，从 DWM 取：被挡着、正在挪也对，和截屏逐像素一样，约 30ms）。后台线程可用。"""
    r = ctypes.wintypes.RECT(); user32.GetWindowRect(hwnd, ctypes.byref(r)); w, h = r.right - r.left, r.bottom - r.top
    sdc = _u32.GetDC(None); mdc = _gdi.CreateCompatibleDC(sdc); bmp = _gdi.CreateCompatibleBitmap(sdc, w, h); old = _gdi.SelectObject(mdc, bmp)
    ok = _u32.PrintWindow(hwnd, mdc, 2); buf = ctypes.create_string_buffer(w * h * 4)
    if ok: _gdi.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(_BMIH(ctypes.sizeof(_BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)), 0)
    _gdi.SelectObject(mdc, old); _gdi.DeleteObject(bmp); _gdi.DeleteDC(mdc); _u32.ReleaseDC(None, sdc)
    return Image.frombuffer('RGBA', (w, h), buf, 'raw', 'BGRA', 0, 1).convert('RGB') if ok else None

_pfonts = {}
def pfont(size, kind='r'):
    """PIL 用的字体：r 正文 / b 粗一点 / i 图标（项目里的 Noto Sans SC，没有就用系统雅黑）。"""
    key = (px(size), kind)
    if key not in _pfonts:
        fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
        own = HERE / 'fonts'
        path = {'r': own / 'NotoSansSC-Medium.otf' if (own / 'NotoSansSC-Medium.otf').exists() else fonts / 'msyh.ttc',
                'b': own / 'NotoSansSC-Bold.otf' if (own / 'NotoSansSC-Bold.otf').exists() else fonts / 'msyhbd.ttc', 'i': fonts / ('SegoeIcons.ttf' if (fonts / 'SegoeIcons.ttf').exists() else 'segmdl2.ttf')}[kind]
        try: _pfonts[key] = ImageFont.truetype(str(path), key[0])
        except Exception: _pfonts[key] = ImageFont.truetype(str(fonts / 'msyh.ttc'), key[0])
    return _pfonts[key]

def changed_words(raw, fixed, ink):
    """改后的句子按词切开，标出改过 / 新加的词（忽略大小写和标点的差别）。ink：字的颜色。"""
    norm = lambda w: re.sub(r"[^\w']", '', w.lower())
    a, b = raw.split(), fixed.split(); marks = [False] * len(b)
    if CJK.search(raw): return [(w + ' ', ink, False) for w in b]  # 说的是中文：英文是翻出来的，没有「改了哪几个词」
    for op, _, _, j1, j2 in difflib.SequenceMatcher(None, [norm(w) for w in a], [norm(w) for w in b], autojunk=False).get_opcodes():
        if op in ('replace', 'insert'): marks[j1:j2] = [True] * (j2 - j1)
    return [(w + ' ', ink, m) for w, m in zip(b, marks)]

def flow(runs, f, width, max_lines, keep='first'):
    """把 (文字, 颜色, 是否标记) 片段按像素宽度折行，返回每行的 [(x, 片段, 颜色, 标记)]。keep='last' 只留最后几行（实时文字）。"""
    lines, cur, x = [], [], 0.0
    for text, color, mark in runs:
        for tok in re.findall(r"[A-Za-z0-9'’.,!?;:()\-\"]+\s*|\s+|.", text):
            if cur and x + f.getlength(tok.rstrip()) > width:
                lines.append(cur); cur, x, tok = [], 0.0, tok.lstrip()
                if not tok: continue
            cur.append((x, tok, color, mark)); x += f.getlength(tok)
    if cur: lines.append(cur)
    if len(lines) > max_lines:
        if keep == 'last': return lines[-max_lines:]
        lines = lines[:max_lines]; last = lines[-1]
        while len(last) > 1 and last[-1][0] + f.getlength(last[-1][1].rstrip() + '…') > width: last.pop()
        x0, t, c, m = last[-1]; last[-1] = (x0, t.rstrip() + '…', c, m)
    return lines

def draw_lines(d, lines, f, x, y, lh, mark_fill):
    asc, desc = f.getmetrics(); dy = (lh - asc - desc) / 2
    for ln in lines:
        for x0, tok, color, mark in ln:
            if mark and tok.strip():
                d.rounded_rectangle((x + x0 - px(3), y + px(2), x + x0 + f.getlength(tok.rstrip()) + px(3), y + lh - px(2)), px(6), fill=mark_fill)
            d.text((x + x0, y + dy), tok, font=f, fill=color)
        y += lh
    return y

# 浮窗的字按玻璃的深浅选（不看主题：浅色主题配深色壁纸时玻璃也是暗的）：(字, 第二层的字和细线图标, 改过的词的底, 声波条)
# 第二层是还没定下来的实时识别、原话、中文意思、提示：在玻璃上也要看得清，暗字用深灰不用浅灰
OV_INKS = {'dark': ('#1E1E1E', '#3A3A3C', '#D3D3D8', ('#4A4A50', '#0E0E10')),
           'light': ('#FFFFFF', '#D1D1D6', (255, 255, 255, 56), ('#D1D1D6', '#FFFFFF'))}

class Overlay:
    """屏幕底部中间的浮窗：说话时实时显示识别的字，之后显示改好的结果（标出改动）。
    不抢焦点：点它光标还留在你原来的输入框里，所以点了就能直接粘贴进去。
    在正在用的那块屏上出现（大小和主窗口一样按 S，不看那块屏的缩放）。"""
    W, M, ALPHA, ROW_H = 600, 28, 215, 58  # ROW_H：一行样式的最小高度（英文一行 24 + 中文一行 18 + 间隔 2 + 上下各 7）； 卡片宽、四周给阴影留的边（逻辑像素）、卡片底色不透明度（215/255，半透明，后面再乱也看得清字）
    ICON, EDGE, GAP = 30, 36, 15  # 左边声波条 / 「!」和右边勾的直径一样大；圆心离卡片左右边一样远；图标和字之间
    TX = EDGE + ICON // 2 + GAP   # 字的左边（66）
    SLOW = 4                      # 识别超过几秒，「识别中…」换成橙色「…仍在识别」

    def __init__(self, app):
        self.app = app
        w = self.w = tk.Toplevel(app.root); w.title('Quill overlay'); w.overrideredirect(True); w.geometry('1x1+-300+-300')
        w.bind('<Motion>', self.motion); w.bind('<Leave>', lambda e: self.motion(None)); w.bind('<ButtonRelease-1>', self.click)
        w.update()
        self.hwnd = user32.GetParent(w.winfo_id()) or w.winfo_id()
        ex = user32.GetWindowLongW(self.hwnd, -20) | 0x08000000 | 0x80 | 0x8  # 不抢焦点 / 不进任务栏 / 置顶
        user32.ShowWindow(self.hwnd, 0)
        user32.SetWindowLongW(self.hwnd, -20, ex & ~0x80000); user32.SetWindowLongW(self.hwnd, -20, ex | 0x80000)  # 分层：要先清掉再设，否则 UpdateLayeredWindow 报参数错误（87）
        self.mode, self.d, self.visible, self.pinned, self.inside, self.timer = None, {}, False, False, False, None
        self.mouse_down = False  # 上一帧鼠标键是不是按着（点浮窗外面就关）
        self.cards, self.base, self.wgeo, self.bar_c, self.h, self.ck = {}, None, None, (0, 0), self.ROW_H, None
        self.backdrop = (None, None)  # 浮窗后面那块屏幕的模糊图：(屏幕上的范围, 图)，一次截得比浮窗高，浮窗变高时直接从里面裁
        self.sm, self.lv, self.t0, self.since = [0.0] * 6, 0.0, time.time(), 0.0
        self.wa, self.s, self.tone = None, S, 'dark'  # 在哪块屏（工作区）、那块屏的缩放、玻璃上用暗字还是亮字（OV_INKS）

    # 对外：每种状态
    def listen(self, by_key):
        if self.visible:
            if rect(active_monitor()[0]) != rect(self.wa): self.hide()  # 换了一块屏说话：在那块屏上重新出现
            else:
                threading.Thread(target=self.refresh_backdrop, args=(True,), daemon=True).start()  # 浮窗还开着就说下一句：背景换新
        self.set('rec', done='', part='', by_key=by_key)
    def live(self, done, part):
        if self.mode == 'rec': self.d.update(done=done, part=part); self.render()
    def think(self, raw):
        self.set('busy', raw=raw)
    def result(self, raw, fixed, zh, by_key, unfixed=False):  # unfixed：改错服务没用上，原样输出（左边换成橙色「!」）
        self.set('result', raw=raw, fixed=fixed, zh=zh, by_key=by_key, unfixed=unfixed); self.arm()
    def set_zh(self, zh):
        if self.mode == 'result':
            self.d['zh'] = zh; self.render(); self.arm()
    def notice(self, text, level):
        self.set('notice', text=text, level=level); self.arm()

    def set(self, mode, **d):
        self.mode, self.d, self.pinned, self.since = mode, d, False, time.time()
        if self.timer: self.w.after_cancel(self.timer); self.timer = None
        self.render()

    def arm(self, secs=SHOW_SECONDS):
        if self.timer: self.w.after_cancel(self.timer)
        self.timer = self.w.after(int(secs * 1000), self.timeout)

    def timeout(self):
        self.timer = None
        if self.pinned: return
        if self.inside: return self.arm(2)  # 鼠标还在上面：再等等
        self.hide()

    def hide(self):
        if self.timer: self.w.after_cancel(self.timer); self.timer = None
        self.mode, self.pinned = None, False
        if self.visible: user32.ShowWindow(self.hwnd, 0); self.visible = False

    # 画
    def card(self, h):
        """液态玻璃卡片的固定部分（按高度缓存）：under = 卡片外圈的柔和投影；face = 圆角面的形状（玻璃底每帧贴在这里）；
        over = 玻璃上的光：顶部一层往下淡出的高光、贴着边缘的一圈亮光（上面亮、往下几乎没有，是光不是框）、底部一点点暗。
        没有描边。投影只在卡片外面（卡片是透的，垫在下面会透出来）。"""
        key = self.ck = (h, S)
        if key not in self.cards:
            k = 1.0 if THEME == 'light' else 0.5  # 深色玻璃上的高光淡一半，不然发灰
            M, W = self.M, self.W; size = (px(W + 2 * M), px(h + 2 * M)); box = (px(M), px(M), px(M + W), px(M + h))
            R = px(h / 2)  # 胶囊：两头是半圆
            face = _shape(size, box, R, 2)
            sh = Image.new('L', size, 0); ImageDraw.Draw(sh).rounded_rectangle((px(M + 8), px(M + 10), px(M + W - 8), px(M + h + 6)), min(R, px((h - 4) / 2)), fill=80)
            under = Image.new('RGBA', size, (30, 30, 40, 0)); under.putalpha(ImageChops.multiply(_blur(sh, px(14)), ImageChops.invert(face)))
            ys = (np.arange(size[1]) - box[1]) / max(1, box[3] - box[1])  # 卡片里从上到下 0→1
            col = lambda v: Image.fromarray(np.repeat(np.clip(v, 0, 255).astype(np.uint8)[:, None], size[0], axis=1))
            sheen = col(80 * k * np.clip(1 - ys / 0.55, 0, 1) ** 1.6)                # 顶部高光
            inner = face.filter(ImageFilter.MinFilter(2 * round(1.6 * S) + 1))       # 往里收一点的形状
            rim = ImageChops.subtract(face, inner).filter(ImageFilter.GaussianBlur(0.6 * S))
            rim = ImageChops.multiply(rim, col((40 + 190 * np.clip(1 - ys / 0.4, 0, 1) ** 1.3) * k))  # 边缘亮光：上亮下暗
            light = ImageChops.multiply(ImageChops.lighter(sheen, rim), face)
            over = Image.new('RGBA', size, (255, 255, 255, 0)); over.putalpha(light)
            dark = Image.new('RGBA', size, (40, 40, 50, 0)); dark.putalpha(ImageChops.multiply(col(22 * np.clip((ys - 0.65) / 0.35, 0, 1)), face))
            over.alpha_composite(dark)
            self.cards[key] = {'under': under, 'face': face, 'over': over}
        return self.cards[key]

    def layer(self, h):
        """一张透明的内容层（文字、图标画在上面，blit 时盖在玻璃上）。"""
        self.h = h; self.card(h)
        return Image.new('RGBA', (px(self.W + 2 * self.M), px(h + 2 * self.M)), (0, 0, 0, 0))

    TALL = 420  # 背景一次截多高（逻辑像素，比浮窗最高的时候还高）

    def grab_backdrop(self, box):
        """浮窗后面那块屏幕：截下来 → 缩小模糊 → 稍微加饱和、提亮（上面深色的字才看得清）。只在内存里用。
        make_demo.py 会把它换成固定的底色。"""
        w, h = box[2] - box[0], box[3] - box[1]
        im = grab_small(box, 6).filter(ImageFilter.GaussianBlur(2.2))  # 先在小图上做完模糊、饱和、提亮，最后才放大
        im = Image.blend(ImageEnhance.Color(im).enhance(1.3), Image.new('RGB', im.size, GLASS), 0.45)  # 浅色主题提亮、深色主题压暗
        return im.resize((w, h), Image.BICUBIC).convert('RGBA')

    def backdrop_rect(self):
        """浮窗底边往上（放顶部时顶边往下）TALL 那么高、和浮窗一样宽的一块（屏幕物理像素）。"""
        wa, p = self.wa, lambda v: round(v * self.s)  # 不用 px：接着说下一句时在后台线程里调，不能动全局 S
        w = p(self.W + 2 * self.M); x = wa.left + (wa.right - wa.left - w) // 2
        if cfg.get('ov_pos') == 'top':
            top = wa.top - p(self.M) + p(18); return (x, top, x + w, top + p(self.TALL))
        bottom = wa.bottom + p(self.M) - p(18)
        return (x, bottom - p(self.TALL), x + w, bottom)

    def refresh_backdrop(self, hide_self=False):
        """截浮窗后面的屏幕当玻璃底，顺便按它的亮度定字色（tone）。平时在浮窗露面之前截（这时它还没显示，截不到自己）。
        hide_self：浮窗已经开着（接着说下一句）时，只在截的这一下把浮窗排除在截屏外（WDA_EXCLUDEFROMCAPTURE），截完马上恢复，
        所以别人截屏 / 录屏照样看得到浮窗。"""
        r = self.backdrop_rect()
        try:
            if hide_self:
                user32.SetWindowDisplayAffinity(ctypes.c_void_p(self.hwnd), 0x11); ctypes.windll.dwmapi.DwmFlush()
            try: self.backdrop = (r, self.grab_backdrop(r))
            finally:
                if hide_self: user32.SetWindowDisplayAffinity(ctypes.c_void_p(self.hwnd), 0)
        except Exception: self.backdrop = (r, None)  # 截不了（锁屏 / UAC 那种安全桌面）：退回半透明纯色
        im = self.backdrop[1]
        if im is None: self.tone = 'dark' if THEME == 'light' else 'light'
        else:  # 只看浮窗最矮时会盖住的那一段（底部放最下面，顶部放最上面）
            k = round((self.ROW_H + 2 * self.M) * self.s)
            low = im.crop((0, 0, im.width, k) if cfg.get('ov_pos') == 'top' else (0, im.height - k, im.width, im.height)).convert('L')
            self.tone = 'dark' if np.asarray(low).mean() > 150 else 'light'

    def glass(self, box):
        """玻璃底：从截好的背景里裁出浮窗现在这块；对不上就是半透明纯色。"""
        r, im = self.backdrop
        if im is not None and r[0] <= box[0] and r[1] <= box[1] and box[2] <= r[2] and box[3] <= r[3]:
            return im.crop((box[0] - r[0], box[1] - r[1], box[2] - r[0], box[3] - r[1]))
        return Image.new('RGBA', (box[2] - box[0], box[3] - box[1]), (233, 233, 235, self.ALPHA) if THEME == 'light' else (44, 44, 46, self.ALPHA))

    def render_row(self):
        """正在听 / 改语病 / 结果 / 提示：一行。左边声波条（每帧在 blit 里画；提示是彩色「!」），中间文字上下居中，
        结果最右边一个勾（固定后换成图钉，只复制没输入时是复制图标）。"""
        M, W, d, m = self.M, self.W, self.d, self.mode
        ink, sub, mark, _ = OV_INKS[self.tone]
        right = self.TX if m == 'result' else self.EDGE - self.ICON // 2  # 文字右边留的宽度：结果右边有勾，和左边对称
        TX, TW = px(M + self.TX), px(W - self.TX - right)
        lh = lambda size: size * 1.5  # 行高（逻辑像素）
        blocks = []  # (行, 字号)
        if m == 'rec':
            runs = [(d['done'] + ' ', ink, False)] * bool(d['done']) + [(d['part'], sub, False)] * bool(d['part'])
            blocks.append((flow(runs or [({'zh': L('请说中文…', 'Speak Chinese…'), 'en': L('请说英文…', 'Speak English…')}.get(cfg['lang'], L('请说话…', 'Speak…')), sub, False)], pfont(14), TW, 3, 'last'), 14))
        elif m == 'busy':
            text, col = (d['raw'], sub) if d['raw'] else (L('…仍在识别', '…still recognizing'), ORANGE) if d.get('slow') else (L('识别中…', 'Recognizing…'), sub)
            blocks.append((flow([(text, col, False)], pfont(14), TW, 3), 14))
        elif m == 'result':
            blocks.append((flow(changed_words(d['raw'], d['fixed'], ink), pfont(14), TW, 3), 14))
            if d['zh'] != '': blocks.append((flow([(d['zh'] if d['zh'] is not None else L('翻译中…', 'Translating…'), sub, False)], pfont(12), TW, 2), 12))  # 出中文：没有翻译那行
        else:
            blocks.append((flow([(d['text'], ink, False)], pfont(14), TW, 3), 14))
        th = sum(len(ls) * lh(sz) for ls, sz in blocks) + 2 * (len(blocks) - 1)  # 文字块总高
        h = max(self.ROW_H, round(th + 14))  # 最矮也按「英文一行 + 中文一行」：一句话从正在听到出结果一样高，不会突然变大
        img = self.layer(h); dr = ImageDraw.Draw(img); cy = px(M + h / 2)
        y = px(M + (h - th) / 2)
        for ls, sz in blocks:
            y = draw_lines(dr, ls, pfont(sz), TX, y, lh(sz) * S, mark) + px(2)
        self.bar_c = (px(M + self.EDGE), cy)  # 左边图标的圆心（声波条每帧画在这里）
        warn = {'err': RED, 'ok': GREEN}.get(d.get('level'), ORANGE) if m == 'notice' else ORANGE if m == 'result' and d.get('unfixed') else None
        if warn:  # 提示、没改错的结果：左边是彩色「!」，和声波条一样大
            cx, r = self.bar_c[0], px(self.ICON / 2); dr.ellipse((cx - r, cy - r, cx + r, cy + r), fill=warn)
            dr.text((cx, cy), '!', font=pfont(13), fill='white', anchor='mm')
        if m == 'result':
            badge = self.badge('pin' if self.pinned else 'ok' if d.get('by_key') else 'copy')
            img.alpha_composite(badge, (px(M + W - self.EDGE) - badge.width // 2, round(cy) - badge.height // 2))
        self.base = img; self.blit()

    _badges = {}
    def badge(self, kind):
        """结果右边的小图标，苹果 checkmark.circle 那种细线：浅灰细圆圈 + 深灰细勾（勾是矢量线画的，4 倍大画再缩小，边缘干净）；
        固定后是图钉、只复制时是复制图标（字形，同样的颜色）。"""
        key = (kind, S, self.tone); ink, sub, _, _ = OV_INKS[self.tone]
        if key not in self._badges:
            n, ss = px(self.ICON), 4; N = n * ss; im = Image.new('RGBA', (N, N), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
            ring_w = round(1.3 * S * ss); d.ellipse((ring_w, ring_w, N - ring_w, N - ring_w), outline=sub, width=ring_w)
            if kind == 'ok':
                pts = [(0.31 * N, 0.52 * N), (0.45 * N, 0.65 * N), (0.70 * N, 0.37 * N)]; w = round(1.8 * S * ss)
                d.line(pts, fill=ink, width=w, joint='curve')
                for x, y in (pts[0], pts[-1]): d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=ink)  # 圆头
            else:
                f = ImageFont.truetype(pfont(1, 'i').path, round(11 * S * ss))
                d.text((N / 2, N / 2), I_PIN if kind == 'pin' else I_COPY, font=f, fill=ink, anchor='mm')
            Overlay._badges[key] = im.resize((n, n), Image.LANCZOS)
        return self._badges[key]

    def render(self):
        """按当前内容重画卡片和文字（左边的声波条每帧另外画）。"""
        if not self.mode: return
        if not self.visible:  # 露面之前：定在哪块屏，截后面的屏幕（这时还截不到自己）
            self.wa, self.s = active_monitor(); self.refresh_backdrop()
        self.scaled(self.render_row)

    def scaled(self, f, *a):
        """按浮窗所在那块屏的缩放画（全局 S 跟着主窗口那块屏；主窗口拖到别的屏、在原来的屏上说话时两者不同）。"""
        global S
        S0, S = S, self.s
        try: return f(*a)
        finally: S = S0

    def frame(self, level): self.scaled(self._frame, level)

    def _frame(self, level):
        """每帧调：说话 / 思考时让左上角小光球动起来；结果 / 提示显示着时，点屏幕上浮窗以外的地方就关（固定了的不关）。"""
        down = key_down(0x01) or key_down(0x02)
        if down and not self.mouse_down and self.visible and self.wgeo and self.mode in ('result', 'notice') and not self.pinned:
            pt = ctypes.wintypes.POINT(); user32.GetCursorPos(ctypes.byref(pt))
            w, h, x, y = self.wgeo; M = px(self.M)
            if not (x + M <= pt.x <= x + w - M and y + M <= pt.y <= y + h - M): self.hide()
        self.mouse_down = down
        if self.visible and self.mode == 'busy' and not self.d.get('raw') and not self.d.get('slow') and time.time() - self.since > self.SLOW:
            self.d['slow'] = True; self.render()
        if self.visible and self.mode in ('rec', 'busy', 'result'): self.blit(level)

    def blit(self, level=0.0):
        c = self.cards[self.ck]; img = c['under'].copy()
        wa = self.wa
        x = wa.left + (wa.right - wa.left - img.width) // 2
        y = wa.top - px(self.M) + px(18) if cfg.get('ov_pos') == 'top' else wa.bottom - img.height + px(self.M) - px(18)
        geo = (img.width, img.height, x, y)
        g = self.glass((x, y, x + img.width, y + img.height)); g.putalpha(ImageChops.multiply(g.getchannel('A'), c['face']))
        img.alpha_composite(g)  # 不能用 paste(玻璃, 蒙版)：会把投影层的深色 RGB 混进圆角边缘，一圈黑边
        img.alpha_composite(c['over']); img.alpha_composite(self.base)
        if self.mode in ('rec', 'busy') or self.mode == 'result' and not self.d.get('unfixed'):
            st = 'ready' if self.mode == 'result' else self.mode; t = time.time() - self.t0
            self.lv += ((level if st == 'rec' else 0) - self.lv) * 0.35
            n, ss = px(self.ICON), 3; Lr = Image.new('RGBA', (n * ss, n * ss), (0, 0, 0, 0))  # 和右边的勾一样大
            paint_bars(Lr, n * ss / 2, n * ss / 2, n * ss * 0.74, st, self.lv, t, self.sm, OV_INKS[self.tone][3])
            img.alpha_composite(Lr.resize((n, n), Image.LANCZOS), (round(self.bar_c[0]) - n // 2, round(self.bar_c[1]) - n // 2))
        if self.wgeo != geo: self.wgeo = geo; self.w.geometry(f'{img.width}x{img.height}+{x}+{y}')
        if not self.visible:
            user32.ShowWindow(self.hwnd, 8); user32.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x13); self.visible = True  # 显示但不激活
        ulw(self.hwnd, img, x, y)

    # 鼠标
    def motion(self, e):
        self.inside = e is not None

    def click(self, e):
        if self.pinned: self.hide()
        else:
            self.pinned = True; self.render()
            if self.timer: self.w.after_cancel(self.timer); self.timer = None


class Proxy:
    """拖主窗口跨到缩放不同的屏时的替身：碰到屏幕边界那一刻把主窗口截下来，贴成分层窗口跟着光标走、大小随跨过去的比例变（morph），
    真窗口先藏起来（拖动中重建要 0.3 秒，手上一顿一顿的）。松手后 App.on_drop 按落点那块屏重建，替身淡出。拖动中略软，松手就清晰。"""
    _masks = {}

    def __init__(self, app, off, pre=None):
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(app.chrome.hwnd, ctypes.byref(r))
        self.app, self.off, self.s0, self.s, self.k, self.f, self.gdi, self.k_cur, self.shown = app, off, S, None, 1.0, 0.0, [], 1.0, False
        self.w0, self.h0 = r.right - r.left, r.bottom - r.top
        ok = pre and pre['s0'] == S and 'src' in pre and pre['src'].size == (self.w0, self.h0)
        self.pre = pre if ok else None  # 按下时后台备好的（App.on_press）；还没备完就现截现画
        self.src = pre['src'] if ok else grab_small(rect(r), 1)  # 拖着的窗口在最前面，直接截屏就是它
        self.hwnd = Proxy.window(app.root); Proxy.current = self

    @staticmethod
    def window(root):
        """替身用的分层窗口：建一次一直留着（现建要 20ms，跨屏那一下会顿），App.prewarm 先建好；用完只藏起来。"""
        if getattr(Proxy, 'hwnd', None) and Proxy.win.winfo_exists(): return Proxy.hwnd
        win = Proxy.win = tk.Toplevel(root); win.title('Quill proxy'); win.overrideredirect(True); win.geometry('1x1+-300+-300'); win.update()
        h = Proxy.hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        ex = user32.GetWindowLongW(h, -20) | 0x08000000 | 0x80 | 0x20  # 不抢焦点 / 不进任务栏 / 鼠标穿透（鼠标还在真窗口的画布上按着）
        user32.ShowWindow(h, 0)
        user32.SetWindowLongW(h, -20, ex & ~0x80000); user32.SetWindowLongW(h, -20, ex | 0x80000)  # 分层（先清再设，见 Overlay）
        return h

    def hide(self):
        self.dead = True; self.free()
        if Proxy.current is self:  # 已经有新替身用着这个窗口就别藏
            user32.SetWindowPos(self.hwnd, _vp(-2), 0, 0, 0, 0, 0x13); user32.ShowWindow(self.hwnd, 0)

    def target(self, s):
        """要去的那块屏的缩放 s：底图按 1 和 s/s0 里大的那个画好（阴影、圆角按那个缩放重画，内容按比例缩放），
        中间大小都从它往下拉、不往上放大。换了目标屏才重画。"""
        if s == self.s and getattr(self, 'gdi', None): return
        self.s, self.k = s, s / self.s0
        data, size, self.kb, self.Mb = (self.pre and self.pre['imgs'].get(s)) or Proxy.build(self.app.chrome, self.src, self.w0, self.h0, self.s0, s)
        self.load_bytes(data, size)

    @staticmethod
    def build(chrome, src, w0, h0, s0, s):
        """target 的底图：返回 (预乘好的 BGRA 字节, 大小, kb, 阴影留边 Mb)。不碰 Tk / GDI，App.on_press 在后台线程里先算。"""
        kb = max(1.0, s / s0); sb = s0 * kb; w, hh = round(w0 * kb), round(h0 * kb)
        img = chrome.frame_img(w, hh, sb); Mb = round(Chrome.M * sb)
        key = (w, hh, round(chrome.R * sb))
        if key not in Proxy._masks: Proxy._masks = {key: _shape((w, hh), (0, 0, w, hh), key[2], 2)}  # 只留最近一个：来回拖同一对屏时不重算
        body = src.resize((w, hh), Image.BILINEAR).convert('RGBA'); body.putalpha(Proxy._masks[key])
        img.alpha_composite(body, (Mb, Mb))
        return Proxy.premul(img), img.size, kb, Mb

    @staticmethod
    def premul(img):
        r, g, b, a = img.split()
        return Image.merge('RGBA', [ImageChops.multiply(c, a) for c in (r, g, b)] + [a]).tobytes('raw', 'BGRA')

    def morph(self, f, xr, yr):
        """f = 窗口跨进那块屏的比例（0 = 还没碰边，1 = 完全过去）：大小在两块屏的缩放之间跟着 f 连续变（smoothstep），按住的点留在光标下。
        碰到边框开始变、完全离开原屏变完（用户要的；不按时间播动画，也不等 Windows 判定过半）。"""
        if not self.gdi: return
        self.f = f; e = f * f * (3 - 2 * f); k = self.k_cur = 1 + (self.k - 1) * e; r = k / self.kb
        (a, _, _), (b, _, _) = self.gdi; W_, H_ = self.size; w, h = max(1, round(W_ * r)), max(1, round(H_ * r))
        dc = a if abs(r - 1) < 1e-3 else b
        if dc == b: gdi32.StretchBlt(b, 0, 0, w, h, a, 0, 0, W_, H_, 0x00CC0020)
        x, y = self.pos(xr, yr, k)
        dst, sz, src = ctypes.wintypes.POINT(round(x - self.Mb * r), round(y - self.Mb * r)), ctypes.wintypes.SIZE(w, h), ctypes.wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(self.hwnd, self.sdc, ctypes.byref(dst), ctypes.byref(sz), dc, ctypes.byref(src), 0, ctypes.byref(_BLEND(0, 0, 255, 1)), 2)
        if not self.shown:  # 置顶：重建时主窗口会被提到前面，盖不住就闪
            self.shown = True; user32.ShowWindow(self.hwnd, 8); user32.SetWindowPos(self.hwnd, _vp(-1), 0, 0, 0, 0, 0x13)

    def load(self, img):
        """底图预乘透明度后放进 GDI（a），每次移动用 StretchBlt 拉到当前大小（b）再贴：0.4ms 一次。
        PIL 每帧缩放 + 预乘要 25~40ms，帧率太低（用户嫌不丝滑）。COLORONCOLOR 是最近邻，边缘略毛，只在跨屏途中；HALFTONE 会把透明度清零，不能用。"""
        self.load_bytes(Proxy.premul(img), img.size)

    def load_bytes(self, data, size):
        self.free(); W_, H_ = self.size = size
        self.sdc = user32.GetDC(None); self.gdi = []
        for i in range(2):
            dc = gdi32.CreateCompatibleDC(self.sdc); bits = _vp(); bi = _BMIH(ctypes.sizeof(_BMIH), W_, -H_, 1, 32, 0, 0, 0, 0, 0, 0)
            bmp = gdi32.CreateDIBSection(dc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
            if i == 0: ctypes.memmove(bits, data, len(data))
            self.gdi.append((dc, bmp, gdi32.SelectObject(dc, bmp)))
        gdi32.SetStretchBltMode(self.gdi[1][0], 3)

    def free(self):
        for dc, bmp, old in getattr(self, 'gdi', []): gdi32.SelectObject(dc, old); gdi32.DeleteObject(bmp); gdi32.DeleteDC(dc)
        if getattr(self, 'gdi', None): user32.ReleaseDC(None, self.sdc)
        self.gdi = []

    def body(self, k):
        """松手用：窗口本体按 k 倍大小重采样（LANCZOS，比拖动中的最近邻干净），不带阴影、圆角外透明。"""
        w, h = round(self.w0 * k), round(self.h0 * k)
        img = self.src.resize((w, h), Image.LANCZOS).convert('RGBA'); img.putalpha(_shape((w, h), (0, 0, w, h), round(self.app.chrome.R * self.s0 * k), 2))
        return img

    def fade(self, x, y, ms=140):
        """先 load(body()) 再调：换成它盖在重建好的真窗口上淡出。阴影交给真窗口自己的（替身带阴影叠在上面会深一圈），
        糊 → 清晰是渐变的（直接撤掉是跳一下）。"""
        self.t0, self.fpos = time.perf_counter(), (x, y); self._fade_step(ms)

    def _fade_step(self, ms):
        if Proxy.current is not self or not self.gdi: return  # 淡出途中又开始拖：窗口归新替身了
        t = min(1.0, (time.perf_counter() - self.t0) * 1000 / ms); W_, H_ = self.size
        dst, sz, src = ctypes.wintypes.POINT(*self.fpos), ctypes.wintypes.SIZE(W_, H_), ctypes.wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(self.hwnd, self.sdc, ctypes.byref(dst), ctypes.byref(sz), self.gdi[0][0], ctypes.byref(src), 0,
                                   ctypes.byref(_BLEND(0, 0, round(255 * (1 - t) ** 2), 1)), 2)
        if t < 1: self.app.root.after(10, self._fade_step, ms)
        else: self.hide()

    def pos(self, xr, yr, k):
        """光标在 (xr, yr)、大小是原来 k 倍时替身窗口本体的左上角：按住的那一点跟着缩放，还在光标下。"""
        return xr - round(self.off[0] * k), yr - round(self.off[1] * k)


class Wipe:
    """换深浅色时盖在 Quill 各窗口上的旧画面截图（分层、置顶、鼠标穿透），下面重建完再退场：
    有 center（屏幕坐标，手动切时点的那个按钮）就从那里扩一个圆露出新配色；没有（跟随系统换的）就整体淡出。
    动画在后台线程画（主线程还在重建）：主窗口好了就开始扩，pending 里还没重建好的窗口圆边先不扩进去，好一个放一个。
    以前全部重建完才开始，开的窗口越多点下去越久没反应（四窗全开 ~0.5 秒）。"""
    MS, FEATHER = 450, 80  # 时长（只有主窗口时）；扩散圆边渐变的宽度（逻辑像素）

    def __init__(self, app, hwnds, center=None):
        self.pending, self.done, self.cs = {}, False, center  # pending：key → 旧窗口连阴影的屏幕矩形
        M = px(Chrome.M); rs = []
        for h in hwnds:
            r = ctypes.wintypes.RECT(); user32.GetWindowRect(h, ctypes.byref(r)); rs.append((r.left - M, r.top - M, r.right + M, r.bottom + M))
        box = self.box = (min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs))
        w, h = box[2] - box[0], box[3] - box[1]
        # 每帧只改这一张 DIB 里的像素再 UpdateLayeredWindow（以前每帧整张 float32 乘一遍 + 新建 DIB 拷 15MB，一帧 ~56ms，450ms 只有 8 帧，卡）
        self.sdc = user32.GetDC(None); self.mdc = gdi32.CreateCompatibleDC(self.sdc); bits = _vp()
        bi = _BMIH(ctypes.sizeof(_BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        self.bmp = gdi32.CreateDIBSection(self.mdc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0); self.old = gdi32.SelectObject(self.mdc, self.bmp)
        gdi32.StretchBlt(self.mdc, 0, 0, w, h, self.sdc, box[0], box[1], w, h, 0x40CC0020)  # 屏幕直接截进 DIB（不经 PIL，快 ~80ms）；加 CAPTUREBLT：分层的阴影窗口也截进来
        self.px = np.ctypeslib.as_array((ctypes.c_ubyte * (w * h * 4)).from_address(bits.value)).reshape(h, w, 4)
        self.px[..., 3] = 255  # 不透明，预乘就是原样
        self.d = None
        if center:  # 扩圆：每帧只重算上一帧圆边内沿到这一帧圆边外沿那一圈（外面还是原样，里面已经是 0）；原图 src 在 run 里拷
            self.d = cx, cy = (center[0] - box[0], center[1] - box[1]); self.lo = -1.0
            self.rmax = max(math.hypot(x - cx, y - cy) for x in (0, w) for y in (0, h)) + 2
        self.w, self.hwnd = Wipe.spare or Wipe.make(app.root); Wipe.spare = None
        self.ulw(); user32.ShowWindow(self.hwnd, 8); user32.SetWindowPos(self.hwnd, _vp(-1), 0, 0, 0, 0, 0x13); self.t_made = time.perf_counter()

    def ulw(self, alpha=255, shape=True):
        """shape=False：图没变，只改整体透明度（淡出用，不传像素，几乎不花时间）。"""
        h, w = self.px.shape[:2]
        pt, sz, src = ctypes.wintypes.POINT(*self.box[:2]), ctypes.wintypes.SIZE(w, h), ctypes.wintypes.POINT(0, 0)
        if shape: user32.UpdateLayeredWindow(self.hwnd, self.sdc, ctypes.byref(pt), ctypes.byref(sz), self.mdc, ctypes.byref(src), 0, ctypes.byref(_BLEND(0, 0, alpha, 1)), 2)
        else: user32.UpdateLayeredWindow(self.hwnd, None, None, None, None, None, 0, ctypes.byref(_BLEND(0, 0, alpha, 1)), 2)

    def frame(self, k):
        """k = 旧画面还剩多少：1 全盖着，0 全露出新的。圆边是 FEATHER 宽的柔和渐变（smoothstep）。"""
        if self.d is None: return self.ulw(round(255 * k), False)
        F = px(self.FEATHER); a = (1 - k) * (self.rmax + F) - F; R = a + F  # 圆里（d < a）全透明，d ≥ R 原样
        if R <= 0: return
        h, w = self.px.shape[:2]; cx, cy = self.d; lo, B = self.lo, 32
        for y0 in range(max(0, int(cy - R)) // B * B, min(h, int(cy + R) + 1), B):  # 每 32 行一条：外圆的弦减去上一帧内圆（已经全透明）的弦
            y1 = min(h, y0 + B); near = 0 if y0 <= cy < y1 else min(abs(y0 - cy), abs(y1 - 1 - cy)); far = max(abs(y0 - cy), abs(y1 - 1 - cy))
            if near >= R: continue
            o = math.sqrt(R * R - near * near); xa, xb = max(0, int(cx - o)), min(w, int(cx + o) + 2); segs = [(xa, xb)]
            if lo > far:
                i = math.sqrt(lo * lo - far * far) - 1; ia, ib = int(cx - i) + 1, int(cx + i)
                if ia < ib: segs = [(xa, min(xb, ia)), (max(xa, ib), xb)]
            for x0, x1 in segs:
                if x0 >= x1: continue
                yy, xx = np.ogrid[y0:y1, x0:x1]
                m = np.clip((np.hypot(xx - cx, yy - cy, dtype=np.float32) - a) * (1 / F), 0, 1); m = m * m * (3 - 2 * m)
                self.px[y0:y1, x0:x1] = (self.src[y0:y1, x0:x1] * (m * 256).astype(np.uint16)[..., None]) >> 8  # 预乘：四个通道一起乘
        self.lo = a; self.ulw()

    spare = None  # 用完藏起来留着的窗口：新建要 update()，现建 ~40ms

    @staticmethod
    def make(root):
        win = tk.Toplevel(root); win.title('Quill wipe'); win.overrideredirect(True); win.geometry('1x1+-300+-300'); win.update()
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        ex = user32.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x80 | 0x8 | 0x20  # 不抢焦点 / 不进任务栏 / 置顶 / 鼠标穿透
        user32.ShowWindow(hwnd, 0)
        user32.SetWindowLongW(hwnd, -20, ex & ~0x80000); user32.SetWindowLongW(hwnd, -20, ex | 0x80000)  # 分层（先清再设，见 Overlay）
        return win, hwnd

    def wait(self, key, hwnd):
        """这个窗口要重建：好之前圆边不扩进它（连阴影）。"""
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(hwnd, ctypes.byref(r)); M = px(Chrome.M)
        self.pending[key] = (r.left - M, r.top - M, r.right + M, r.bottom + M)

    def ready(self, key): self.pending.pop(key, None)

    def reach(self, r):
        """圆心到矩形 r 最近的距离（在里面 = 0）。"""
        x, y = self.cs; return math.hypot(max(r[0] - x, 0, x - r[2]), max(r[1] - y, 0, y - r[3]))

    def play(self, t0):
        """开始揭开（t0 = 开始重建的时刻，记日志用）。后台线程画，画完主线程拆窗口。"""
        self.t0, self.stat, self.t_main = t0, None, time.perf_counter(); threading.Thread(target=self.run, daemon=True).start(); self.check()

    def run(self):
        # 只有主窗口：先快后慢。还有子窗口要建（每个 ~150ms，离按钮由近到远）：时长每个加 120ms、t^1.5 先慢后快，
        # 圆边刚好在它们建好后才到（实测 12% / 35% / 57% 半径处分别要等 ~190 / 390 / 550ms）；先快后慢会在窗口边上停 70~100ms
        subs = len(self.pending); MS = self.MS + 120 * subs
        ease = (lambda t: t ** 1.5) if subs and self.d is not None else (lambda t: 1 - (1 - t) ** 3)
        if self.d is not None: self.src = self.px.astype(np.uint16)  # 还没开始扩，px 还是原图
        F = px(self.FEATHER); t, n, first, gaps = 0.0, 0, None, []; last = prev = time.perf_counter()
        while t < 1:
            now = time.perf_counter(); t2 = min(1.0, t + (now - last) * 1000 / MS); last = now
            if self.d is None: t2 = t if self.pending else t2  # 淡出：全部好了才开始
            else:
                lim = min((self.reach(r) for r in list(self.pending.values())), default=1e9)
                while t2 > t and ease(t2) * (self.rmax + F) > lim: t2 = max(t, t2 - 0.005)  # 圆边外沿不进还没好的窗口
            if t2 > t:
                t = t2; self.frame(1 - ease(t)); n += 1; first = first or now; gaps.append(now - prev); prev = now
            time.sleep(max(0.0, 0.012 - (time.perf_counter() - now)))
        self.stat = (n, (first - self.t0) * 1000, max(gaps[1:], default=0) * 1000); self.done = True

    def check(self):
        if not self.done: return self.w.after(30, self.check)
        user32.ShowWindow(self.hwnd, 0)
        if Wipe.spare: self.w.destroy()
        else: Wipe.spare = (self.w, self.hwnd)
        gdi32.SelectObject(self.mdc, self.old); gdi32.DeleteObject(self.bmp); gdi32.DeleteDC(self.mdc); user32.ReleaseDC(None, self.sdc)
        n, a, g = self.stat; log(f'换主题动画 {n} 帧，点下去 {a:.0f}ms 开始揭开（截图 {(self.t_made - self.t0) * 1000:.0f}、主窗口 {(self.t_main - self.t0) * 1000:.0f}），'
                                 f'最长帧间隔 {g:.0f}ms，{self.px.shape[1]}×{self.px.shape[0]}')


class Ball:
    """悬浮球：主窗口缩小成屏幕边上的一个小圆球（和图标一个样子），声波条跟着状态动。
    点一下回到主窗口；按住拖可以挪位置（记在 settings.json 的 ball）。不抢焦点，快捷键照常用。"""
    D, M = 44, 16  # 球直径、四周阴影留边（逻辑像素）

    def __init__(self, app):
        self.app = app
        w = self.w = tk.Toplevel(app.root); w.title('Quill ball'); w.overrideredirect(True); w.geometry('1x1+-300+-300')
        w.bind('<ButtonPress-1>', self.press); w.bind('<B1-Motion>', self.drag); w.bind('<ButtonRelease-1>', self.release)
        w.configure(cursor='hand2'); w.update()
        self.hwnd = user32.GetParent(w.winfo_id()) or w.winfo_id()
        ex = user32.GetWindowLongW(self.hwnd, -20) | 0x08000000 | 0x80 | 0x8  # 不抢焦点 / 不进任务栏 / 置顶
        user32.ShowWindow(self.hwnd, 0)
        user32.SetWindowLongW(self.hwnd, -20, ex & ~0x80000); user32.SetWindowLongW(self.hwnd, -20, ex | 0x80000)  # 分层（先清再设，见 Overlay）
        self.visible, self.start, self.moved, self.base = False, None, False, None
        self.sm, self.lv, self.t0, self.x, self.y = [0.0] * 6, 0.0, time.time(), 0, 0

    def make_base(self):
        """球底：柔和投影 + 平面单色圆盘（只画一次）。"""
        n = px(self.D + 2 * self.M); ss = 3; N = n * ss; C = N / 2; R = px(self.D / 2) * ss
        img = Image.new('RGBA', (N, N), (0, 0, 0, 0))
        sh = Image.new('L', (N, N), 0); ImageDraw.Draw(sh).ellipse((C - R, C - R + N * 0.03, C + R, C + R + N * 0.03), fill=45 if THEME == 'light' else 110)
        layer = Image.new('RGBA', (N, N), SHADOW + (255,)); layer.putalpha(_blur(sh, px(5) * ss)); img.alpha_composite(layer)
        ImageDraw.Draw(img).ellipse((C - R, C - R, C + R, C + R), fill=BALL)  # 平面单色圆盘
        self.base = img.resize((n, n), Image.LANCZOS)

    def place(self, cx, cy):
        """球心放在 (cx, cy)（物理像素），夹在那块屏的工作区里。"""
        wa = monitor_at(cx, cy)[0]
        if not self.base: self.make_base()
        n = self.base.width; x, y = cx - n // 2, cy - n // 2
        self.x, self.y = min(max(wa.left, x), wa.right - n), min(max(wa.top, y), wa.bottom - n)
        self.w.geometry(f'{n}x{n}+{self.x}+{self.y}'); user32.SetWindowPos(self.hwnd, None, self.x, self.y, n, n, 0x14)

    def show(self):
        if cfg.get('ball'): cx, cy = cfg['ball']
        else:  # 默认贴在主窗口那块屏的右边中间
            wa = monitor_of(self.app.chrome.hwnd)[0]; cx, cy = wa.right, (wa.top + wa.bottom) // 2
        self.place(cx, cy)
        self.visible = True; self.frame(self.app.state, 0.0)
        user32.ShowWindow(self.hwnd, 8); user32.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x13)  # 显示但不激活、置顶

    def hide(self):
        if self.visible: user32.ShowWindow(self.hwnd, 0); self.visible = False

    def frame(self, state, level):
        if not self.visible: return
        t = time.time() - self.t0; self.lv += ((level if state == 'rec' else 0) - self.lv) * 0.35
        n, ss = self.base.width, 3; L = Image.new('RGBA', (n * ss, n * ss), (0, 0, 0, 0))
        paint_bars(L, n * ss / 2, n * ss / 2, px(self.D) * ss * 0.46, state, self.lv, t, self.sm)
        img = self.base.copy(); img.alpha_composite(L.resize((n, n), Image.LANCZOS)); ulw(self.hwnd, img, self.x, self.y)

    def press(self, e): self.start, self.moved = (e.x_root, e.y_root, self.x, self.y), False

    def drag(self, e):
        if not self.start: return
        dx, dy = e.x_root - self.start[0], e.y_root - self.start[1]
        if abs(dx) + abs(dy) > px(4): self.moved = True
        if self.moved:
            self.x, self.y = self.start[2] + dx, self.start[3] + dy
            self.w.geometry(f'+{self.x}+{self.y}'); user32.SetWindowPos(self.hwnd, None, self.x, self.y, 0, 0, 0x15)

    def release(self, e):
        if self.start and not self.moved: self.app.restore()
        elif self.moved:  # 松手：按落在的那块屏重新夹一次；记球心
            n = self.base.width; self.place(self.x + n // 2, self.y + n // 2)
            cfg['ball'] = [self.x + n // 2, self.y + n // 2]; save_cfg(); self.frame(self.app.state, 0.0)
        self.start = None


class Dial:
    """主页中间的圆盘：按住它说话。外圈 60 根刻度随音量伸缩、思考时转圈，中间是 6 根黑色渐变声波条。"""
    def __init__(self, n, cx, cy, rad, hold):
        self.n, self.cx, self.cy, self.rad, self.hold, self.cmd = n, cx, cy, rad, hold, None
        self.visible, self.down, self.photo = True, False, None
        n.btns.append(self)
        self.sm, self.lv, self.tk, self.t0 = [0.0] * 6, 0.0, [0.0] * 60, time.time()

    def contains(self, x, y): return (x - self.cx) ** 2 + (y - self.cy) ** 2 <= self.rad ** 2
    def set_down(self, v): self.down = v

    def make(self):
        r = self.rad; X0, Y0, N = math.floor((self.cx - r) * S), math.floor((self.cy - r) * S), px(2 * r) + 1
        up = self.n.img.crop((X0, Y0, X0 + N, Y0 + N)); dn = up.copy()
        inset(dn, self.cx - r - X0 / S, self.cy - r - Y0 / S, 2 * r, 2 * r, r, d=ELEV * INSET_K)
        self.base, self.N = (up.convert('RGBA'), dn.convert('RGBA')), N
        self.photo = ImageTk.PhotoImage(self.base[0]); self.n.c.create_image(X0, Y0, anchor='nw', image=self.photo)
        self.ox, self.oy = (self.cx - r) * S - X0, (self.cy - r) * S - Y0


    def frame(self, state, level):
        if not self.photo: return
        t, ss = time.time() - self.t0, 2
        N = self.N * ss; u = S * ss; C = (self.rad * S + self.ox) * ss
        L = Image.new('RGBA', (N, N), (0, 0, 0, 0)); d = ImageDraw.Draw(L)
        self.lv += ((level if state == 'rec' else 0) - self.lv) * 0.35
        hot = RED if state == 'error' else INK  # 外圈刻度亮起来的颜色
        for i in range(60):
            if state == 'rec': g = self.lv * (0.55 + 0.45 * math.sin(t * 7 + i * 0.55))
            elif state in ('busy', 'loading'): g = max(0.0, 1 - ((t * (40 if state == 'busy' else 18) - i) % 60) / 14) * (1 if state == 'busy' else 0.6)
            else: g = 0.0
            self.tk[i] += (g - self.tk[i]) * 0.35; g = self.tk[i]
            major = i % 15 == 0; a = i / 60 * math.tau - math.pi / 2; ca, sa = math.cos(a), math.sin(a)
            r1 = (self.rad - 13) * u; r0 = (self.rad - (23 if major else 19) - (9 * g if state == 'rec' else 0)) * u
            col = mix(TICK_MAJ if major else TICK, hot, min(1.0, g * 1.3) if not (state == 'error' and major) else 1)
            d.line((C + ca * r0, C + sa * r0, C + ca * r1, C + sa * r1), fill=col, width=max(1, round((2.2 if major else 1.4) * u)))
        paint_bars(L, C, C, self.rad * 0.82 * u, state, self.lv, t, self.sm)
        out = self.base[self.down].copy(); out.alpha_composite(L.resize((self.N, self.N), Image.BOX)); self.photo.paste(out)


INSET_K = 0.3  # 凹下去的阴影深度 / 凸起的深度（0.5 用户嫌重，2026-11-01）
BTN_W, BTN_H, BTN_GAP = 80, 34, 10  # 窗口里的文字按钮（选项 / 开关 / 加入 / 启动）：一样宽、一样高、间距一样，一排右对齐卡片内边（btn_x）
def btn_x(x, w, i, n): return x + w - 20 - (n - i) * BTN_W - (n - 1 - i) * BTN_GAP  # 卡片 (x, w) 里一排 n 个按钮的第 i 个的左边
ELEV = 5  # 主页所有凸起（卡片、导航、右上角三个图标、候选词按钮）的凸起高度：阴影深度都用它，感觉一样高
NAV = ((33, 140), (185, 140), (337, 30))  # 主页导航一排：历史 / 常用词 / 设置，高 30，间距 12；和顶行一样 33~367：HISTORY 左端对 QUILL，设置圆心 (352,487) 落在窗口右下圆角圆心上（和 × 上下对齐）。试过对齐卡片 20~380，用户又改回来（2026-11-01）
WORDS = {'loading': 'WAKING', 'ready': 'READY', 'rec': 'LISTENING', 'busy': 'THINKING', 'error': 'ERROR'}

class App:
    W, H = 400, 508  # 主画布到导航一排下面 6；卡片顶上的光（约 10 高）要整个落在 wn 里，接缝才不出线；再往下是常用词那块画布（wn），两块的接缝在两排卡片中间的空隙里

    def __init__(self, root):
        self.root = root; root.title(TITLE); root.configure(bg=BG)
        self.chrome = Chrome(root, taskbar=True, R=48)  # 卡片 r28 + 离边 20
        root.protocol('WM_DELETE_WINDOW', quit_app)
        self.state, self.sil_since, self.shown, self.mic = 'loading', time.time(), 0.0, 'ok'
        self.notice_until, self.notice_tag, self.ol_last, self.ol_starting, self.ol_req, self.ol_meta, self.vram = 0.0, None, None, 0.0, 0, None, None
        self.first_shown = False
        self.setup_proc = None  # 正在跑的 setup.ps1（设置里「下载 / 安装 / 修复」）
        self.settings = self.check_win = self.history = self.words = self.pop = None
        self.cur = None  # 当前这句 [原话, 输入的英文, 中文]
        self.waiting = {}  # 英文出了、中文还没出就开始说下一句的那些：编号 → [原话, 英文, None]，中文到了再记
        self.next_look = 0.0  # 下次看系统深浅色 / 主窗口在哪块屏的时间
        self.rebuilding = False
        self.dpi_new = None  # 主窗口跨到的那块屏的缩放（hook_dpi 记，poll 里 rescale）
        self.proxy, self._mons = None, None  # 拖动跨屏时顶替主窗口的替身（Proxy）；这次拖动的屏幕列表（monitors，拖动中缓存）
        root.on_press, root.on_drag, root.on_drop = self.on_press, self.on_drag, self.on_drop  # Neu 拖主窗口时调
        self.pre = None  # 按下时后台备的替身底图（on_press）
        self.build_ui()
        root.after(2500, self.prewarm)
        threading.Thread(target=self.ollama_loop, daemon=True).start()
        threading.Thread(target=self.words_loop, daemon=True).start()
        self.poll()

    SUBS = ('settings', 'check_win', 'history', 'words')

    def build_ui(self):
        """主窗口里的东西 + 浮窗 + 悬浮球。换主题 / 换缩放时 rebuild() 拆掉重来。"""
        root = self.root; root.configure(bg=BG)
        n = self.n = Neu(root, self.W, self.H); n.c.pack()
        # 能点的都是凸起的，凹下去的只放内容。和设置 / 记录窗口一套网格：左右离边 20，标题行一样，第一张卡片顶边 y=92，
        # 卡片之间都隔 20，卡片圆角 28（窗口圆角 48 = 28 + 20）
        n.text(33, 23.5, 'QUILL', 22, INK, family=DISPLAY)  # 22 号（18 在 30 的按钮旁显小）；字心 y=48 = 右上角按钮圆心 = 窗口圆角圆心那条线（截图量：字顶在 y+0.706×字号，大写高 0.811×字号）  # 和 SETTINGS 一样的宽体大字（不加粗，见 HANDOFF §5）
        n.button(223, 33, 30, 30, icon=I_MOON if THEME == 'light' else I_SUN, size=9, d=ELEV, color=ICON_C, cmd=self.toggle_theme)
        n.button(261, 33, 30, 30, icon=I_BALL, size=9, d=ELEV, color=ICON_C, cmd=self.to_ball)   # 缩成悬浮球
        n.button(299, 33, 30, 30, icon=I_MIN, size=9, d=ELEV, color=ICON_C, cmd=self.minimize)
        n.button(337, 33, 30, 30, icon=I_CLOSE, size=9, d=ELEV, color=ICON_C, cmd=quit_app)
        n.raised(20, 92, 360, 360, 28, d=ELEV)                      # 状态卡片（凸起，和设置里的卡片一样）：大字 + 提示 + 刻度和声波条；按住中间那圈说话时那圈凹下去
        self.dots = {}; self.dot = n.c.create_image(0, 0, anchor='center', tags='txt')  # 状态点（PIL 抗锯齿画的圆，Tk 自带的 oval 没有抗锯齿看着不圆）：绿 = 麦克风有输入，黄 = 没声音（待机），红 = 不可用
        self.word = n.text(40, 104, '', 15, INK, family=DISPLAY)  # 104：字的中心和右边 EN / CN 的中心（y=120）对齐（截图量的，109 时低 4.5）  # 左边缘都对在 40：QUILL / READY / HISTORY / 候选词
        self.sub = n.text(200, 416, '', 11, SUB, anchor='n'); n.c.itemconfigure(self.sub, justify='center')  # 提示放圆盘下面居中
        n.raised(200 - 124, 148, 248, 248, 124, d=ELEV, fill=FACE)  # 圆盘本身是凸起的大圆（能点 = 凸起），整页的视觉主角；按住时凹下去
        self.dial = Dial(n, 200, 272, 124, (lambda: eng.start('mouse'), eng.stop))
        # 说哪种语言：一个按钮显示现在的，按一下换下一个（AUTO → EN → CN 循环）；和 READY 同一行、右边对齐卡片内边（367）；50×30 和词卡的加入 / 修改一样大
        self.lang_btn = n.button(317, 105, 50, 30, text=LANGS[cfg['lang']], size=11, color=ICON_C, cmd=self.next_lang)
        (hx, hw), (wx, ww), (sx, sw) = NAV
        n.button(hx, 472, hw, 30, r=15, d=ELEV, cmd=self.open_history)
        n.button(wx, 472, ww, 30, r=15, d=ELEV, cmd=self.edit_words)
        n.button(sx, 472, sw, 30, icon=I_SET, size=9, d=ELEV, color=ICON_C, cmd=self.open_settings)
        self.nav_label(n, hx + hw / 2, I_HIST, 'HISTORY'); self.nav_label(n, wx + ww / 2, I_EDIT, 'WORDS')
        n.commit()
        self.wn = Neu(root, self.W, 122); self.wn.c.pack(); self.build_words()
        self.overlay = Overlay(self); self.ball = Ball(self)
        self.set_state(self.state)

    def rebuild(self, theme, center=None, pos=None, cover=False):
        """换了深浅色或缩放：所有窗口按新的配色 / S 重画，开着的子窗口重新打开。
        换主题时先用 Wipe 把旧画面盖住，重建完它再退场（center 见 Wipe），不闪；换缩放不盖，pos 见 on_drop。"""
        self.rebuilding = True  # 重建里会 update()，跑到 poll → look_around；以前那时 THEME 还是旧的，会嵌套再重建一次，子窗口叠在一起
        t0 = time.perf_counter(); hw = [c.hwnd for c in CHROMES if user32.IsWindowVisible(c.hwnd) and not user32.IsIconic(c.hwnd)]
        try: wipe = Wipe(self, hw, center) if hw and (theme != THEME or cover) else None  # cover：没换主题也盖（切界面语言）
        except Exception: wipe = None; log('换主题动画出错', traceback.format_exc())
        try: self._rebuild(theme, pos, wipe, t0)
        finally:
            self.rebuilding = False
            if wipe:  # 出错也别让旧画面一直盖着
                wipe.pending.clear()
                if not hasattr(wipe, 't0'): wipe.play(t0)

    def _rebuild(self, theme, pos, wipe, t0):
        if wipe:
            wipe.wait('root', self.chrome.hwnd)
            for a in self.SUBS:
                if self.alive(a) and getattr(self, a).w.winfo_viewable(): wipe.wait(a, getattr(self, a).w.chrome.hwnd)
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(self.chrome.hwnd, ctypes.byref(r))
        log(f'界面重建：{THEME} → {theme}，主窗口 {rect(r)}')
        wa = monitor_of(self.chrome.hwnd)[0]  # 重建前它在哪块屏，重建完还放在那块屏
        opened = {}  # 开着的子窗口 → 重建前的位置；缩放没变就原样放回（以前按 SUBS 顺序重新 place_side，顺序变了，用户截图里还叠在一起）
        for a in self.SUBS:
            if self.alive(a) and getattr(self, a).w.winfo_viewable():
                sr = ctypes.wintypes.RECT(); user32.GetWindowRect(getattr(self, a).w.chrome.hwnd, ctypes.byref(sr)); opened[a] = (sr.left, sr.top)
        s0, ball = S, self.ball.visible
        olds = {}  # 有 Wipe 盖着：旧子窗口等轮到它重建时再拆（拆也要时间，别挡在主窗口前面）
        for a in self.SUBS:
            if self.alive(a):
                if wipe: olds[a] = getattr(self, a)
                else: getattr(self, a).w.destroy()
            setattr(self, a, None)
        self.overlay.hide(); self.ball.hide()
        for w in (self.overlay.w, self.ball.w, self.n.c, self.wn.c): w.destroy()
        apply_theme(theme)
        self.build_ui(); self.chrome.geo = None  # 窗口圆角、阴影也按新配色 / 缩放重画
        root = self.root; root.update_idletasks()
        # 一律按重建前的实际位置摆一次（变大了别伸出这块屏）：拖动后 Tk 自己记的位置可能是旧的，
        # 不设的话它重新排版时会把窗口放回那里——拖回左屏缩小后，2 秒后又跳回右屏变大，来回重建（2026-11-01 用户实测）
        if pos: x, y = pos  # 拖动跨屏松手：放在替身的位置（见 on_drop），不夹回屏内
        else:
            x = max(wa.left, min(r.left, wa.right - root.winfo_reqwidth() - px(20))); y = max(wa.top, min(r.top, wa.bottom - root.winfo_reqheight() - px(12)))
        root.geometry(f'+{x}+{y}'); root.update_idletasks()
        user32.GetWindowRect(self.chrome.hwnd, ctypes.byref(r)); log(f'重建后主窗口 {rect(r)}')
        self.chrome.sync()
        if ball: self.ball.show()
        if wipe: sync_chromes(); self.root.update(); wipe.ready('root'); wipe.play(t0)  # 主窗口（含阴影）画好就开始揭开，子窗口边揭边建
        same = abs(S - s0) < 0.01
        # 缩放没变：原位放回，离圆心近的先建（圆边先到）；换了缩放：从右往左开，place_side 把新开的放最左边，保持原来的左右顺序
        order = sorted(opened, key=lambda a: wipe.reach(wipe.pending[a]) if same and wipe and wipe.cs else -opened[a][0])
        for a in order:
            if a in olds: olds.pop(a).w.destroy()
            self._open(a, {'settings': Settings, 'check_win': Checks, 'history': History, 'words': Words}[a], opened[a] if same else None)
            if wipe: sync_chromes(); self.root.update(); wipe.ready(a)
        for o in olds.values(): o.w.destroy()  # 藏着的（预建的）
        log(f'重建用了 {(time.perf_counter() - t0) * 1000:.0f}ms')
        self.root.after(1500, self.prewarm)

    def rescale(self, s):
        """主窗口跨到缩放不同的屏（WM_DPICHANGED，见 hook_dpi）。正拖着：先换成按新缩放的替身（Proxy）跟着走，松手再重建；
        没在拖（比如 Win+Shift+方向键）：立刻按那块屏的缩放重建。两块屏都清晰。说话 / 改错时先不动。"""
        global S
        if self.state not in ('ready', 'loading', 'error'): return
        if self.proxy or any(n.drag for n in (self.n, self.wn)) or abs(s - S) < 0.01: return  # 拖动中由 on_drag 的替身管
        log(f'换缩放 {S} → {s}'); S = s; self.rebuild(THEME)

    def on_press(self):
        """按下要拖主窗口：后台线程截窗口（PrintWindow）、按别的缩放的屏把替身底图都备好。
        以前快到屏幕边才备（截图 20~28ms + 底图 26~40ms），拖着拖着顿一下。"""
        self.pre = None
        if self.state not in ('ready', 'loading', 'error'): return
        self._mons = monitors(); scales = {s for _, s in self._mons if abs(s - S) > 0.01}
        if not scales: return  # 只有一种缩放：不会有替身
        pre = self.pre = {'s0': S, 'imgs': {}}
        def run():
            src = print_window(self.chrome.hwnd)
            if src is None: return
            pre['src'] = src
            for s in scales: pre['imgs'][s] = Proxy.build(self.chrome, src, *src.size, pre['s0'], s)
        threading.Thread(target=run, daemon=True).start()

    def on_drag(self, xr, yr):
        """拖主窗口的每一步（真窗口已按旧大小挪到位）：看它跨进缩放不同的那块屏多少（按面积），碰到边就换成替身，大小跟着比例变。"""
        if self.state not in ('ready', 'loading', 'error'): return
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(self.chrome.hwnd, ctypes.byref(r))
        if self.proxy:  # 有替身就按替身现在显示的大小算（藏着的真窗口还是旧大小，比它大或小）
            p = self.proxy; x, y = p.pos(xr, yr, p.k_cur); r = ctypes.wintypes.RECT(x, y, x + round(p.w0 * p.k_cur), y + round(p.h0 * p.k_cur))
        A = max(1, (r.right - r.left) * (r.bottom - r.top)); m = px(130)  # 离边还有这么远就先把替身备好（备要 55ms，碰到边才备会顿）
        if self._mons is None: self._mons = monitors()
        ov, near, s = max(((max(0, min(r.right, R) - max(r.left, L)) * max(0, min(r.bottom, B) - max(r.top, T)),
                            min(r.right + m, R) > max(r.left - m, L) and min(r.bottom + m, B) > max(r.top - m, T), s)
                           for (L, T, R, B), s in self._mons if abs(s - S) > 0.01), default=(0, False, S))
        if not self.proxy:
            if not near: return
            n = self.n if self.n.drag else self.wn; t = time.perf_counter()
            self.proxy = Proxy(self, n.drag, self.pre); self.proxy.target(s); log(f'快到 {s} 的屏，备好替身（{(time.perf_counter() - t) * 1000:.0f}ms）')
        p = self.proxy
        if near or ov: p.target(s)
        if not ov and not p.shown: return  # 还没碰边：真窗口照常拖，替身先不露面
        p.morph(ov / A, xr, yr)
        if not getattr(self.chrome, 'hidden', False): self.root.attributes('-alpha', 0.0); self.chrome.hidden = True; self.chrome.sync()  # 替身露面之后才藏真窗口，先藏会空一下（闪）

    def on_drop(self):
        """松手：有替身就按落点（跨过去过半算那块屏）的缩放、替身的位置重建主窗口（替身盖着，看不到重建），再淡出替身。"""
        self._mons, self.pre = None, None; p = self.proxy
        if not p: return
        if not p.shown: self.proxy = None; p.hide(); return  # 备好了但没碰边：真窗口一直在，什么都不用做
        def done():
            global S
            k, s = (p.k, p.s) if p.f >= 0.5 else (1.0, S)
            pt = ctypes.wintypes.POINT(); user32.GetCursorPos(ctypes.byref(pt)); x, y = p.pos(pt.x, pt.y, k)
            log('松手', (pt.x, pt.y), p.off, round(p.f, 2), round(k, 3), (x, y))
            self.proxy = None; t = time.perf_counter()
            if abs(s - S) > 0.01: S = s; self.rebuild(THEME, pos=(x, y))
            else: self.root.geometry(f'+{x}+{y}')
            # 重建完才放出阴影：重建里建浮窗 / 悬浮球会 update()，跑到 poll 的 sync_chromes，这时真窗口还是旧大小，
            # 阴影窗口（圆角深底）按旧大小露出来，比替身大的那圈闪一下黑（大屏拖到小屏时，2026-11-01 截屏测到）
            self.chrome.clip()  # 先裁圆角再显示：阴影藏着时 sync 不动它，不裁的话直角会从替身透明的圆角外露出来（闪）
            self.root.attributes('-alpha', 1.0); self.root.update()
            for _ in range(2): ctypes.windll.dwmapi.DwmFlush()  # 等真窗口真的合成上屏（在替身下面）再动替身：不等会空一下（闪）
            p.load(p.body(k))  # 先备好（预乘大图要几十毫秒），下面放出阴影和换替身紧挨着，落在同一帧
            self.chrome.hidden = False; self.chrome.sync(); p.fade(x, y)
            log(f'松手重建用了 {(time.perf_counter() - t) * 1000:.0f}ms')
        self.root.after(0, done)  # 别在画布自己的松手事件里拆画布

    def hook_dpi(self):
        """接主窗口的 WM_DPICHANGED：Windows 在窗口大半跨进另一块屏的那一刻发，比每秒轮询及时（以前轮询，拖过去一两秒后才跳）。"""
        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, _vp, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_size_t)
        cc = ctypes.windll.comctl32
        cc.DefSubclassProc.restype, cc.DefSubclassProc.argtypes = ctypes.c_ssize_t, [_vp, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        cc.SetWindowSubclass.restype, cc.SetWindowSubclass.argtypes = ctypes.c_int, [_vp, proc, ctypes.c_size_t, ctypes.c_size_t]
        def on_msg(h, msg, wp, lp, uid, data):
            if msg == 0x02E0:  # WM_DPICHANGED：低 16 位是新 DPI；不交给默认处理（它会按建议尺寸拉伸窗口），重建时自己定
                self.dpi_new = (wp & 0xFFFF) / 96; return 0  # 这里不能碰 Tk（在 Tk 自己的消息处理里，调 after 会崩），poll 来取
            return cc.DefSubclassProc(h, msg, wp, lp)
        self._dpi_proc = proc(on_msg)  # 留着引用，被回收会崩
        cc.SetWindowSubclass(self.chrome.hwnd, self._dpi_proc, 1, 0)

    def toggle_theme(self):
        """手动切深 / 浅色，记进设置；切到和系统一样时清掉，回到跟随系统。说话 / 改错时不切。"""
        if self.state not in ('ready', 'loading', 'error') or self.rebuilding: return
        cfg.pop('theme', None)
        want = 'dark' if THEME == 'light' else 'light'
        if want != system_theme(): cfg['theme'] = want
        save_cfg()
        c = self.n.c; center = (c.winfo_rootx() + px(238), c.winfo_rooty() + px(48))  # 新配色从这个按钮的圆心扩出去
        self.rebuilding = True  # cfg 已经是新主题：别让 look_around 抢先 / 在重建里再嵌套一次重建
        self.root.after(10, lambda: self.rebuild(want, center))  # 等这次点击处理完再拆按钮

    def look_around(self):
        """每秒看一次：系统深浅色变了就 rebuild()。正在说话 / 改错、按着鼠标时先不动。"""
        if time.time() < self.next_look: return
        self.next_look = time.time() + 1
        theme = system_theme()
        if theme == THEME or self.rebuilding or self.state not in ('ready', 'loading', 'error') or self.overlay.visible or key_down(0x01): return
        self.rebuild(theme)

    def nav_label(self, n, cx, icon, label):
        """导航按钮里的字：图标 + 宽体小标题，一起在按钮里居中；图标和文字的垂直中心对齐（HIST_DY 实测补偿）。"""
        fi, ft = fnt(11, family=ICON), fnt(11, family=DISPLAY); gap = px(6)
        x0 = px(cx) - (fi.measure(icon) + gap + ft.measure(label)) / 2
        n.c.create_text(x0, px(487) + HIST_DY + NAV_DY, text=icon, font=fi, fill=ICON_C, anchor='w', tags='txt')
        n.c.create_text(x0 + fi.measure(icon) + gap, px(487) + NAV_DY, text=label, font=ft, fill=INK, anchor='w', tags='txt')  # 宽体字和 READY 同色

    # 子窗口
    def _open(self, attr, cls, at=None):
        """子窗口第一次打开时建好；关掉只是藏起来，再开直接显示（不用重画，不卡）。at：放在这个位置（rebuild 放回原处），不排。"""
        w = getattr(self, attr)
        if not (w and w.w.winfo_exists()): w = cls(self); setattr(self, attr, w)
        if getattr(w, 'dirty', False): w.dirty = False; w.build()
        if not w.w.winfo_viewable():
            if at: w.w.geometry('+%d+%d' % at)
            else: place_side(self, w.w, w.n.w)
            w.w.deiconify(); w.w.update_idletasks(); w.w.chrome.sync()  # 马上生效：接着开下一个时 place_side 要读到它的位置和宽度
        w.w.lift()

    def first_run(self):
        """启动后看一眼：有缺的东西（红 / 橙）就打开设置（最上面两张卡片是识别模型和改错服务），每次启动最多一次。"""
        if self.ol_last is None: return self.root.after(3000, self.first_run)
        if any(lv in ('fail', 'warn') for lv, _, _ in readiness(self.ol_last)): log('有缺的东西，打开设置'); self.open_settings()

    def prewarm(self):
        """启动后先把设置、记录窗口在后台建好（藏着），第一次点开也不卡。"""
        Wipe.spare = Wipe.spare or Wipe.make(self.root)  # 换主题盖的窗口（便宜，先建）
        for attr, cls in (('settings', Settings), ('history', History), ('words', Words)):  # 一次只建一个（各 ~120ms），三个连着建会卡一下
            if not self.alive(attr): setattr(self, attr, cls(self)); return self.root.after(300, self.prewarm)
        # 别的缩放的屏：主窗口拖过去时替身（Proxy）要的窗口和阴影图先备好
        Proxy.window(self.root)
        r = ctypes.wintypes.RECT(); user32.GetWindowRect(self.chrome.hwnd, ctypes.byref(r)); w, hh = r.right - r.left, r.bottom - r.top
        for s in {round(s, 2) for _, s in monitors()} - {round(S, 2)}:
            k = max(1.0, s / S); self.chrome.frame_img(round(w * k), round(hh * k), S * k)  # 和 Proxy.target 画底图用的一样

    def open_settings(self): self._open('settings', Settings)
    def open_checks(self): self._open('check_win', Checks)
    def open_history(self): self._open('history', History)
    def alive(self, attr):
        w = getattr(self, attr)
        return w if w and w.w.winfo_exists() else None

    def minimize(self): user32.ShowWindow(self.chrome.hwnd, 6)

    def to_ball(self):
        """主窗口藏起来，换成屏幕边上的悬浮球。"""
        self.root.withdraw(); self.ball.show()

    def restore(self):
        self.ball.hide(); self.root.deiconify(); self.root.lift(); self.root.focus_force(); self.chrome.sync()

    def run_setup(self, youdao=False):
        """设置里「下载 / 安装 / 修复」：黑框 PowerShell 里跑 setup.ps1，跑完自动重新检查。"""
        if self.setup_proc: return
        script = HERE / 'tools/setup_youdao.ps1' if youdao else SETUP_PS1
        if not script.exists(): return notify(L('找不到安装脚本，请重新下载 Quill。', 'Setup script not found. Please download Quill again.'), 'err')
        cmd = "& '" + str(script).replace("'", "''") + "'; Read-Host 'Finished. Press Enter to close this window'"
        self.setup_proc = subprocess.Popen(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', cmd], cwd=HERE, creationflags=0x10)  # 新黑框
        log('运行 setup.ps1'); self.refresh_settings(); self.root.after(1500, self.watch_setup)

    def watch_setup(self):
        if self.setup_proc.poll() is None: return self.root.after(1500, self.watch_setup)
        self.setup_proc = None
        log('setup.ps1 结束，重新检查'); reset_ollama_retry()  # 能补救的当场补上（Whisper 重新载入，Ollama 重新试），不用重启 Quill
        threading.Thread(target=eng.reconcile, kwargs={'retry': True}, daemon=True).start()
        post('mode'); self.refresh_settings()

    def refresh_settings(self):
        for a in ('settings', 'pop'):
            if self.alive(a): getattr(self, a).build()

    def build_words(self):
        """主页最下面的常用词卡片：标题 + 灰字词表，整张卡片能点（打开常用词窗口，CardBtn）；Quill 从记录里找到可能听错的词时，
        下面多一行「听到 → 正确写法」+ 加入 / 忽略（右对齐卡片内边）和一行灰字例句（以听到的词为中心截取，excerpt），最下面一行左「说过 N 次」右「还有 N 条」，最多 3 条，处理完补上下一条。
        卡片变高窗口跟着变高（Chrome.sync 会重画圆角和阴影）。"""
        wn = self.wn; sugs = word_sugs(); x, y, w = 33, 14, 334  # 没有卡片框，字直接放在窗口底色上：左右和 QUILL 字 / 右上角关闭按钮对齐 33~367（2026-11-01 用户画线定的；20 太挤，40 太收）
        show = sugs[:1]; extra = len(sugs) - 1  # 只显示第一条，其余写「还有 N 条」，点卡片进常用词窗口；没有候选就没有这张卡片
        f12, f11 = fnt(12), fnt(11); lh12, lh11 = f12.metrics('linespace') / S, f11.metrics('linespace') / S
        # 「听到 → 正确写法」一行（听到的灰字、正确写法黑字），放不下各自截断；下面一行灰字例句
        # 截断按固定 200% 的字号量（ref_fnt），不按当前缩放：不同缩放下字宽不完全成比例，拖到别的屏重建后截出来的字会多几个 / 少几个，松手那一下看着抖
        r12, r11 = ref_fnt(12), ref_fnt(11); room = (w - 154) * 2; rows = []
        for hd, c, k, src in show:
            ht = fit(hd, r12, room // 2); rows.append(([ht, fit(f'→ {c}', r12, room - r12.measure(ht + ' '))], [excerpt(src, hd, r11, w * 2)]))
        BH = 30  # 按钮高，和主页其他按钮一样（叉是 30 的圆，和设置按钮一样大）；文字块（可能折成两行）和按钮组在 m 高的格子里各自垂直居中
        mm = [BH for a, b in rows]
        rh = [m + 12 + len(b) * lh11 + 16 for (a, b), m in zip(rows, mm)]  # 一行 = 格子 + 灰字 + 16 间距（分隔线画在间距正中）
        h = round(sum(rh) + 4 + 18) if show else 0; H = y + h + 20 if show else 27  # 没有卡片时导航下面留 33（主画布已有 6）：和顶上一样，按钮圆心离窗口边 48 = 窗口圆角，同心
        wn.reset(H); wn.c.configure(height=px(H))
        for nx, nw in NAV: wn.raised(nx, 472 - self.H, nw, 30, 15, d=ELEV, fill=FACE)  # 上面三个导航按钮的阴影伸过来
        if not show: wn.commit(); return
        down = wn.img.copy()  # 试验：候选词不要卡片框，直接放在窗口底色上（点这一块仍打开常用词窗口，按下时没有凹陷效果）；想要框回来：inset(down, x, y, w, h, 28, 5) + wn.raised(x, y, w, h, 28, d=7)
        wn.text(x, y + h - 30, L(f'说过 {show[0][2]} 次', f'Heard {show[0][2]} times'), 11, SUB)  # 最下面一行：左次数、右「还有 N 条」
        if extra > 0: wn.text(x + w, y + h - 30, L(f'还有 {extra} 条', f'{extra} more'), 11, SUB, anchor='ne')
        ry = y  # 按钮顶边离导航一排 20（主画布到 508 + y 14 = 522 = 502 + 20），和卡片之间的间距一样
        for i, ((hd, c, k, src), (a, b), r, m) in enumerate(zip(show, rows, rh, mm)):
            if i: wn.c.create_line(px(x), px(ry - 8), px(x + w), px(ry - 8), fill=RULE, width=1)
            ty = ry + (m - lh12) / 2; wn.text(x, ty, a[0], 12, SUB); wn.text(x + f12.measure(a[0] + ' ') / S, ty, a[1], 12, TEXT)
            for bx, bw, t, fn in ((BH + 112, 50, L('加入', 'ADD'), self.add_word), (BH + 56, 50, L('修改', 'EDIT'), self.fix_word)):  # 两列等宽 50、间距 6
                wn.button(x + w - bx, ry + (m - BH) / 2, bw, BH, text=t, size=11, d=ELEV, color=ICON_C, cmd=lambda fn=fn, hd=hd, c=c: fn(hd, c))
            wn.button(x + w - BH, ry + (m - BH) / 2, BH, BH, icon=I_CLOSE, size=8, d=ELEV, color=ICON_C, cmd=lambda hd=hd, c=c: self.ignore_word(hd, c))  # 忽略 = 一个叉（圆），右边缘 = 卡片内边 20
            wn.text(x, ry + m + 12, '\n'.join(b), 11, SUB)  # 灰字和上面的文字同一左边缘
            ry += r
        for b in wn.btns: b.draw(down, *b.box[:2], False)
        wn.commit(); wn.btns.insert(0, CardBtn(wn, (x, y, w, h), down, self.edit_words))  # 点卡片任何地方 = 打开常用词窗口

    def edit_words(self): self._open('words', Words)
    open_words = edit_words  # 截图测试 --show=words 用

    def add_word(self, heard, term):
        """候选词「加入」：词表里已有这个正确写法就接在那一行后面，没有就加一行。"""
        lines = Words.lines()
        for i, ln in enumerate(lines):
            t, _, alts = ln.replace('：', ':').partition(':')
            if not ln.startswith('#') and t.strip().lower() == term.lower():
                lines[i] = f'{t.strip()}: {alts.strip()}, {heard}' if alts.strip() else f'{t.strip()}: {heard}'; break
        else: lines.append(f'{term}: {heard}')
        try: WORDS_FILE.write_text('\n'.join(lines) + '\n', encoding='utf-8'); log(f'常用词加入：{term}: {heard}')
        except Exception: log('写常用词失败', traceback.format_exc())
        self.words_changed()

    def fix_word(self, heard, term):
        """候选词「修改」：打开常用词窗口，输入框里预填「建议写法: 听到的」，用户把冒号前改成对的（如 Dongdaqiao / 东大桥），Enter 就按他写的加入。"""
        self._open('words', Words); ws = self.words
        ws.editing = None; ws.ent.delete(0, 'end'); ws.ent.insert(0, f'{term}: {heard}')
        ws.build(keep=True); ws.focus(); ws.ent.selection_range(0, len(term)); ws.ent.icursor(len(term))

    def ignore_word(self, heard, term):
        with scan_lock: st = scan_load(); st['ignored'].append(f'{heard.lower()}\t{term}'); scan_save(st)
        self.words_changed()

    def words_changed(self):
        self.build_words()
        if self.alive('words'): self.words.build(keep=True)

    def set_key(self, vk):
        cfg['hotkey'] = vk; save_cfg(); log('快捷键改为', key_name(vk)); self.refresh_sub()

    def next_lang(self):
        order = list(LANGS); self.set_lang(order[(order.index(cfg['lang']) + 1) % len(order)])

    def set_lang(self, lang):
        """主页 AUTO / EN / CN：切换说哪种语言（Whisper 按 language=en / zh 认；auto 先按中文认，认出来没有汉字就当英文）。"""
        if cfg['lang'] == lang: return
        cfg['lang'] = lang; save_cfg(); log('说话语言：', lang)
        self.lang_btn.set(text=LANGS[lang])
        threading.Thread(target=llm_hello, daemon=True).start()  # 两种语言的提示词不一样：先用新提示词跑一次，切完说的第一句不慢
        if self.state in ('loading', 'ready', 'error'): self.set_state(eng.idle_state())

    def sub_text(self):
        return {'loading': 'Initializing...', 'ready': L(f'按住「{key_name(cfg["hotkey"])}」或按住中间这一圈', f'Hold {key_name(cfg["hotkey"])} or press and hold the dial'),
                'rec': L('说完松开', 'Let go when you finish'), 'busy': L('改语病 + 翻译，几秒钟', 'Cleaning up + translating, a few seconds'), 'error': eng.load_error}[self.state]

    def refresh_sub(self):
        if time.time() < self.notice_until: return
        self.notice_tag = None
        self.n.c.itemconfigure(self.sub, text=fit(self.sub_text(), fnt(11), px(312), 2), fill=SUB)

    def show_notice(self, text, level, tag=None):
        self.notice_until, self.notice_tag = time.time() + 15, tag
        self.n.c.itemconfigure(self.sub, text=fit(text, fnt(11), px(312), 2), fill={'err': RED, 'ok': GREEN}.get(level, ORANGE))
        self.root.after(15100, self.refresh_sub)

    def update_dot(self):
        """READY 右边的状态点：红 = 出错 / 麦克风没打开，橙 = 改错服务（Ollama）没起来、说的话会原样输出，
        黄 = 麦克风 10 秒没声音（待机），绿 = 正常有输入。"""
        c = self.n.c; x0, y0, x1, y1 = c.bbox(self.word); cy = px(119)  # READY 字的墨迹中心是 120（截屏量的，和 EN / CN 同一条线）；正对 120 用户看着偏下，视觉上提 1
        col = (RED if self.state == 'error' or self.mic == 'off' else ORANGE if self.ol_last in ('down', 'no_model')
               else YELLOW if self.mic == 'silent' else GREEN)
        if col not in self.dots:
            n = px(6) + 2; ss = 8; im = Image.new('RGBA', (n * ss, n * ss), (0, 0, 0, 0))
            ImageDraw.Draw(im).ellipse((ss, ss, (n - 1) * ss, (n - 1) * ss), fill=col)
            self.dots[col] = ImageTk.PhotoImage(im.resize((n, n), Image.LANCZOS))
        c.coords(self.dot, x1 + px(8), cy); c.itemconfigure(self.dot, image=self.dots[col])  # 点离字墨迹约 8（原来 15，用户嫌远）

    def set_state(self, s, toast=False):
        self.state = s
        self.n.c.itemconfigure(self.word, text=WORDS[s], fill=RED if s == 'error' else INK)
        self.refresh_sub(); self.update_dot()
        if s == 'rec': self.overlay.listen(toast)
        if s == 'busy': self.overlay.think('')
        if s == 'error': self.show_notice(eng.load_error, 'err')

    def finish(self):
        """英文和中文都有了：记下来。"""
        if not (self.cur and self.cur[1] is not None and self.cur[2] is not None): return
        self.record(*self.cur); self.cur = None

    def park(self):
        """新的一句要占 cur 了：上一句英文已经输入、中文还在出，先挂起来，中文到了照样记进记录（以前直接被盖掉，记录里少一句）。"""
        if self.cur and self.cur[1] is not None and self.cur[2] is None: self.waiting[self.cur_no] = self.cur

    def record(self, raw, fixed, zh):
        save_history(raw, fixed, zh)
        h = self.alive('history')
        if h:  # 藏着的记录窗口先记一下，打开时再重画
            if h.w.winfo_viewable(): h.build()
            else: h.dirty = True

    def ollama_loop(self):
        while True:
            ollama_wake.clear()
            loop_gen = ollama_snapshot()['gen']
            st = ollama_status()
            if st == 'down':
                st = ensure_ollama()  # 没开就自己拉起，不用用户管
            else:
                with ollama_lock:
                    ollama_owned[0] = True
                    ollama_state.update(fails=0, next_at=0.0, delay=0, tripped=False, starting=False)
            v = llm_vram() if st == 'ok' else None
            if v != self.vram: self.vram = v; post('vram')
            snap = ollama_snapshot(); snap['loop_gen'] = loop_gen
            post('ollama', st, snap); eng.reconcile()
            ollama_wake.wait(ollama_poll_delay())

    def idle(self):
        """闲着：没在说话 / 改错，2 分钟内没说过话，改错服务正常且在显卡上（CPU 上一批要十几秒，会挡住下一句）。"""
        return self.state == 'ready' and time.time() - last_llm[0] > 120 and self.ol_last == 'ok' and llm_opts()[1]

    def words_loop(self):
        """每 5 分钟看一次：距上次扫满一天、闲着，就扫新记录找可能听错的词。每批约 0.5~3 秒，用户一开始说话就停，下次接着扫。"""
        time.sleep(120)
        while True:
            st = scan_load()
            if cfg.get('hist', True) and time.time() - st['at'] > 86400 and self.idle():
                new = [e for e in said_lines(hist_blocks()) if e[0] >= st['done']]  # 记录时间只到分钟：用 >，和上次最后一句同一分钟后说的就永远扫不到；重扫那几句无妨（候选 setdefault）
                try:
                    for part in scan_batches(new, key=lambda e: e[1]):
                        if not self.idle(): break
                        for h, c, src in find_candidates([t for _, t in part]): st['cands'].setdefault(f'{h.lower()}\t{c}', [h, c, src])
                        st['done'] = part[-1][0]
                    else: st['at'] = time.time()
                except Exception as e: log('找候选词失败，1 小时后再试：', repr(e)); st['at'] = time.time() - 86400 + 3600  # 别每 5 分钟重试一次（每次最多占模型 60 秒）
                with scan_lock: st['ignored'] = scan_load()['ignored']; scan_save(st)  # 扫的时候用户可能点了「忽略」，别用开扫前读的盖掉
                if st['at'] > time.time() - 60: log(f'找候选词：扫了 {len(new)} 句，{len(word_sugs())} 个待确认'); post('words')
            time.sleep(300)

    def poll(self):
        try:
            while not ui.empty(): self.handle(*ui.get())
        except Exception:
            log('界面出错', traceback.format_exc())
        p, eng.peak = eng.peak, 0.0
        v = min(1.0, (p / 0.4) ** 0.5); self.shown = max(v, self.shown * 0.82)
        if p > 0.0003: self.sil_since = time.time()
        mic = 'off' if eng.tried and eng.stream is None else 'silent' if time.time() - self.sil_since > 10 else 'ok'  # 还没开过麦克风时不算「没打开」
        if mic != self.mic:
            self.mic = mic
            self.update_dot()
        if not (self.proxy and self.proxy.shown): self.dial.frame(self.state, self.shown)  # 替身顶着时真窗口藏着，不画（一帧最多 20ms，挤得拖动一卡一卡）
        for a in ('settings', 'pop'):
            if self.alive(a): getattr(self, a).tick(self.shown, mic)
        sync_chromes()
        if self.dpi_new: s, self.dpi_new = self.dpi_new, None; self.rescale(s)  # hook_dpi 收到的换屏
        self.look_around()
        self.overlay.frame(self.shown)
        if self.ball.visible:
            if user32.IsWindowVisible(self.chrome.hwnd): self.ball.hide()  # 别处把主窗口叫出来了（比如再双击图标）
            else: self.ball.frame(self.state, self.shown)
        self.root.after(33, self.poll)

    def handle(self, kind, *a):
        if kind == 'state': self.set_state(a[0], *a[1:])
        elif kind == 'words': self.build_words()  # 找到新的可能听错的词：放在主页常用词卡片里
        elif kind == 'notice':
            text, level, toast = a[:3]; tag = a[3] if len(a) > 3 else None
            self.show_notice(text, level, tag=tag)
            if toast: self.overlay.notice(text, level)
        elif kind == 'mic_bad': self.sil_since = 0
        elif kind == 'live': self.overlay.live(*a)
        elif kind == 'thinking': self.overlay.think(a[0])
        elif kind == 'fixed':
            self.cur_no, raw, fixed, by_key, unfixed = a; self.park(); self.cur = [raw, fixed, None]; self.overlay.result(raw, fixed, None, by_key, unfixed)
            if not by_key: self.show_notice(L('已复制到剪贴板，去要输入的地方按 Ctrl+V。', 'Copied. Click where you want the text and press Ctrl+V.'), 'ok')
        elif kind == 'zh':
            n, zh = a
            if self.cur and self.cur_no == n: self.cur[2] = zh; self.overlay.set_zh(zh); self.finish()
            elif n in self.waiting: w = self.waiting.pop(n); self.record(w[0], w[1], zh)
        elif kind == 'ollama':
            st = a[0]
            snap = a[1] if len(a) > 1 else ollama_snapshot()
            meta = (st, snap['fails'], snap['delay'], snap['tripped'])
            if st != 'down' or snap.get('loop_gen', snap['gen']) >= self.ol_req:
                if self.ol_starting: self.ol_starting = 0.0; self.ol_meta = None
            if st != self.ol_last:
                log('改错服务：', st)
                if st == 'down' and time.time() - self.ol_starting > 30 and not snap['tripped']:
                    self.show_notice(L('改错服务没开，正在自动重试（也可去设置里点「重试」）。', 'Cleanup service is off; retrying automatically (or click Retry in Settings).'), 'warn', tag='ollama')
                elif st == 'ok' and self.ol_last == 'down' and self.notice_tag == 'ollama':
                    self.notice_until, self.notice_tag = 0.0, None; self.refresh_sub()
            changed, meta_changed = st != self.ol_last, meta != self.ol_meta
            self.ol_last, self.ol_meta = st, meta
            if changed or meta_changed: self.refresh_settings()
            if changed: self.update_dot()
        elif kind == 'vram': self.refresh_settings()
        elif kind == 'key_recorded':
            if self.alive('settings'): self.settings.key_recorded(a[0])
        elif kind == 'mode':  # Whisper 载完 / 载不了：第一次启动有缺的东西就自己打开设置
            self.refresh_sub(); self.refresh_settings()
            if not self.first_shown: self.first_shown = True; self.root.after(5000, self.first_run)
        elif kind == 'check' and self.alive('check_win'): self.check_win.update(*a)
        elif kind == 'checks_done' and self.alive('check_win'): self.check_win.done(a[0])


class Settings:
    """设置窗口：识别模型 / 麦克风 / 快捷键 / 说中文时 / 改错服务 / 界面语言 六块卡片。"""
    W = 400
    ZH_OUTS = (('en', ('出英文', 'ENGLISH'), ''), ('zh', ('出中文', 'CHINESE'), ''))  # 出中文：删掉口头禅 / 重复 / 改口，不翻译

    def __init__(self, app):
        self.app, self.recording = app, False
        self.tip_state, self.editing_keep, self.ol_info = 'ok', False, None
        self.Wd = self.W
        self.w = sub_window(app, '设置', self.Wd)
        self.n = Neu(self.w, self.Wd, 600); self.n.c.pack()
        self.keep_ent = e = tk.Entry(self.n.c, bd=0, relief='flat', highlightthickness=0, bg=INSET, fg=TEXT, insertbackground=TEXT, font=fnt(12), justify='center')
        e.bind('<Return>', lambda _: self.save_keep()); e.bind('<Escape>', lambda _: (setattr(self, 'editing_keep', False), self.build()))
        self.build()
        self.w.bind('<MouseWheel>', lambda e: self.scroll(-int(e.delta / 120) * 3))

    # 每一块：先算高度（要先画卡片底再画内容），返回 (高度, 画法)
    def sec_asr(self, n, x, y, w, draw):
        st = eng.wh_state
        h = 110 if st in ('ok', 'loading') else 162
        if not draw: return h
        self.label(n, x, y, w, h, L('识别模型', 'Speech model'))
        status = active_asr() if st == 'ok' else L('载入中…', 'Loading…') if st == 'loading' else L('未就绪', 'Unavailable')
        self.header_status(n, x, y, w, status, {'ok': GREEN, 'loading': ORANGE}.get(st, RED))
        width = (w - 60) / 3
        for i, (key, text) in enumerate((('auto', L('自动', 'Auto')), ('youdao', L('有道', 'Youdao')), ('whisper', 'Whisper'))):
            n.button(x + 20 + i * (width + 10), y + 56, width, BTN_H, text=text, size=12,
                     on=cfg.get('asr', 'auto') == key, cmd=lambda key=key: self.set_asr(key))
        if st not in ('ok', 'loading'):
            _, info, act = readiness(self.app.ol_last)[0]
            n.text(x + 20, y + 114, info, 11, SUB, width=w - (135 if act else 40), lines=2)
            if act:
                n.button(btn_x(x, w, 0, 1), y + 108, BTN_W, BTN_H, text=act, size=12,
                         cmd=lambda: self.app.run_setup(youdao=cfg.get('asr') == 'youdao'))
        return h

    def set_asr(self, key):
        cfg['asr'] = key; save_cfg()
        self.app.refresh_settings()
        threading.Thread(target=eng.reconcile, kwargs={'retry': True}, daemon=True).start()

    def sec_mic(self, n, x, y, w, draw):
        devs = [L('系统默认', 'System default')] + eng.devices(); cur = cfg['device'] if cfg['device'] in devs else devs[0]
        dev_y = y + 56; h = dev_y + len(devs) * 44 + 10 - y  # 音量条放在标题那行右边，设置一页放得下不用滚
        if not draw: return h
        self.label(n, x, y, w, h, L('麦克风', 'Microphone'))
        for i, name in enumerate(devs):
            on = name == cur
            n.button(x + 20, dev_y + i * 44, w - 40, BTN_H, r=BTN_H / 2, text=name, icon=I_OK if on else '', size=12, on=on, align='left', cmd=lambda name=name: self.pick_dev(name))
        self.bar = None
        if self.tip_state != 'ok':  # 出问题时标题行右边换成一句橙 / 红字（不画音量条）；正常时不放字，黑条会跳就是好的
            text, color = {'silent': (L('10 秒没声音 · 静音键常是 F4', 'No sound for 10 s · mute key is often F4'), ORANGE), 'off': (L('打不开：换一个设备', "Can't open: pick another device"), RED)}[self.tip_state]
            n.text(x + w - 20, y + 25, text, 11, color, anchor='ne', width=w - 110, lines=1)
            return h
        track_y = y + 28; n.inset(x + 100, track_y, w - 120, 10, 5, d=2.5)
        self.bar_x, self.bar_w = x + 106, w - 132
        self.bar = n.c.create_line(px(self.bar_x), px(track_y + 5), px(self.bar_x), px(track_y + 5), width=px(4), fill=INK, capstyle='round')
        return h

    def sec_ol(self, n, x, y, w, draw):
        h = 192  # 标题行（右边状态点；缺东西 / 没运行时状态字左移，右边一个按钮）+ 一行说明（模型 · 在哪跑 · 占多少显存）+ 改错模型一排 + 释放显存时间一排
        if not draw: return h
        self.ol_info = None
        app = self.app; st = app.ol_last; snap = ollama_snapshot()
        if st == 'down' and time.time() - app.ol_starting < 30: st = 'starting'
        self.label(n, x, y, w, h, L('改错服务', 'Cleanup'))
        act = readiness(st)[1][2]  # 没装 Ollama / 缺改错模型：右边换成跑 setup.ps1 的按钮
        if not ollama_installed(): st = 'none'
        elif st == 'down':
            st = 'tripped' if snap['tripped'] else 'retrying' if snap['fails'] > 0 else 'down'
        text, color = {'none': (L('没装 Ollama', 'No Ollama'), RED), 'ok': (L('正常', 'Running'), GREEN), 'no_model': (L(f'缺少 {LLM_MODEL}', f'Missing {LLM_MODEL}'), RED),
                       'down': (L('没有运行', 'Not running'), ORANGE), 'retrying': (L('重试中', 'Retrying'), ORANGE),
                       'tripped': (L('启动失败', 'Start failed'), RED), 'starting': (L('启动中…', 'Starting…'), ORANGE),
                       None: (L('检查中…', 'Checking…'), SUB)}[st]
        bx = btn_x(x, w, 0, 1)
        if act or st in ('down', 'retrying', 'tripped'):
            btn_text = L('进行中', 'RUNNING…') if act and app.setup_proc else act or (L('重试', 'RETRY') if st in ('retrying', 'tripped') else L('启动', 'START'))
            n.button(bx, y + 14, BTN_W, BTN_H, text=btn_text, size=12,
                     color=SUB if act and app.setup_proc else TEXT, cmd=app.run_setup if act else self.start_ol)
            n.text(bx - 12, y + 14 + BTN_H / 2 - ink_up(text, 12), '● ' + text, 12, color, anchor='e')
        else: self.header_status(n, x, y, w, text, color)
        on_gpu, v = llm_opts()[1], app.vram
        if st == 'retrying':
            info = ol_retry_info(snap)
        elif st == 'tripped':
            info = L(f'连续启动失败 {snap["fails"]} 次，已暂停自动重试，请点重试',
                     f'Start failed {snap["fails"]}×; auto-retry paused — click Retry')
        else:
            info = f'{LLM_MODEL} · ' + (L('显卡', 'GPU') if on_gpu else 'CPU' + (L('（显卡慢，暂时换）', ' (GPU slow, for now)') if LLM_GPU_LAYERS else ''))
            if v is not None: info += L(f' · 占显存 {v} GB', f' · {v} GB VRAM') if v else L(' · 已释放显存', ' · unloaded')
            if llm_stat: info += L(f' · 上一句 {llm_stat["secs"]:.1f} 秒', f' · last {llm_stat["secs"]:.1f} s')
        tid = n.text(x + 20, y + 56, info, 11, SUB, width=w - 40, lines=1)
        if st == 'retrying': self.ol_info = (tid, w - 40, info)
        self.row_label(n, x, y + 86, L('改错模型', 'Model'))
        for i, (k, name) in enumerate(LLM_MODELS):
            n.button(btn_x(x, w, i, 2), y + 86, BTN_W, BTN_H, text=L(*name), size=12, on=k == LLM_MODEL, cmd=lambda k=k: self.set_llm(k))
        self.row_label(n, x, y + 138, L('释放显存时间', 'Free GPU after'))
        keep, mins = cfg.get('keep', '2m'), keep_minutes()
        if self.editing_keep:  # 点了时间按钮：原地换成凹下去的输入框，打分钟数回车
            n.inset(btn_x(x, w, 0, 2), y + 138, BTN_W, BTN_H, BTN_H / 2, d=ELEV * INSET_K)
            n.c.create_window(px(btn_x(x, w, 0, 2) + BTN_W / 2), px(y + 138 + BTN_H / 2), window=self.keep_ent, width=px(BTN_W - 24))
        else: n.button(btn_x(x, w, 0, 2), y + 138, BTN_W, BTN_H, text=L(f'{mins} 分钟', f'{mins} MIN'), size=12, on=keep != -1, cmd=self.edit_keep)
        n.button(btn_x(x, w, 1, 2), y + 138, BTN_W, BTN_H, text=L('不释放', 'NEVER'), size=12, on=keep == -1, cmd=lambda: self.set_keep(-1))
        return h

    ROWS = 4  # 合起来那张卡片：快捷键 / 说中文时 / 浮窗位置 / 界面语言，每排一个标题 + 右对齐的按钮

    def sec_misc(self, n, x, y, w, draw):
        h = 14 + Settings.ROWS * BTN_H + (Settings.ROWS - 1) * 18 + 14
        if not draw: return h
        n.raised(x, y, w, h, 28, d=ELEV)
        ry = lambda i: y + 14 + i * (BTN_H + 18)
        self.row_label(n, x, ry(0), L('快捷键', 'Hotkey'))  # 一个按钮：显示现在的键，点了就录新键
        self.rec_btn = n.button(btn_x(x, w, 1, 2), ry(0), BTN_W, BTN_H, text=L('请按键…', 'PRESS…') if self.recording else key_name(cfg['hotkey']), size=12,
                                color=ORANGE if self.recording else TEXT, cmd=self.record)
        self.row_label(n, x, ry(1), L('说中文时', 'When speaking Chinese'))
        for i, (m, name, _) in enumerate(self.ZH_OUTS):
            n.button(btn_x(x, w, i, 2), ry(1), BTN_W, BTN_H, text=L(*name), size=12, on=m == cfg.get('zh_out', 'en'), cmd=lambda m=m: self.set_zh_out(m))
        self.row_label(n, x, ry(2), L('浮窗位置', 'Overlay'))  # 底部浮窗挡输入框时换到顶部
        for i, (v, name) in enumerate((('bottom', ('底部', 'BOTTOM')), ('top', ('顶部', 'TOP')))):
            n.button(btn_x(x, w, i, 2), ry(2), BTN_W, BTN_H, text=L(*name), size=12, on=v == cfg.get('ov_pos', 'bottom'), cmd=lambda v=v: self.set_pos(v))
        self.row_label(n, x, ry(3), L('界面语言', 'Interface'))  # 按钮字各用自己的语言，哪种界面下都认得出
        for i, (v, name) in enumerate((('zh', '中文'), ('en', 'ENGLISH'))):
            n.button(btn_x(x, w, i, 2), ry(3), BTN_W, BTN_H, text=name, size=12, on=v == ui_lang(), cmd=lambda v=v: self.set_ui(v))
        return h

    def row_label(self, n, x, by, t):
        """卡片里一排的标题：和同排按钮（顶边 by）对着中线。"""
        n.text(x + 20, by + BTN_H / 2 - ink_up(t, 12), t, 12, TEXT, anchor='w')

    @classmethod
    def full_height(cls):
        """完整设置窗口的高度（记录窗口也用它，两个窗口一样高）。各块不画只量高度时用不到 self。"""
        hs = [h for f in (cls.sec_asr, cls.sec_mic, cls.sec_ol, cls.sec_misc) if (h := f(None, None, 20, 0, 360, False))]  # 0 = 这一块不显示
        return 92 + sum(hs) + 20 * (len(hs) - 1) + 20  # 最后一张卡片离底边 20 = 卡片圆角和窗口圆角同心

    @classmethod
    def view_height(cls):
        """窗口实际多高：最多到屏幕工作区高度减上下各 20，超出的内容滚着看（麦克风多 / 屏幕矮时会超）。"""
        wa = monitor_of(root.chrome.hwnd)[0]  # 主窗口那块屏
        return min(cls.full_height(), int((wa.bottom - wa.top) / S) - 40)

    def scroll(self, k):
        self.n.c.yview('scroll', k, 'units'); self.sbar.update()

    def label(self, n, x, y, w, h, name):
        """卡片底 + 标题。"""
        n.raised(x, y, w, h, 28, d=ELEV)
        n.text(x + 20, y + 24, name, 12, TEXT)

    def header_status(self, n, x, y, w, text, color):
        n.text(x + w - 20, y + 22, '● ' + text, 12, color, anchor='ne')

    def build(self):
        n, app = self.n, self.app
        secs = [getattr(self, 'sec_' + s) for s in ('asr', 'mic', 'ol', 'misc')]
        x, w, y0, gap = 20, 360, 92, 20
        H = self.full_height()
        V, oy = self.view_height(), n.c.canvasy(0) / S  # 改了设置重画时停在原来滚到的位置
        n.reset(H); n.c.configure(height=px(V), scrollregion=(0, 0, px(self.Wd), px(H)), yscrollincrement=px(20))
        n.text(33, 23.5, 'SETTINGS', 22, INK, family=DISPLAY)
        n.button(299, 33, 30, 30, icon=I_CHECK, size=9, color=ICON_C, cmd=app.open_checks)  # 自检
        close_btn(n, self.Wd, self.w.withdraw)
        y = y0
        for s in secs:
            if (h := s(n, x, y, w, True)): y += h + gap
        self.sbar = ScrollBar(n, H, V)
        n.commit()
        n.c.tag_raise(self.sbar.thumb); n.c.yview_moveto(oy / H); self.sbar.update()

    def tick(self, level, mic):
        if mic != self.tip_state:
            self.tip_state = mic; self.build(); return
        if self.ol_info:
            tid, iw, last = self.ol_info
            snap = ollama_snapshot()
            if not snap['tripped'] and snap['fails'] > 0:
                info = ol_retry_info(snap)
                if info != last:
                    self.n.c.itemconfigure(tid, text=fit(info, fnt(11), px(iw), 1))
                    self.ol_info = (tid, iw, info)
        if not self.bar: return
        c = self.n.c; _, y0, _, y1 = c.coords(self.bar)
        c.coords(self.bar, px(self.bar_x), y0, px(self.bar_x) + level * px(self.bar_w), y1)

    def pick_dev(self, name):
        cfg['device'] = None if name == L('系统默认', 'System default') else name; save_cfg()
        self.app.sil_since = time.time(); eng.open(cfg['device']); self.app.refresh_settings()

    def edit_keep(self):
        self.editing_keep = True; self.build()
        e = self.keep_ent; e.delete(0, 'end'); e.insert(0, str(keep_minutes())); e.select_range(0, 'end'); e.focus_set()

    def save_keep(self):
        t = self.keep_ent.get().strip()
        self.editing_keep = False
        if t.isdigit() and int(t) > 0: self.set_keep(f'{int(t)}m')
        else: self.build()

    def set_keep(self, k):
        self.editing_keep = False
        cfg['keep'] = k; save_cfg(); log('释放显存：', k); self.app.refresh_settings()
        threading.Thread(target=apply_keep, daemon=True).start()

    def set_llm(self, k):
        if k == LLM_MODEL: return
        set_llm(k); self.app.refresh_settings()

    def set_zh_out(self, o):
        cfg['zh_out'] = o; save_cfg(); log('说中文时输出', o); self.app.refresh_settings()
        if cfg['lang'] != 'en': threading.Thread(target=llm_hello, daemon=True).start()  # 换了提示词，同上

    def set_pos(self, v):
        cfg['ov_pos'] = v; save_cfg(); log('浮窗位置：', v); self.app.overlay.hide(); self.app.refresh_settings()

    def set_ui(self, v):
        """切界面语言：和系统一样时清掉，回到跟随系统（同 toggle_theme）；所有窗口按新语言重建。说话 / 改错时不切。"""
        if v == ui_lang() or self.app.state not in ('ready', 'loading', 'error'): return
        cfg.pop('ui', None)
        if v != _SYS_UI: cfg['ui'] = v
        save_cfg(); log('界面语言', v)
        center = self.app.root.winfo_pointerxy()  # 新语言的画面从点的那个按钮扩出去（同换主题）
        self.app.root.after(10, lambda: self.app.rebuild(THEME, center, cover=True))  # 等这次点击处理完再拆按钮


    def record(self):
        if self.recording: return
        self.recording = True; self.rec_btn.set(text=L('请按键…', 'PRESS…'), color=ORANGE)  # 10 秒内没按就变回原来的键
        def run():
            eng.key_paused = True; vk = eng.wait_any_key(10); time.sleep(0.3); eng.key_paused = False
            post('key_recorded', vk)
        threading.Thread(target=run, daemon=True).start()

    def key_recorded(self, vk):
        self.recording = False
        if vk is not None: self.app.set_key(vk)
        self.build()

    def start_ol(self):
        self.app.ol_req = reset_ollama_retry(wake=True)
        self.app.ol_starting = time.time()
        self.app.refresh_settings()


def close_btn(n, w, cmd):
    """子窗口右上角的关闭按钮：和主页 × 一样，圆心 = 窗口圆角圆心（离上、右都是 48）。"""
    n.button(w - 63, 33, 30, 30, icon=I_CLOSE, size=9, color=ICON_C, cmd=cmd)


class History:
    """最近 20 条记录：标题行和「记录设置」卡片固定不动，下面的卡片可以滚；列表上下边缘渐隐（内容慢慢淡出，不是一刀切）；
    右边一根细滑块，点它或拖它能快速回到顶上。"""
    W, FADE, PAD = 400, 22, 20  # 上面渐隐带高度（短了卡片滚上去会被一刀切出半截圆角）；固定区里卡片下面留给阴影的边（阴影约 20 才淡完，再少会被切一刀）
    CARD_Y = 92                 # 设置卡片顶边，和设置窗口第一块对齐
    FADE_B, SOLID = 56, 20      # 下面渐隐带：总高、最底下实心的一段（= 窗口边距）

    def __init__(self, app):
        self.app = app; self.w = sub_window(app, '记录', self.W); self.opened = set()  # 展开了原话的记录（时间, 原话）
        self.arm_clear = False  # 「清空记录」点了第一下：再点一下才真删
        self.view = Settings.view_height()  # 和设置窗口一样高
        self.head = Neu(self.w, self.W, 100); self.head.c.pack()  # 固定区（标题 + 设置卡片），高度 build 时按卡片定
        self.n = Neu(self.w, self.W, 100); self.n.c.pack()
        self.w.bind('<MouseWheel>', lambda e: self.scroll('scroll', -int(e.delta / 120) * 3, 'units'))
        self.build()

    def scroll(self, *a):
        self.n.c.yview(*a); self.bar.update()

    def build(self, keep=False):
        on = cfg.get('hist', True)
        n = self.n; recs = list(reversed(load_history(20))) if on else []
        fe, fz, fm = fnt(12), fnt(11), fnt(11)
        oy = n.c.canvasy(0) / S if keep else 0  # 展开 / 收起原话后还停在原来滚到的地方
        ch = 160 if on else 68  # 「记录设置」卡片：保存记录 开 / 关；开着时再加 保留几天、清空
        h = self.head; top_h = self.CARD_Y + ch + self.PAD
        self.lv = lv = self.view - top_h  # 固定区高度、列表视口高度
        h.reset(top_h); h.c.configure(height=px(top_h))
        h.text(33, 23.5, 'HISTORY', 22, INK, family=DISPLAY)
        close_btn(h, self.W, self.w.withdraw)
        h.button(299, 33, 30, 30, icon=I_OPEN, size=9, color=ICON_C, cmd=lambda: os.startfile(HIST) if HIST.exists() else None)  # 用记事本打开
        self.prefs(h, self.CARD_Y, ch, on); h.commit()
        n.c.configure(height=px(lv))
        cards, y = [], 14  # 停着时第一行灰字在渐隐带下面，不被盖淡
        for raw, fixed, zh, when in recs:  # 卡片上面灰字：时间 · 原话（一行放不下时右边有展开钮）；卡片里只有改后的英文 + 中文，复制按钮 28 对着各自那段字上下居中
            en, cn = wrap(fixed, fe, px(280)), wrap(zh, fz, px(280))
            he, hz = len(en) * fe.metrics('linespace') / S, len(cn) * fz.metrics('linespace') / S
            meta = f'{when}  ·  ' + L('说：', 'Said: ') + raw; key = (when, raw); full = wrap(meta, fm, px(280))
            lines = full if key in self.opened else [fit(meta, fm, px(280))]
            top = y + len(lines) * fm.metrics('linespace') / S + 10  # 灰字下面隔一点就是卡片
            ey = top + max(14, 24 - he / 2)                  # 字离卡片边 14，按钮离卡片边至少 10
            zy = max(ey + he + 8, ey + he / 2 + 36 - hz / 2)  # 两个按钮之间至少隔 6
            h = (max(zy + hz + 14, zy + hz / 2 + 24) if zh else max(ey + he + 14, ey + he / 2 + 24)) - top  # 出中文的没有中文那行
            cards.append((y, top, h, ey, he, zy, hz, lines, key if len(full) > 1 else None, fixed, zh, en, cn)); y = top + h + 20
        H = max(lv, y - 20 + self.FADE_B)  # 拉到底时最后一张卡片露在下面的渐隐带上面
        n.reset(H); n.c.configure(scrollregion=(0, 0, px(self.W), px(H)), yscrollincrement=px(20))
        if not recs: n.text(200, y + 10, L('还没有记录', 'No history yet') if on else L('记录已关闭：说的话不会存到电脑上', 'History is off: nothing you say is saved'), 11, SUB, anchor='center')
        for y, top, h, ey, he, zy, hz, lines, key, fixed, zh, en, cn in cards:
            n.text(40, y, '\n'.join(lines), 11, SUB)
            if key:  # 原话一行放不下：小圆钮（和复制按钮同一竖列，对着第一行灰字居中），点一下展开全文，再点收起
                cy = y + fm.metrics('linespace') / S / 2
                n.button(346, cy - 10, 20, 20, icon=I_UP if key in self.opened else I_DOWN, size=7, d=ELEV * INSET_K, color=ICON_C,
                         cmd=lambda key=key: self.toggle(key))
            n.raised(20, top, 360, h, 24, d=ELEV)
            n.text(40, ey, '\n'.join(en), 12, TEXT); n.text(40, zy, '\n'.join(cn), 11, SUB)
            for t, cy in ((fixed, ey + he / 2), (zh, zy + hz / 2))[:2 if zh else 1]:  # 复制钮圆心 x=356 = 卡片圆角（24）圆心
                b = n.button(341, cy - 15, 30, 30, icon=I_COPY, size=9, color=ICON_C)
                b.cmd = lambda t=t, b=b: (set_clip(t), b.set(icon=I_OK), b.n.c.after(1200, lambda: b.set(icon=I_COPY)))
        self.bar = ScrollBar(n, H, lv)
        n.commit()
        for y, top in ((0, True), (lv - self.FADE_B, False)):  # 上下两条渐隐带，钉在视口里
            self.bar.pin(n.c.create_image(0, 0, anchor='nw', image=self.fade(top)), y)
        n.c.tag_raise(self.bar.thumb); n.c.yview_moveto(oy / H); self.bar.update()

    def toggle(self, key):
        self.opened ^= {key}; self.build(keep=True)

    def prefs(self, n, y, h, on):
        """记录设置卡片：右边是 3 列网格（BTN_W 宽、BTN_GAP 间隔，右对齐），开 / 关占后两列，清空跨后两列，上下对齐。"""
        x, w = 20, 360; col = lambda i: btn_x(x, w, i, 3)
        n.raised(x, y, w, h, 28, d=ELEV)
        n.text(x + 20, y + 24, L('保存记录', 'Save history'), 12, TEXT)
        for i, (v, name) in enumerate(((True, L('开', 'ON')), (False, L('关', 'OFF')))):
            n.button(col(i + 1), y + 14, BTN_W, BTN_H, text=name, size=12, on=v == on, cmd=lambda v=v: self.set_hist(v))
        if not on: return
        n.text(x + 20, y + 70, L('只留最近', 'Keep'), 12, TEXT)
        for i, (d, name) in enumerate(HIST_DAYS):
            n.button(col(i), y + 60, BTN_W, BTN_H, text=L(*name), size=12, on=d == cfg.get('hist_days', 0), cmd=lambda d=d: self.set_days(d))
        n.text(x + 20, y + 116, L(f'共 {len(hist_blocks())} 条', f'{len(hist_blocks())} entries'), 11, SUB)
        self.clear_btn = n.button(col(1), y + 106, 2 * BTN_W + BTN_GAP, BTN_H, text=L('再点一下确认', 'CLICK AGAIN') if self.arm_clear else L('清空记录', 'CLEAR HISTORY'), size=12,
                                  color=RED if self.arm_clear else TEXT, cmd=self.clear)

    def set_hist(self, v):
        cfg['hist'] = v; save_cfg(); log('保存记录：', '开' if v else '关'); self.arm_clear = False; self.build()

    def set_days(self, d):
        cfg['hist_days'] = d; save_cfg(); log('记录只留：', d or '永久'); trim_history(); self.build()

    def clear(self):
        """删掉 history.txt（撤不回）：第一下变红「再点一下确认」，3 秒内再点才删。"""
        if not self.arm_clear:
            self.arm_clear = True; self.build(keep=True)
            self.w.after(3000, lambda: self.arm_clear and (setattr(self, 'arm_clear', False), self.build(keep=True)))
            return
        self.arm_clear = False
        try: HIST.unlink(missing_ok=True); log('记录已清空')
        except Exception: log('清空记录失败', traceback.format_exc())
        self.build()

    _fades = {}
    def fade(self, top):
        """底色从不透明慢慢变到全透明（缓动曲线），盖在列表边上：滚动的内容是逐渐淡出的。
        上面一条接着标题区；下面一条最底下 SOLID 是实心底色（和标题区一样，窗口圆角那段不露内容），往上慢慢变透明。"""
        if top not in self._fades:
            w = px(self.W)
            if top: t = np.linspace(0, 1, px(self.FADE))
            else: t = np.concatenate([np.linspace(1, 0, px(self.FADE_B - self.SOLID)), np.zeros(px(self.SOLID))])
            a = (255 * (1 - t) ** 1.8).astype(np.uint8)
            im = Image.new('RGBA', (w, len(t)), BG); im.putalpha(Image.fromarray(np.repeat(a[:, None], w, axis=1)))
            History._fades[top] = ImageTk.PhotoImage(im)
        return self._fades[top]


class Words:
    """常用词窗口（主页常用词卡片的「编辑」）：固定区是输入框（「正确写法: 听错的写法, …」，Enter 加入），下面每条一张卡片，
    右边 改 / 删（删要连点两下）；词多了只有列表滚、边缘渐隐，和记录窗口一样。写回 words.txt 只动那一行，注释和手写的格式原样留着。"""
    W, FADE, FADE_B, SOLID, CARD_Y, PAD = 400, 22, 56, 20, 92, 20
    fade, scroll, _fades = History.fade, History.scroll, History._fades  # 渐隐带和记录窗口一样宽、一样高，共用

    def __init__(self, app):
        self.app = app; self.w = sub_window(app, '常用词', self.W)
        self.editing = self.arm_del = self.arm_job = None  # 正在改的那一行（原文）；点了一下删除的那一行；它 3 秒后变回来的计时
        self.view = Settings.view_height()  # 和设置窗口一样高
        self.head = Neu(self.w, self.W, 100); self.head.c.pack()
        self.n = Neu(self.w, self.W, 100); self.n.c.pack()
        self.ent = tk.Entry(self.head.c, bd=0, relief='flat', highlightthickness=0, bg=INSET, fg=TEXT, insertbackground=TEXT, font=fnt(12))
        self.ent.bind('<Return>', lambda e: self.submit()); self.ent.bind('<Escape>', lambda e: self.cancel())
        self.w.bind('<MouseWheel>', lambda e: self.scroll('scroll', -int(e.delta / 120) * 3, 'units'))
        self.w.bind('<Map>', lambda e: e.widget is self.w and self.w.after(60, self.focus))  # 打开就能直接打字
        self.build()

    @staticmethod
    def lines():
        try: return WORDS_FILE.read_text(encoding='utf-8-sig').splitlines()
        except OSError: return WORDS_HEAD.rstrip('\n').split('\n')

    def build(self, keep=False):
        rows = [(ln, p) for ln in self.lines() if (p := parse_word(ln))][::-1]  # 新加的在上面
        n, h = self.n, self.head; fe, fz = fnt(12), fnt(11)
        le, lz = fe.metrics('linespace') / S, fz.metrics('linespace') / S
        oy = n.c.canvasy(0) / S if keep else 0
        y, ch = self.CARD_Y, 110; top_h = y + ch + self.PAD; self.lv = lv = self.view - top_h
        h.reset(top_h); h.c.configure(height=px(top_h))
        h.text(33, 23.5, 'WORDS', 22, INK, family=DISPLAY)
        close_btn(h, self.W, self.w.withdraw)
        h.button(299, 33, 30, 30, icon=I_OPEN, size=9, color=ICON_C, cmd=self.open_file)  # 用记事本改：复杂写法 / 一次改很多
        h.raised(20, y, 360, ch, 28, d=ELEV)
        h.inset(40, y + 20, btn_x(20, 360, 0, 1) - 20 - 40, 40, 20, d=ELEV * INSET_K)  # 输入框凹下去，按钮和它上下居中、右对齐卡片内边
        h.c.create_window(px(56), px(y + 40), window=self.ent, anchor='w', width=px(btn_x(20, 360, 0, 1) - 20 - 56 - 16))
        h.button(btn_x(20, 360, 0, 1), y + 23, BTN_W, BTN_H, text=L('保存', 'SAVE') if self.editing else L('加入', 'ADD'), size=12, cmd=self.submit)
        tip = (L(f'正在改「{parse_word(self.editing)[0]}」 · Enter 保存 · Esc 取消', f'Editing "{parse_word(self.editing)[0]}" · Enter to save · Esc to cancel') if self.editing
               else L('例：Claude: cloud, 克劳德（冒号后面是听错的写法，可不写）', 'e.g. Claude: cloud (misheard forms after the colon)'))
        h.text(40, y + 72, tip, 11, SUB, width=320, lines=1)
        h.commit()
        n.c.configure(height=px(lv))
        cards, y = [], 14 + lz + 10  # 最上面一行灰字（几条），下面隔一点是卡片
        for ln, (term, alts) in rows:
            al = wrap(L('听错：', 'Misheard: ') + L('、', ', ').join(alts), fz, px(240)) if alts else []
            ch = max(48, 28 + le + (4 + len(al) * lz if al else 0))
            cards.append((y, ch, ln, term, al)); y += ch + 20
        H = max(lv, y - 20 + self.FADE_B)  # 拉到底时最后一张卡片露在下面的渐隐带上面
        n.reset(H); n.c.configure(scrollregion=(0, 0, px(self.W), px(H)), yscrollincrement=px(20))
        n.text(40, 14, L(f'{len(rows)} 条', f'{len(rows)} words') if rows else L('还没有常用词：在上面输入，Enter 加入', 'No words yet: type above and press Enter'), 11, SUB)
        for y, ch, ln, term, al in cards:  # 卡片里正确写法一行，听错的写法灰字；改 / 删两个 28 的圆钮对着卡片上下居中
            n.raised(20, y, 360, ch, 24, d=ELEV)
            if al: n.text(40, y + 14, fit(term, fe, px(240)), 12, TEXT); n.text(40, y + 14 + le + 4, '\n'.join(al), 11, SUB)
            else: n.text(40, y + ch / 2 - ink_up(term, 12), fit(term, fe, px(240)), 12, TEXT, anchor='w')  # 只有一行：和右边的圆钮对着卡片中线
            cy = y + ch / 2  # 删钮圆心 x=356 = 卡片圆角（24）圆心，改钮在它左边隔 8（和主页右上角一样）
            n.button(303, cy - 15, 30, 30, icon=I_EDIT, size=9, color=ICON_C, on=ln == self.editing, cmd=lambda ln=ln: self.edit(ln))
            n.button(341, cy - 15, 30, 30, icon=I_DEL, size=9, color=RED if ln == self.arm_del else ICON_C, cmd=lambda ln=ln: self.delete(ln))
        self.bar = ScrollBar(n, H, lv)
        n.commit()
        for y, top in ((0, True), (lv - self.FADE_B, False)):  # 上下两条渐隐带，钉在视口里
            self.bar.pin(n.c.create_image(0, 0, anchor='nw', image=self.fade(top)), y)
        n.c.tag_raise(self.bar.thumb); n.c.yview_moveto(oy / H); self.bar.update()

    def focus(self):
        try: self.w.focus_force(); self.ent.focus_set(); self.ent.icursor('end')
        except tk.TclError: pass

    def open_file(self):
        if not WORDS_FILE.exists(): WORDS_FILE.write_text(WORDS_HEAD, encoding='utf-8')
        os.startfile(WORDS_FILE)

    def edit(self, ln):
        """改：这一行放进输入框，「加入」变「保存」；再点一下改钮 = 取消。"""
        self.editing = None if self.editing == ln else ln; self.ent.delete(0, 'end')
        if self.editing: t, alts = parse_word(ln); self.ent.insert(0, f'{t}: {", ".join(alts)}' if alts else t)
        self.build(keep=True); self.focus()

    def cancel(self):
        self.editing = None; self.ent.delete(0, 'end'); self.build(keep=True)

    def delete(self, ln):
        """删：第一下变红，3 秒内再点一下才删（和清空记录一样）。"""
        if self.arm_del != ln:
            if self.arm_job: self.w.after_cancel(self.arm_job)  # 换了一行或重新点：前一个 3 秒计时作废，不然它会提前把这次的红色撤掉
            self.arm_del = ln; self.build(keep=True)
            self.arm_job = self.w.after(3000, self.disarm)
            return
        self.disarm(build=False)
        if self.editing == ln: self.editing = None; self.ent.delete(0, 'end')
        if self.save(ln, None): log(f'常用词删除：{ln.strip()}')

    def disarm(self, build=True):
        if self.arm_job: self.w.after_cancel(self.arm_job)
        self.arm_del = self.arm_job = None
        if build: self.build(keep=True)

    def submit(self):
        p = parse_word(self.ent.get())
        if not p: return
        term, alts = p; old, drop = self.editing, None
        other = next((ln for ln in self.lines() if ln != self.editing and (q := parse_word(ln)) and q[0].lower() == term.lower()), None)
        if other:  # 别的行已有这个正确写法（新加的，或改成了它）：听错的写法并进那一行，写法用那行的；正在改的那行删掉，免得两行重复
            term, have = parse_word(other); alts = have + [a for a in alts if a.lower() not in {b.lower() for b in have}]
            old, drop = other, self.editing
        new = f'{term}: {", ".join(alts)}' if alts else term
        self.editing = None; self.ent.delete(0, 'end')
        if self.save(old, new, drop): log(f'常用词{"修改" if old else "加入"}：{new}')

    def save(self, old, new, drop=None):
        """原文是 old 的那一行换成 new（new=None 删掉；找不到 old 就加在最后），drop 那一行删掉，别的行原样留着。glossary() 按修改时间自己重读。"""
        lines = self.lines()
        if old in lines:
            i = lines.index(old)
            if new is None: del lines[i]
            else: lines[i] = new
        elif new is not None: lines.append(new)
        if drop in lines: lines.remove(drop)
        try: WORDS_FILE.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        except Exception: log('写常用词失败', traceback.format_exc()); return False
        self.app.words_changed(); return True


class ScrollBar:
    """记录窗口右边的细滑块（没有槽；画在可滚的画布里，每次滚动后挪回原位）。点那一竖条 = 跳到那个位置（点最上面 = 回到顶上），拖滑块 = 跟着滚。
    pin() 钉住的东西（上下渐隐带）也跟着挪回原位。"""
    X, PAD = 390, 10  # 竖线中心 x；上下留的空

    def __init__(self, n, total, view):
        self.n, self.total, self.view, self.cmd = n, total, view, None
        self.visible, self.hold = total > view, (self.press, self.release)
        self.pins = []
        self.thumb = n.c.create_line(0, 0, 0, 0, width=px(4), fill=THUMB, capstyle='round', tags='txt')
        self.drag = None; n.btns.append(self)

    def pin(self, item, y): self.pins.append((item, y))

    def make(self): pass  # Neu.commit 会调，这里没有要预先画的
    def set_down(self, v): self.n.c.itemconfigure(self.thumb, fill=INK if v else THUMB)

    def geom(self):
        """滑块在视口里的上下端（逻辑像素）和轨道长度。"""
        top, bot = self.n.c.yview(); L = self.view - 2 * self.PAD
        tl = max(30.0, L * (bot - top)); t0 = self.PAD + (L - tl) * (top / max(1e-6, 1 - (bot - top)))
        return t0, t0 + tl, L, tl

    def update(self):
        oy = self.n.c.canvasy(0)
        for it, y in self.pins: self.n.c.coords(it, 0, oy + px(y))
        self.n.c.itemconfigure(self.thumb, state='normal' if self.visible else 'hidden')
        if not self.visible: return
        t0, t1, _, _ = self.geom(); x = px(self.X)
        self.n.c.coords(self.thumb, x, oy + px(t0), x, oy + px(t1))

    def contains(self, x, y):
        vy = y - self.n.c.canvasy(0) / S  # 换成视口里的坐标
        return self.visible and abs(x - self.X) <= 9 and self.PAD - 4 <= vy <= self.view - self.PAD + 4

    def press(self):
        e = self.n.c.winfo_pointery() - self.n.c.winfo_rooty()  # 视口里的物理像素
        t0, t1, L, tl = self.geom(); vy = e / S
        if not t0 <= vy <= t1: self.jump(vy - tl / 2)  # 点在轨道上：滑块中心跳到那里
        t0, _, _, _ = self.geom(); self.drag = vy - t0

    def motion(self, e):
        if self.drag is not None: self.jump(e.y / S - self.drag)

    def jump(self, thumb_top):
        _, _, L, tl = self.geom(); top, bot = self.n.c.yview()
        f = min(1.0, max(0.0, (thumb_top - self.PAD) / max(1e-6, L - tl)))
        self.n.c.yview_moveto(f * (1 - (bot - top))); self.update()

    def release(self): self.drag = None


class Checks:
    """自检窗口：一项项打勾。"""
    W, ROW = 400, 84

    @staticmethod
    def icon(st):  # 每次现取：换主题后颜色不一样
        return {'wait': ('', SUB), 'run': ('…', INK), 'ok': ('✓', GREEN), 'fail': ('✕', RED), 'warn': ('!', ORANGE), 'info': ('–', SUB)}[st]

    def __init__(self, app):
        self.app, self.running, self.extra = app, False, None
        self.w = sub_window(app, '自检', self.W)
        top = 92; by = top + 5 * self.ROW + 16 + 22
        n = self.n = Neu(self.w, self.W, by + 52 + 20); n.c.pack()
        close_btn(n, self.W, self.w.withdraw)
        n.text(33, 23.5, 'CHECK', 22, INK, family=DISPLAY)
        n.raised(20, top, 360, 5 * self.ROW + 16, 28, d=ELEV)
        self.rows = []
        for i, name in enumerate(L(*c) for c in CHECKS):
            y = top + 8 + i * self.ROW
            n.inset(36, y + 10, 32, 32, 16, d=ELEV * INSET_K)
            ic = n.text(52, y + 26, '', 13, SUB, anchor='center')
            n.text(84, y + 10, name, 12, TEXT)
            self.rows.append((ic, n.text(84, y + 34, '', 11, SUB), y))
        self.btn = n.button(20, by, 360, 52, r=26, text=L('开始自检', 'RUN SELF-TEST'), size=12, cmd=self.start)
        n.commit()
        if SELFTEST: self.start()

    def start(self):
        if self.running: return
        self.running = True; self.btn.set(text=L('检查中…', 'CHECKING…'), color=SUB)
        for ic, d, _ in self.rows: self.n.c.itemconfigure(ic, text=''); self.n.c.itemconfigure(d, text='')
        if self.extra: self.n.remove(self.extra); self.extra = None
        def report(i, st, text, extra=None):
            post('check', i, st, text, extra)
            if st != 'run': log(f'[自检] {CHECKS[i][0]}：', {'ok': '通过', 'fail': '失败', 'warn': '注意'}[st], text)
        threading.Thread(target=lambda: post('checks_done', run_checks(report, not SELFTEST)), daemon=True).start()

    def update(self, i, st, text, extra):
        ic, d, y = self.rows[i]; sym, color = self.icon(st)
        self.n.c.itemconfigure(ic, text=sym, fill=color)
        self.n.c.itemconfigure(d, text=fit(text, fnt(11), px(276), 3), fill=RED if st == 'fail' else SUB)
        if extra is not None:
            def use(): self.app.set_key(extra); self.n.remove(self.extra); self.extra = None
            self.extra = self.n.button(254, y + 2, 110, BTN_H, text=L(f'改用「{key_name(extra)}」', f'Use {key_name(extra)}'), size=12, cmd=use)

    def done(self, ok):
        self.running = False; self.btn.set(text=L('全部通过 · 再测一次', 'ALL PASSED · RUN AGAIN') if ok else L('再测一次', 'RUN AGAIN'), color=INK)
        log('自检结果：', '全部通过' if ok else '有失败项')
        if SELFTEST: self.w.after(1500, quit_app)


SETUP_PS1 = HERE / 'setup.ps1'

def ollama_installed(): return bool(shutil.which('ollama')) or os.path.exists(os.path.expandvars(r'%LOCALAPPDATA%\Programs\Ollama\ollama.exe'))

def readiness(ol):
    """识别模型、改错服务两行：[(lv, 一句人话, 按钮字 或 None)]（启动时有缺就打开设置；设置卡片的按钮字从这里取），lv = ok / warn / fail / info。ol：改错服务状态（App.ol_last）。按钮都是运行 setup.ps1。"""
    rows = [{'ok': ('ok', L(active_asr() + ' 已载入。', active_asr() + ' is loaded.'), None),
             'loading': ('info', L('载入中…', 'Loading…'), None),
             'nogpu': ('fail', L('没有 NVIDIA 显卡：Whisper 识别要用显卡，现在说不了话。', 'No NVIDIA GPU: Whisper needs one, so voice input is unavailable.'), None),
             'nolib': ('fail', L('缺显卡运行库（cuBLAS，约 0.5GB）。', 'Missing GPU runtime (cuBLAS, about 0.5 GB).'), L('修复', 'FIX')),
             'noyoudao': ('fail', L('缺少有道模型或运行程序。', 'Youdao model or runtime is missing.'), L('下载', 'DOWNLOAD')),
             'nomodel': ('fail', L('Whisper 模型（约 1.6GB）还没下载。', 'Whisper model (about 1.6 GB) not downloaded yet.'), L('下载', 'DOWNLOAD'))}.get(eng.wh_state, ('fail', L('没载入成功，详情见 run.log。', 'Failed to load. See run.log.'), L('修复', 'FIX')))]

    if not ollama_installed():
        rows.append(('fail', L('没装 Ollama：它负责改语病和翻译，没有它只能原样输出。', 'Ollama is not installed. It does the cleanup and translation; without it your words are typed as is.'), L('安装', 'INSTALL')))
    elif ol == 'no_model': rows.append(('fail', L(f'还没下载改错模型 {LLM_MODEL}（约 2.6GB）。', f'Cleanup model {LLM_MODEL} (about 2.6 GB) not downloaded yet.'), L('下载', 'DOWNLOAD')))
    elif ol == 'down':
        if ollama_snapshot()['tripped']:
            rows.append(('warn', L('改错服务连续启动失败，已暂停自动重试。', 'The cleanup service failed to start repeatedly; auto-retry is paused.'), None))
        else:
            rows.append(('warn', L('改错服务没在运行，Quill 会自动启动它。', 'The cleanup service is not running; Quill starts it automatically.'), None))
    elif ol is None: rows.append(('info', L('检查中…', 'Checking…'), None))
    else: rows.append(('ok', L(f'Ollama 正常，改错模型 {LLM_MODEL} 在。', f'Ollama is running and cleanup model {LLM_MODEL} is ready.') + ('' if nvidia_gpu() and LLM_GPU_LAYERS else L('现在用 CPU 改错，每句约 5~8 秒。', ' Cleanup runs on the CPU, about 5–8 s per sentence.')), None))
    return rows


def mix(a, b, t):
    ca, cb = (int(a[i:i + 2], 16) for i in (1, 3, 5)), (int(b[i:i + 2], 16) for i in (1, 3, 5))
    return '#' + ''.join(f'{round(x + (y - x) * t):02x}' for x, y in zip(ca, cb))

def hist_blocks():
    try: return [b for b in HIST.read_text(encoding='utf-8').strip().split('\n\n') if b.strip()]
    except Exception: return []

def trim_history():
    """只留最近 hist_days 天的记录（0 = 永久不删）。启动时和改保留期限时跑一次；一年也就几 MB，整个重写不费事。"""
    days = cfg.get('hist_days', 0)
    if not days or not HIST.exists(): return
    cut = f'{datetime.now() - timedelta(days=days):%Y-%m-%d %H:%M}'
    blocks = hist_blocks(); keep = [b for b in blocks if b[:16] >= cut]
    if len(keep) == len(blocks): return
    try: HIST.write_text(''.join(b + '\n\n' for b in keep), encoding='utf-8'); log(f'记录：删掉 {days} 天前的 {len(blocks) - len(keep)} 条')
    except Exception: log('清理旧记录失败', traceback.format_exc())

def load_history(n):
    blocks = hist_blocks()
    out = []
    for b in blocks[-n:]:
        d = {l[:2]: l[2:] for l in b.splitlines()[1:]}
        if '说：' in d: out.append((d.get('说：', ''), d.get('改：', ''), d.get('译：', ''), b.splitlines()[0][5:]))
    return out

def load_fonts():
    """fonts 里的字体只给本进程加载（不装进系统）。"""
    for f in sorted(p for p in (HERE / 'fonts').iterdir() if p.suffix.lower() in ('.ttf', '.ttc', '.otf')):
        try: ctypes.windll.gdi32.AddFontResourceExW(str(f), 0x10, 0)
        except Exception: pass

def setup_fonts(root):
    global DISPLAY, ICON, FONT, FONT_BOLD
    fams = set(tkfont.families(root))
    if 'Michroma' in fams: DISPLAY = 'Michroma'
    if 'Segoe Fluent Icons' in fams: ICON = 'Segoe Fluent Icons'
    if 'Noto Sans SC Medium' in fams: FONT, FONT_BOLD = 'Noto Sans SC Medium', ('Noto Sans SC' if 'Noto Sans SC' in fams else None)  # 正文用 Medium：Regular 在 Windows 小字号下太细

def quit_app():
    try:
        if eng.stream: eng.stream.close()
    except Exception: pass
    stop_ollama()  # 自己拉起的改错服务跟着关，别一直占着显存
    try:  # 剪贴板是 Quill 写的（只复制 / 记录里点复制）：tk 是等别人来读才给数据，进程一退字就没了 → 退出前换成真数据
        pid = ctypes.wintypes.DWORD(); user32.GetWindowThreadProcessId(user32.GetClipboardOwner(), ctypes.byref(pid))
        if pid.value == os.getpid() and (saved := clip_save()): clip_restore(saved)
    except Exception: pass
    log('退出（quit_app）')
    close_log()
    os._exit(0)


if __name__ == '__main__':
    if '--asr-worker' in sys.argv: asr_worker(); sys.exit(0)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)  # windll 的 GetLastError 可能已被 Python 自己的调用覆盖 → 误判时会开出第二个、一句粘两遍
    k32.CreateMutexW.argtypes, k32.CreateMutexW.restype = [ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR], ctypes.wintypes.HANDLE
    k32.CreateMutexW(None, False, 'QuillVoiceInput')
    if ctypes.get_last_error() == 183:  # 已经开着：把原来的窗口叫到前面
        h = user32.FindWindowW(None, TITLE)
        if h: user32.ShowWindow(h, 9); user32.SetForegroundWindow(h)
        sys.exit(0)
    log('启动' + ('（自检模式）' if SELFTEST else ''))
    try:  # 闪退（原生崩溃）时把各线程栈写进 crash.log；正常退出和异常退出都在 run.log 记一行
        import faulthandler, atexit
        _crash = open(HERE / 'crash.log', 'a', encoding='utf-8'); faulthandler.enable(_crash, all_threads=True)
        atexit.register(lambda: (log('进程退出（atexit）'), close_log()))
    except Exception: pass
    trim_history()
    try: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('local.voice-input')  # 任务栏显示自己的图标
    except Exception: pass
    try: ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 每块屏按自己的缩放（per-monitor）：主窗口跨屏时收 WM_DPICHANGED 立刻重建（App.hook_dpi），两块屏都清晰。
    # 试过系统级（1，Windows 拉伸）：大小对但高缩放屏上糊；也试过启动时定死 S（按光标 / 上次那块屏 / 最小缩放），拖到别的屏会大到放不下（2026-11-01）
    except Exception: pass
    load_fonts()
    root = tk.Tk(); root.withdraw()
    wa, S = monitor_at(0, 0)  # 开在主屏，按主屏缩放画；拖到别的屏再按那块屏重建（App.rescale）
    log(f"开在主屏，工作区 {rect(wa)}，缩放 {S}")
    apply_theme(system_theme())
    setup_fonts(root)
    root.report_callback_exception = lambda *e: (log('界面出错', ''.join(traceback.format_exception(*e))),
                                                 notify(L('出了点问题，已记到 run.log。', 'Something went wrong (saved to run.log).'), 'err'))
    threading.excepthook = lambda a: log('后台出错', ''.join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
    app = App(root)
    root.geometry(f'+{wa.right - px(App.W) - px(20)}+{wa.top + px(12)}')  # 离右边 20：四个窗口全开时排得下，不用挪
    root.deiconify(); root.update(); app.hook_dpi()  # 先把窗口画出来：冷启动时开麦克风要等声卡驱动一两秒，放在前面窗口会白一阵
    threading.Thread(target=lambda: (eng.open(cfg['device']), eng.load()), daemon=True).start()  # 开麦克风、载识别模型都在后台
    threading.Thread(target=fix_worker, daemon=True).start()
    threading.Thread(target=eng.hotkey_loop, daemon=True).start()
    if SELFTEST: root.after(500, app.open_checks)
    for a in sys.argv:  # 截图测试用：--show=settings,history,checks 启动时直接打开这些子窗口
        if a.startswith('--show='):
            for w in a[7:].split(','):  # pop:mic / pop:ai 打开小弹窗
                name, _, arg = w.partition(':'); root.after(800, lambda f=getattr(app, 'open_' + name), arg=arg: f(arg) if arg else f())
        if a == '--scroll-end':  # 设置窗口滚到最底下（看「改错服务」卡片；模拟滚轮 Tk 只认一部分）
            root.after(1500, lambda: (app.settings.n.c.yview_moveto(1), app.settings.sbar.update()))
    root.mainloop()
