"""Local WeBridge self-checks, diagnostic logs and support archives."""

import ctypes
from datetime import datetime
import importlib
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from zipfile import ZipFile, ZIP_DEFLATED

# The embedded Python's ._pth excludes the script directory in --uia mode.
if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from acp_client import find_harness, harness_home, resolve_workspace, WorkspaceError
from codex_client import find_codex
from delivery_status import NOTES
from desktop_client import APPS, installed_app
from wechat_accounts import account_directory


REQUIRED_MODULES = ('sqlite3', 'ssl', 'PIL', 'psutil', 'uiautomation', 'win32gui', 'winsdk.windows.media.ocr', 'wechatauto')
RUNTIME_FILES = ('python/python.exe', 'python/python312.dll', 'python/python312.zip',
                 'persona-runtime/node.exe', 'persona-runtime/persona.cjs', 'bridge_entry.py',
                 'harness_permissions.mjs', 'harness_models.cjs','group_behavior.py', 'computer_tasks.py', 'libraries/pypdf-7.2.0-py3-none-any.whl', 'voice/WeBridgeVoice.exe')
LOG_LIMIT = 4 * 1024 * 1024


def _hidden(command, timeout):
    return subprocess.run(command, capture_output=True, encoding='utf-8', errors='replace',
                          timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def chat_control_counts(hwnd, pid):
    """Limit diagnostics to structure. Do not retrieve window titles, chat names or values."""
    import win32gui
    import win32process
    import uiautomation as auto
    from uiautomation.uiautomation import _AutomationClient
    roots = [hwnd]
    def collect(child, unused):
        if (len(roots) < 12 and win32gui.IsWindowVisible(child)
                and win32process.GetWindowThreadProcessId(child)[1] == pid):
            roots.append(child)
        return True
    win32gui.EnumChildWindows(hwnd, collect, None)
    client = _AutomationClient.instance().IUIAutomation
    editor = client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, auto.ControlType.EditControl)
    session = client.CreatePropertyCondition(auto.PropertyId.ControlTypeProperty, auto.ControlType.ListControl)
    counts = dict(windows=len(roots), children=0, editors=0, lists=0, failed=0)
    # Some clients only expose Windows' default window and panes. A provider
    # count helps diagnose those shells, but is never evidence for sending.
    try:
        has_provider = ctypes.WinDLL('UIAutomationCore').UiaHasServerSideProvider
        has_provider.argtypes = [ctypes.c_void_p]
        has_provider.restype = ctypes.c_int
        counts['native_providers'] = sum(bool(has_provider(h)) for h in roots)
    except (OSError, AttributeError):
        pass
    try:
        import comtypes.client
        accessible = comtypes.client.GetModule('oleacc.dll').IAccessible
        get_object = ctypes.OleDLL('oleacc').AccessibleObjectFromWindow
        get_object.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(comtypes.GUID),
                               ctypes.POINTER(ctypes.POINTER(accessible))]
        for handle in roots:
            obj = ctypes.POINTER(accessible)()
            get_object(handle, 0xFFFFFFFC, ctypes.byref(accessible._iid_), ctypes.byref(obj))
            counts['legacy_children'] = max(counts.get('legacy_children', 0), obj.accChildCount)
    except Exception:
        pass
    for handle in roots:
        try:
            el = auto.ControlFromHandle(handle).Element
            if handle == hwnd:
                counts['children'] = el.FindAll(4, client.CreateTrueCondition()).Length
            counts['editors'] = max(counts['editors'], el.FindAll(7, editor).Length)
            counts['lists'] = max(counts['lists'], el.FindAll(7, session).Length)
        except Exception:
            counts['failed'] += 1
    return counts


