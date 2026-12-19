"""Webrige's foreground UIA driver for a single verified WeChat window."""
from wechatauto import WeChatGUI
from wechatauto.uia_driver import WeChatUIA
import uia_boot


class NativeWeChatGUI(WeChatGUI):
    def calibrate_layout(self, save=True):
        # WeChatGUI.__init__ would otherwise calibrate by screenshot on first run.
        return False

    def _get_uia(self, refresh=False):
        # A new chat event can replace the Qt provider under the same HWND.
        # Never cache a miss or reuse the previous provider across deliveries.
        import uiautomation as auto
        import win32process

        self._uia = None
        hwnd, pid = self.main_hwnd, self.pid

        def bound():
            return (hwnd and pid and self.main_hwnd == hwnd and self.pid == pid
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)

        try:
            if not bound() or uia_boot.tree_state(hwnd, timeout=0.65, account_window=True, verified=True) != 'ok':
                return None
            driver = WeChatUIA(hwnd=hwnd)
            root = auto.ControlFromHandle(hwnd)
            if not root or int(root.NativeWindowHandle) != hwnd or not bound():
                return None
            driver._win = root
            self._uia = driver
            return driver
        except Exception as exc:
            import engine
            engine.log_throttled('native-uia-refresh', '微信原生控件刷新失败：' + type(exc).__name__, ttl=30)
            return None
