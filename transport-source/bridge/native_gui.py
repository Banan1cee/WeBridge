"""WeBridge's foreground UIA driver for a single verified WeChat window."""
from contextlib import contextmanager
import threading
import time

from wechatauto import WeChatGUI
from wechatauto.uia_driver import WeChatUIA
import uia_boot


_SUBSCRIPTION = threading.Lock()


@contextmanager
def provider_events(root, ready):
    """Keep registration and removal on the same thread, without blocking a send."""
    import comtypes
    from uiautomation.uiautomation import _AutomationClient

    client = _AutomationClient.instance()

    class ChangeHandler(comtypes.COMObject):
        _com_interfaces_ = [client.UIAutomationCore.IUIAutomationStructureChangedEventHandler]

        def HandleStructureChangedEvent(self, *args):
            ready.set()
            return 0

    subscribed = False
    element = root.Element
    if not _SUBSCRIPTION.acquire(blocking=False):
        yield False
        return
    try:
        try:
            handler = ChangeHandler()
            client.IUIAutomation.AddStructureChangedEventHandler(element, 7, None, handler)
            subscribed = True
        except (AttributeError, OSError, TypeError, comtypes.COMError):
            pass
        yield subscribed
    finally:
        try:
            if subscribed:
                client.IUIAutomation.RemoveStructureChangedEventHandler(element, handler)
        except (OSError, comtypes.COMError):
            pass
        finally:
            _SUBSCRIPTION.release()


def wait_for_chat_activity(window, account, activity, timeout=5):
    """Watch the verified shell between heartbeats. Never keep a COM control in a cache."""
    if activity.is_set():
        return True
    hwnd, pid = window
    try:
        import uiautomation as auto
        import win32process
        if (hwnd and pid and account.get('verified') and (account.get('hwnd'), account.get('pid')) == window
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
            root = auto.ControlFromHandle(hwnd)
            if (root and int(root.NativeWindowHandle or 0) == hwnd and int(root.ProcessId or 0) == pid
                    and account.get('verified') and (account.get('hwnd'), account.get('pid')) == window):
                with provider_events(root, activity) as subscribed:
                    if subscribed:
                        import engine
                        engine.log_throttled('native-uia-watch', '[delivery] stage=watch subscribed=True', ttl=60)
                    return activity.wait(timeout)
    except Exception:
        # A disappearing provider must not kill the heartbeat or make it spin.
        pass
    return activity.wait(timeout)


def wait_for_provider(hwnd, still_bound, timeout=0.45):
    """An accessibility notification only wakes the reader. Require a real chat tree."""
    import ctypes
    import comtypes
    import uiautomation as auto

    if not still_bound():
        return False
    root = auto.ControlFromHandle(hwnd)
    if not root or int(root.NativeWindowHandle or 0) != hwnd:
        return False
    ready = threading.Event()
    supported = False
    with provider_events(root, ready) as subscribed:
        if not still_bound():
            return False
        # Ask Windows for this window's client accessibility provider. Keep
        # the COM reference alive until the fresh UIA query has completed.
        try:
            from comtypes.automation import IDispatch
            provider = ctypes.POINTER(IDispatch)()
            get_client = ctypes.OleDLL('oleacc').AccessibleObjectFromWindow
            get_client.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(comtypes.GUID),
                                   ctypes.POINTER(ctypes.POINTER(IDispatch))]
            get_client(hwnd, 0xFFFFFFFC, ctypes.byref(IDispatch._iid_), ctypes.byref(provider))
            supported = bool(provider)
        except (OSError, AttributeError, comtypes.COMError):
            pass
        ready.wait(timeout)
        import engine
        engine.log('[delivery] stage=provider subscribed=%s client=%s changed=%s' %
                   (subscribed, supported, ready.is_set()))
        return bool(still_bound() and uia_boot.tree_state(
            hwnd, timeout=0.85, account_window=True, verified=True) == 'ok' and still_bound())


