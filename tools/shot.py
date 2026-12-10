"""Capture a window with PrintWindow: shot.py TITLE out.png or shot.py --hwnd ID out.png."""
import argparse
import ctypes
from ctypes import wintypes as W
import sys

from PIL import Image


def capture(hwnd, output):
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    u.IsWindow.argtypes = [W.HWND]
    u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u.GetDC.argtypes, u.GetDC.restype = [W.HWND], W.HDC
    u.ReleaseDC.argtypes = [W.HWND, W.HDC]
    u.PrintWindow.argtypes = [W.HWND, W.HDC, W.UINT]
    g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = [W.HDC], W.HDC
    g.CreateCompatibleBitmap.argtypes = [W.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = W.HBITMAP
    g.SelectObject.argtypes, g.SelectObject.restype = [W.HDC, W.HGDIOBJ], W.HGDIOBJ
    g.GetBitmapBits.argtypes = [W.HBITMAP, W.LONG, ctypes.c_void_p]
    g.DeleteObject.argtypes = [W.HGDIOBJ]
    g.DeleteDC.argtypes = [W.HDC]
    rect = W.RECT()
    if not hwnd or not u.IsWindow(hwnd) or not u.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError('window not found')
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if min(width, height) <= 0:
        raise RuntimeError(f'invalid window size {width} x {height}')
    dc = u.GetDC(None)
    mem = g.CreateCompatibleDC(dc)
    bitmap = g.CreateCompatibleBitmap(dc, width, height)
    old = g.SelectObject(mem, bitmap)
    try:
        if not all((dc, mem, bitmap, old)) or not u.PrintWindow(hwnd, mem, 2):
            raise RuntimeError('PrintWindow failed')
        pixels = ctypes.create_string_buffer(width * height * 4)
        if g.GetBitmapBits(bitmap, len(pixels), pixels) != len(pixels):
            raise RuntimeError('incomplete bitmap')
        Image.frombytes('RGB', (width, height), pixels.raw, 'raw', 'BGRX').save(output)
    finally:
        if old: g.SelectObject(mem, old)
        if bitmap: g.DeleteObject(bitmap)
        if mem: g.DeleteDC(mem)
        if dc: u.ReleaseDC(None, dc)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hwnd', type=lambda s: int(s, 0))
    parser.add_argument('title', nargs='?')
    parser.add_argument('output')
    args = parser.parse_args()
    if (args.hwnd is None) == (args.title is None):
        parser.error('supply exactly one of TITLE and --hwnd')
    u = ctypes.windll.user32
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    u.FindWindowW.argtypes, u.FindWindowW.restype = [W.LPCWSTR, W.LPCWSTR], W.HWND
    try:
        capture(args.hwnd if args.hwnd is not None else u.FindWindowW(None, args.title), args.output)
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(f'Screenshot failed: {error}')
