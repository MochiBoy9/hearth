"""Hearth's own window on Windows, drawn by the WebView2 component that is part of Windows 11."""
import ctypes
import os
import queue
import threading
from ctypes import wintypes

import webview


class FlashInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("hwnd", wintypes.HWND), ("flags", wintypes.DWORD), ("count", wintypes.UINT),
                ("timeout", wintypes.DWORD)]


class DesktopHost:
    def __init__(self, window):
        self.window = window

    def pick_folder(self):
        picked = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        return os.path.abspath(picked[0]) if picked else ""

    def _hwnd(self):
        return int(self.window.native.Handle.ToInt64())

    def focus(self):
        self.window.restore()
        self.window.show()
        ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(self._hwnd()))

    def quit(self):
        self.window.destroy()

    def flash(self):
        """Blink the taskbar button until the window is looked at, unless it already is."""
        hwnd = self._hwnd()
        if ctypes.windll.user32.GetForegroundWindow() != hwnd:
            info = FlashInfo(ctypes.sizeof(FlashInfo), hwnd, 0x2 | 0xC, 0, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))


def run(server, hub, url):
    """Show the window. Returns when it is closed."""
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    webview.settings["ALLOW_DOWNLOADS"] = False
    window = webview.create_window("Hearth", url, width=1360, height=900, min_size=(720, 520), text_select=True,
                                   background_color="#1e1e1c")
    host = server.api.host = DesktopHost(window)
    events = queue.Queue()

    def watch():
        """Get the user's attention when a question is waiting or a long task has finished."""
        while (e := events.get()) is not None:
            if e["type"] == "ask" or e["type"] == "busy" and not e["busy"] and e.get("seconds", 0) > 20:
                try:
                    host.flash()
                except (AttributeError, OSError):
                    pass  # the window is still opening or already closing

    def ready():
        # the packaged app changes where Windows looks for DLLs, and programs started by Bash must not inherit that
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        threading.Thread(target=watch, daemon=True).start()

    with hub.lock:
        hub.listeners.append(events)
    try:
        webview.start(ready, gui="edgechromium", private_mode=False, storage_path=str(hub.home / ".hearth" / "webview"))
    finally:
        with hub.lock:
            hub.listeners.remove(events)
        events.put(None)