class NativeWeChatGUI(WeChatGUI):
    def calibrate_layout(self, save=True):
        # WeChatGUI.__init__ would otherwise calibrate by screenshot on first run.
        return False

    def wake_chat_controls(self, allowed):
        """Use WeChat's own window toggle only on a verified, foreground, single-account shell."""
        import engine
        import win32api
        import win32gui
        import win32process

        hwnd, pid = self.main_hwnd, self.pid
        if not hwnd or not pid or uia_boot.low_integrity() is not False:
            return False
        last = getattr(self, '_last_chat_wake', None)
        if last and last[:2] == (hwnd, pid) and time.monotonic() - last[2] < 60:
            return False

        def bound():
            return ((self.main_hwnd, self.pid) == (hwnd, pid) and win32gui.IsWindow(hwnd)
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)

        def ready():
            return (bound() and not uia_boot._wechat_hidden(hwnd) and win32gui.GetForegroundWindow() == hwnd
                    and uia_boot.tree_state(hwnd, timeout=0.5, account_window=True, verified=True) == 'ok')

        def can_toggle(attempt):
            if not bound() or not allowed():
                return False
            # Ctrl+Alt+W is global. Never toggle another signed-in account, or
            # repeat the shortcut unless the first one actually hid our HWND.
            handles = [w['hwnd'] for w in uia_boot._iter_windows()]
            if uia_boot.account_window_candidates(win32gui, win32process, handles) != [(hwnd, pid)]:
                return False
            if not bound() or bool(attempt) != uia_boot._wechat_hidden(hwnd):
                return False
            if not attempt and win32gui.GetForegroundWindow() != hwnd:
                return False
            if any(win32api.GetAsyncKeyState(vk) & 0x8000 for vk in (1, 2, 16, 17, 18, 87, 91, 92)):
                return False
            self._last_chat_wake = (hwnd, pid, time.monotonic())
            return True

        if not bound() or self.last_uia_state != 'shell' or win32gui.GetForegroundWindow() != hwnd:
            return False
        if not uia_boot.wake_by_hotkey(hwnd, log=engine.log, wait=1.0, allowed=can_toggle, ready=ready):
            return False
        # The sender retrieves a fresh driver and rechecks the chat after this.
        return bool(bound() and allowed() and ready())

    def _get_uia(self, refresh=False):
        # A new chat event can replace the Qt provider under the same HWND.
        # Never cache a miss or reuse the previous provider across deliveries.
        import win32process

        self._uia = None
        self.last_uia_state = 'unreachable'
        hwnd, pid = self.main_hwnd, self.pid

        def bound():
            return (hwnd and pid and self.main_hwnd == hwnd and self.pid == pid
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)

        try:
            if not bound():
                return None
            driver = WeChatUIA(hwnd=hwnd)

            def read_current():
                # WeChatAuto's direct HWND anchor. The object checked here is
                # also the one passed to current_chat and the foreground sender.
                root = driver._anchor(hwnd)
                if (not root or int(root.NativeWindowHandle or 0) != hwnd
                        or int(root.ProcessId or 0) != pid or not bound()):
                    return 'unreachable', None
                state = uia_boot.tree_state(hwnd, timeout=0.85, account_window=True,
                                            verified=True, root=root, pid=pid)
                return state, root

            state, root = read_current()
            self.last_uia_state = state
            if state != 'ok':
                if not refresh or state != 'shell' or not bound():
                    return None
                last = getattr(self, '_last_provider_request', None)
                if last and last[:2] == (hwnd, pid) and time.monotonic() - last[2] < 3:
                    return None
                self._last_provider_request = (hwnd, pid, time.monotonic())
                if not wait_for_provider(hwnd, bound) or not bound():
                    return None
                state, root = read_current()
                self.last_uia_state = state
            if state != 'ok' or not bound():
                return None
            driver._win = root
            self._uia = driver
            return driver
        except Exception as exc:
            self.last_uia_state = 'unreachable'
            import engine
            engine.log_throttled('native-uia-refresh', '微信原生控件刷新失败：' + type(exc).__name__, ttl=30)
            return None