def uia_probe(handle, selected, directory='', expected_pid=0):
    """Inspect the bound HWND, or discover the selected account read-only when stopped."""
    import psutil
    import win32gui
    import win32process
    import uia_boot
    from account_binding import database_owner, owned_windows
    from wechat_accounts import normalize_db_root

    if not account_directory({'wechatAccount': selected}):
        return {'ok': False, 'detail': '请先在微信桥接页选择登录账号。'}
    profile = Path(normalize_db_root(directory)) / selected if directory else None

    def matches(pid):
        try:
            process = psutil.Process(pid)
            if process.name().lower() not in {'weixin.exe', 'wechat.exe'}:
                return False
            match = database_owner(pid, profile)
            if match is not None:
                return match
            owners = {parent.parent for file in process.open_files() for parent in Path(file.path).parents
                      if parent.name.lower() == 'db_storage'}
            if not owners:
                return None
            return len(owners) == 1 and (owners == {profile} if profile else next(iter(owners)).name == selected)
        except (psutil.Error, OSError):
            return None

    hwnd = int(handle)
    if not hwnd:
        windows, reason = owned_windows(uia_boot, matches)
        if not windows:
            return {'ok': False, 'detail': reason}
        chosen = windows[0] if len(windows) == 1 else uia_boot.resolve_account_windows(windows)[0]
        if chosen is None:
            return {'ok': False, 'detail': '所选账号有多个候选窗口，无法唯一确认聊天主窗口。'}
        hwnd, expected_pid = chosen
    if not hwnd or not win32gui.IsWindow(hwnd):
        return {'ok': False, 'detail': '锁定窗口已经关闭，请打开所选账号的微信主窗口。'}
    if ctypes.windll.user32.IsHungAppWindow(ctypes.c_void_p(hwnd)):
        return {'ok': False, 'detail': '微信主窗口无响应。微信恢复后可重新检查原生 UIA。'}
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    if expected_pid and pid != int(expected_pid):
        return {'ok': False, 'detail': '微信窗口所属进程已改变，请重新检查。'}
    if matches(pid) is not True:
        return {'ok': False, 'detail': '无法证明这个微信窗口属于所选账号。'}
    if not uia_boot.is_wechat_account_window(win32gui, hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return {'ok': False, 'detail': '核验期间微信窗口已变化，请重新检查。'}
    evidence = {}
    state = uia_boot.tree_state(hwnd, timeout=1.5, account_window=True, verified=True, pid=pid, evidence=evidence)
    if not win32gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        return {'ok': False, 'detail': '读取控件时微信窗口已经变化，请重新检查。'}
    if state == 'login':
        return {'ok': False, 'detail': '当前窗口是微信登录页，请登录所选账号并打开聊天主窗口。'}
    if state == 'shell':
        try:
            counts = chat_control_counts(hwnd, pid)
        except Exception:
            counts = {}
        detail = '账号已核验，微信只提供了窗口外壳。'
        if counts and not counts['failed']:
            if counts['editors'] or counts['lists']:
                detail = '账号已核验。微信未提供可核验的聊天控件。'
            elif counts.get('native_providers') == 0:
                detail = '账号已核验，Windows 只读到窗口外壳，微信没有提供原生 UIA 控件。'
            detail += '检测到 %d 个编辑框、%d 个列表。' % (counts['editors'], counts['lists'])
        return {'ok': False, 'fallback': True, 'controls': counts, 'detail': detail + '桥接收到新消息时会重新检查，控件不可用时暂停发送。'}
    if state != 'ok':
        return {'ok': False, 'detail': '未能读取微信控件，请确认微信主窗口可用后重试。'}
    if evidence.get('chatEditor'):
        detail = ('已读到所选账号的会话列表和聊天输入框。' if evidence.get('sessionList')
                  else '已读到所选账号的聊天输入框，当前没有显示会话列表。')
    elif evidence.get('sessionList'):
        detail = '已读到所选账号的会话列表，未找到唯一的聊天输入框。请打开目标聊天后再检查。'
    else:
        detail = '已读到所选账号的聊天控件。'
    return {'ok': True, 'detail': detail, **evidence}


def run_uia(health, selected, directory=''):
    if not account_directory({'wechatAccount': selected}):
        return {'ok': False, 'detail': '请先在微信桥接页选择登录账号。'}
    if health.get('windowVerified') and (health.get('accountDir') != selected or not health.get('windowHandle')):
        return {'ok': False, 'detail': '当前桥接绑定的账号或窗口已改变，请刷新后重试。'}
    bound = health.get('windowVerified') is True
    try:
        probe = _hidden([sys.executable, '-B', __file__, '--uia',
                         str(health['windowHandle'] if bound else 0), selected, directory or '',
                         str((health.get('wechatPid') or 0) if bound else 0)], 12)
        return json.loads(probe.stdout.splitlines()[-1])
    except (IndexError, OSError, ValueError, subprocess.SubprocessError):
        return {'ok': False, 'detail': 'UIA 检查失败或超时，请展开微信主窗口再试。'}


def read_wechat_elevation(bound_pid):
    """Read the bound process token, or preflight a single visible WeChat process."""
    if os.name != 'nt':
        return None
    import psutil
    import pywintypes
    import win32api
    import win32con
    import win32gui
    import win32process
    import win32security

    def session(pid):
        value = ctypes.c_ulong()
        return value.value if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(value)) else None

    current = session(os.getpid())
    if current is None:
        return None

    def wechat_process(pid):
        try:
            return session(pid) == current and psutil.Process(pid).name().casefold() in {'weixin.exe', 'wechat.exe'}
        except (OSError, psutil.Error):
            return False

    def candidate(hwnd, pids):
        if win32gui.IsWindowVisible(hwnd) and not win32gui.GetWindow(hwnd, win32con.GW_OWNER):
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid not in pids and wechat_process(pid):
                pids.add(pid)

    try:
        if bound_pid:
            if not wechat_process(bound_pid):
                return None
            pid = bound_pid
        else:
            candidates = set()
            win32gui.EnumWindows(candidate, candidates)
            if len(candidates) != 1:
                return None
            pid = candidates.pop()
        process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            token = win32security.OpenProcessToken(process, win32con.TOKEN_QUERY)
            try:
                return bool(win32security.GetTokenInformation(token, win32security.TokenElevation))
            finally:
                token.Close()
        finally:
            process.Close()
    except (OSError, pywintypes.error):
        return None


def wechat_permission_check(bridge_elevated, wechat_elevated, preflight, restricted=False):
    if restricted:
        return {'name': '微信桥接权限', 'ok': False, 'detail':
                '桥接处于低完整性级别，Windows 可能阻止点击和粘贴。请从正常安装目录启动 WeBridge。'}
    labels = {True: '管理员权限', False: '普通权限', None: '未确认'}
    compatible = None if bridge_elevated is None or wechat_elevated is None else bridge_elevated or not wechat_elevated
    detail = f'微信：{labels[wechat_elevated]} · 桥接：{labels[bridge_elevated]}'
    if compatible is False:
        detail += '。微信权限更高，Windows 可能拦截界面操作。请用普通权限重新打开微信。'
    if preflight:
        detail += '（按 WeBridge 启动权限预检）'
    return {'name': '微信桥接权限', 'ok': compatible, 'detail': detail}


def path_info(install, state):
    result = []
    for label, path in (('安装目录', install), ('数据目录', state), ('程序设置', state / 'settings.json'),
                        ('内核日志', state / 'diagnostics'), ('桥接日志', state / 'transport/data/transport.log'),
                        ('聊天记录库', state / 'conversations.sqlite3'), ('备份目录', state.with_name(state.name + '-backups'))):
        total = 0
        try:
            exists = path.exists()
            if path.is_file():
                total = path.stat().st_size
            elif exists:
                for directory, folders, files in os.walk(path):
                    folders[:] = [name for name in folders if not (Path(directory) / name).is_symlink()]
                    for name in files:
                        try:
                            total += (Path(directory) / name).stat().st_size
                        except OSError:
                            continue
        except OSError:
            exists = False
        result.append({'name': label, 'path': str(path), 'bytes': total if exists else None})
    return result


def snapshot(install, state, settings, health, last_seen, ready, uptime, port):
    rows = []
    def add(name, ok, detail):
        rows.append({'name': name, 'ok': bool(ok), 'detail': detail})

    online = last_seen is not None and time.monotonic() - last_seen < 60
    selected = account_directory(settings)
    matching = bool(online and selected and health.get('accountDir') == selected)
    add('本地内核', True, f'端口 {port} · 已运行 {uptime} 秒')
    add('桥接在线', online, f'最后心跳 {int(time.monotonic() - last_seen)} 秒前' if online else '没有近期心跳。请到「微信桥接」查看。')
    add('接收监听', online and ready, '微信消息监听正在运行。' if online and ready else '尚未收到消息监听就绪状态。')
    missing = []
    for module in REQUIRED_MODULES:
        try:
            importlib.import_module(module)
        except Exception:
            missing.append(module)
    add('Python 依赖', not missing, '可以加载 ' + str(len(REQUIRED_MODULES)) + ' 个核心依赖。' if not missing else '加载失败：' + '、'.join(missing))
    verified = matching and health.get('windowVerified')
    bound_pid = health.get('wechatPid', 0) if verified else 0
    bridge_elevated = health.get('bridgeElevated') if online else bool(
        os.name == 'nt' and ctypes.windll.shell32.IsUserAnAdmin())
    from uia_boot import low_integrity
    restricted = health.get('bridgeLowIntegrity') if online else low_integrity()
    rows.append(wechat_permission_check(bridge_elevated, read_wechat_elevation(bound_pid), not online, restricted))
    window = health.get('windowState') if matching else ''
    add('微信窗口', window in {'可见', '已最小化'}, window or '尚未收到所选账号的窗口状态。')
    reason = health.get('accountReason') if matching else ''
    account = health.get('accountName') or selected
    add('微信账号', verified, (account + ' · ' + (reason or '窗口归属已核验')) if verified else
        (reason or ('等待核验所选账号。' if selected else '请先选择收发消息的微信账号。')))
    uia = health.get('uiaReady') if verified else None
    fallback = bool(verified and not uia and health.get('uiaShell'))
    rows.append({'name': 'UIA 可用', 'ok': uia, 'fallback': fallback, 'detail':
                 '桥接能读取所选账号的窗口控件。' if uia else
                 '尚未核验所选账号的窗口，暂时无法检查。' if uia is None else
                 '原生控件未暴露。收到新消息时将自动重查，控件不可用时不会输入。' if fallback else
                 '未能读取微信控件，可点「UIA 自检」重测。'})
    ffmpeg = (matching and health.get('ffmpeg')) or bool(shutil.which('ffmpeg') or
        (install / 'ffmpeg.exe').is_file() or list((install / 'python/Lib/site-packages/imageio_ffmpeg/binaries').glob('ffmpeg*.exe')))
    add('FFmpeg', ffmpeg, '转换微信媒体的组件可用。' if ffmpeg else '当前未检测到 FFmpeg，部分微信媒体转换可能受影响。')
    engine = settings.get('engine', 'deepseek')
    workspace_state = 'not_applicable'
    if isinstance(engine, str) and engine in APPS:
        label = APPS[engine][0]
        installed = bool(installed_app(engine))
        add('模型引擎', installed, '已找到 ' + label + ' Windows 客户端。' if installed else
            '未找到 ' + label + ' Windows 客户端。')
        if installed:
            rows.append({'name': '模型账号', 'ok': None,
                         'detail': '请在 ' + label + ' 确认登录，再用本机试聊验证。'})
        else:
            add('模型账号', False, '请先安装并登录 ' + label + '。')
    elif engine in ('codex', 'deepseek'):
        if engine == 'codex':
            label = 'Codex'
            installed = bool(find_codex(settings.get('codexPath', '')))
            account_path = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'auth.json'
        else:
            label = 'DeepSeek Harness'
            installed = bool(find_harness(settings.get('harness', '')))
            account_path = harness_home() / '.credentials.yaml'
        add('模型引擎', installed, '已找到 ' + label + '。' if installed else '未找到 ' + label + '。')
        signed_in = installed and account_path.is_file()
        add('模型账号', signed_in, '检测到 ' + label + ' 登录记录，有效性以实际请求为准。' if signed_in else
            '请在 ' + label + ' 桌面端登录。')
        try:
            _, workspace_state = resolve_workspace(state, settings, engine, prepare=False)
            detail = {'selected': '已找到手动选择的目录。', 'dsh_default': '已找到 DSH 默认项目。',
                      'automatic': '已找到 WeBridge 专用工作区。', 'scoped': '已找到会话隔离目录。',
                      'automatic_pending': '首次使用时会自动建立专用工作区，无需手动选目录。'}
            rows.append({'name': '引擎工作区', 'ok': None if workspace_state == 'automatic_pending' else True,
                         'detail': label + ' · ' + detail[workspace_state]})
        except WorkspaceError as error:
            workspace_state = error.code
            add('引擎工作区', False, str(error))
    else:
        add('模型引擎', False, '请在「模型与推理」选择可用引擎。')
    absent = [name for name in RUNTIME_FILES if not (install / name).is_file()]
    add('运行时清单', not absent, 'Python、Node.js、文档和语音组件齐备。' if not absent else '缺少：' + '、'.join(absent))
    wheelhouse = any((install / name).is_dir() for name in ('wheelhouse', 'runtime/wheelhouse', 'python/wheelhouse'))
    add('打包完整性', not absent and not wheelhouse, '运行组件齐备，安装目录无额外 wheelhouse。' if not absent and not wheelhouse else
        '安装包内含额外 wheelhouse。' if wheelhouse else '安装目录缺少运行组件。')
    try:
        bridge_version = version('wechatauto-replica')
    except PackageNotFoundError:
        bridge_version = '未找到'
    node = '未找到'
    try:
        node = _hidden([str(install / 'persona-runtime/node.exe'), '--version'], 3).stdout.strip() or node
    except (OSError, subprocess.SubprocessError):
        pass
    runtime = f"Python {platform.python_version()} · Node.js {node}\nWeChat Auto {bridge_version} · 端口 {port}"
    return {'items': rows, 'paths': path_info(install, state), 'runtime': runtime,
            'engine': engine if isinstance(engine, str) and engine in (*APPS, 'codex', 'deepseek') else 'unknown',
            'workspaceState': workspace_state}


def log_files(state):
    directory = state / 'diagnostics'
    core = sorted(
        [*directory.glob('webrige-*.jsonl'), *directory.glob('webridge-*.jsonl')],
        key=lambda path: (path.stem.split('-', 1)[1], path.name.startswith('webridge-')),
    )[-3:]
    data = state / 'transport/data'
    bridge = sorted(data.glob('transport.log*'), key=lambda p: (p.name != 'transport.log', p.name))[:3]
    bridge += sorted(data.glob('bridge.log*'))[:3]
    bridge = bridge + [data / name for name in ('transport-boot.log', 'bridge-crash.log',
                                                   'bridge-hang.log', 'uia-fault.log', 'uia-selftest.log')]
    return [(path, source) for files, source in ((core, '内核'), (bridge, '桥接')) for path in files if path.is_file()]


def lines(path):
    try:
        with path.open('rb') as stream:
            offset = max(0, stream.seek(0, os.SEEK_END) - LOG_LIMIT)
            stream.seek(offset)
            if offset:
                stream.readline()
            return stream.read(LOG_LIMIT).decode('utf-8', errors='replace').splitlines()
    except OSError:
        return []


def log_entries(state):
    entries = []
    for path, source in log_files(state):
        for line in lines(path)[-2000:]:
            if source == '内核':
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    text = row.get('message') or ' · '.join(row.get(key, '') for key in ('event', 'stage', 'status')).strip(' ·')
                    entries.append({'time': row.get('when', '')[:19], 'source': source, 'text': text[:500],
                                    'error': row.get('event') == 'error' or row.get('status') in {'failed', 'error', 'uncertain'}})
            elif line.strip():
                entries.append({'time': line[:19] if line[:4].isdigit() else '', 'source': source, 'text': line[:500],
                                'error': any(word in line.lower() for word in ('error', 'warn', '失败', '异常', '不确定', '超时', '✗'))})
    entries.sort(key=lambda row: row['time'])
    return entries[-5000:]


def safe_delivery_entry(line):
    """Rebuild known delivery fields only. Discard chat identifiers, paths and arbitrary text."""
    stamp = re.match(r'^(?:\d{4}-\d\d-\d\d[ T])?\[?(\d\d:\d\d:\d\d)', line)
    prefix = stamp.group(0).lstrip('[') + ' ' if stamp else ''
    failure = re.search(r'微信回复未发出[：:]\s*len=\d+\s+([a-z0-9_]+)\s*$', line)
    if failure and failure[1] in NOTES:
        return prefix + '[delivery] stage=text result=failed reason=' + failure[1]
    match = re.search(r'\[(delivery|sticker)\] stage=(receipt|text|delivery|voice|background|pat|foreground|resolve_target|cancel|editor)'
                      r'(?: elapsed_ms=([0-9]{1,9}))? result=(confirmed|unconfirmed|failed|uncertain|handled|skip|skipped|submitted|prepare|cancelled|blocked|sent|not_sent)'
                      r'(?=\s|$)', line)
    if not match:
        return ''
    reason = re.search(r' reason=([a-z0-9_]+)(?=\s|$)', line[match.end():])
    allowed = ('send_failed', 'no_job_in_reply', 'chat_name_unresolved', 'reply_delivery_stopped',
               'cancel_request_failed', 'wechat_unverified', 'voice_may_have_sent')
    suffix = ' reason=' + reason[1] if reason and (reason[1] in NOTES or reason[1] in allowed) else ''
    return prefix + match[0] + suffix


def export_logs(state, report, raw):
    folder = state / 'diagnostics'
    folder.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime('WeBridge-诊断-%Y%m%d-%H%M%S-%f.zip')
    target = folder / name
    with ZipFile(target, 'x', compression=ZIP_DEFLATED) as archive:
        safe = {'runtime': report['runtime'], 'checks': [{'name': row['name'], 'ok': row['ok']} for row in report['items']],
                'sizes': [{'name': row['name'], 'bytes': row['bytes']} for row in report['paths']]}
        if report.get('engine') in (*APPS, 'codex', 'deepseek', 'unknown'):
            safe['engine'] = report['engine']
        if report.get('workspaceState') in ('not_applicable', 'selected', 'dsh_default', 'automatic',
                                             'automatic_pending', 'scoped', 'automatic_unavailable',
                                             'scoped_missing', 'selected_missing'):
            safe['workspaceState'] = report['workspaceState']
        if re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){2,3}', str(report.get('appVersion', ''))):
            safe['appVersion'] = str(report['appVersion'])
        archive.writestr('diagnostics.json', json.dumps(safe, ensure_ascii=False, indent=2))
        for path, source in log_files(state):
            entries = lines(path)
            if not raw:
                if source == '桥接':
                    entries = [entry for line in entries if (entry := safe_delivery_entry(line))]
                else:
                    safe_entries = []
                    for line in entries:
                        try:
                            entry = json.loads(line)
                            safe_entries.append(json.dumps({key: entry[key] for key in ('when', 'event', 'stage', 'status', 'state')
                                                            if key in entry}, ensure_ascii=False))
                        except (ValueError, TypeError):
                            continue
                    entries = safe_entries
            archive.writestr(('core/' if source == '内核' else 'bridge/') + path.name, '\n'.join(entries))
    return target


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        print(json.dumps(uia_probe(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else '',
                                  int(sys.argv[5]) if len(sys.argv) > 5 else 0), ensure_ascii=False))
    except Exception as error:
        print(json.dumps({'ok': False, 'detail': '无法读取所选窗口的 UIA 控件（' + type(error).__name__ + '）。'},
                         ensure_ascii=False))
