"""DeepSeek Harness ACP adapter. Harness owns model login and tools."""

import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time

from attachments import make_directory


IMAGE_FORMATS = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}
INLINE_IMAGE_BYTES = 8 * 1024 * 1024

# 模型「说要去查」却没调用任何工具时，用户会一直等。只抓明确的承诺句，
# 闲聊里的「我在看月亮」这类不能误判（宁可漏，不可误触发一轮重跑）。
PROMISE = re.compile(
    r'(?:我|让我|等我|等会|等下)[^。！？\n]{0,6}(?:去|来)[^。！？\n]{0,3}(?:查|搜|看|确认|核实|找)'
    r'|(?:我这就|马上|立刻|现在就|稍后|待会|等会儿)[^。！？\n]{0,8}(?:查|搜|看|确认|核实|找|去|给你|告诉你)'
    r'|(?:查|搜)(?:一下|一查|一搜)?[^。！？\n]{0,4}(?:再|然后)[^。！？\n]{0,6}(?:给你|告诉你|回你|回复你)'
    r'|(?:查|搜)(?:一下|一查|一搜)?[^。！？\n]{0,4}(?:再|后|完)[^。！？\n]{0,4}(?:告诉|说|回)(?:你|您)'
    r'|请?稍等|稍等一下|等我一下|等我一会儿|马上回来'
)
PROMISE_NOTE = (
    '你上一条回复承诺要去查/让用户稍等，但本轮没有调用任何工具，用户不会再收到后续消息。'
    '现在用本轮已授权且可用的工具完成，在同一条回复里给出实际结果。'
    '如果确实做不到，就直接说明做不到，不要再说「稍等」「我去查」「随后告诉你」。')


def selected_model(value):
    try:
        pair = json.loads(value or 'null')
    except (TypeError, ValueError):
        return '', ''
    if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(item, str) and item for item in pair):
        return '', ''
    return tuple(pair)


def inline_image(path, mime):
    if mime not in IMAGE_FORMATS:
        return None
    try:
        if path.stat().st_size <= INLINE_IMAGE_BYTES:
            data = path.read_bytes()
            if not data:
                return None
        else:
            from PIL import Image, ImageOps

            with Image.open(path) as original:
                if original.width * original.height > 40_000_000:
                    return None
                photo = ImageOps.exif_transpose(original)
                # Preserve long screenshots when they fit. Budget pixels, not the long edge.
                scale = (12_000_000 / (photo.width * photo.height)) ** 0.5
                if scale < 1:
                    photo.thumbnail((max(1, int(photo.width * scale)), max(1, int(photo.height * scale))))
                photo = photo.convert('RGB')
                for quality in (90, 78):
                    with BytesIO() as buffer:
                        photo.save(buffer, 'JPEG', quality=quality)
                        data = buffer.getvalue()
                    if len(data) <= INLINE_IMAGE_BYTES:
                        break
                    factor = (0.9 * INLINE_IMAGE_BYTES / len(data)) ** 0.5
                    photo.thumbnail((max(1, int(photo.width * factor)), max(1, int(photo.height * factor))))
            mime = 'image/jpeg'
    except (ImportError, OSError, ValueError):
        return None
    if len(data) > INLINE_IMAGE_BYTES:
        return None
    return {'type': 'image', 'data': base64.b64encode(data).decode('ascii'), 'mimeType': mime}


def number(value):
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return 0


def desktop_launcher(executable):
    executable = Path(executable).resolve(strict=True)
    if not executable.is_file():
        raise ValueError('请选择引擎程序文件。')
    resources = executable.parent / 'resources'
    name = executable.name.casefold()
    if name == 'deepseek harness.exe' and (resources / 'app.asar').is_file():
        cli = resources / 'app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'
    elif name == 'dsh desktop.exe':
        cli = resources / 'app/lib/desktop-cli.js'
        if not cli.is_file() or not (resources / 'app/node_modules/@deepseek-ai/dsh/lib/bin.js').is_file():
            raise ValueError('DSH Desktop 缺少随附的 Harness 命令行组件。')
    else:
        raise ValueError('请选择受支持的 DeepSeek Harness.exe 或 DSH Desktop.exe。')
    return [str(executable), '--expose-internals', str(cli)]


def dsh_desktop_shortcuts():
    if os.name != 'nt':
        return []
    try:
        import pythoncom
        from win32com.shell import shell, shellcon
    except ImportError:
        return []
    targets = []
    pythoncom.CoInitialize()
    try:
        for folder in (shellcon.CSIDL_PROGRAMS, shellcon.CSIDL_COMMON_PROGRAMS):
            try:
                shortcut = Path(shell.SHGetFolderPath(0, folder, None, 0)) / 'DSH Desktop.lnk'
                if not shortcut.is_file():
                    continue
                link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                                  shell.IID_IShellLink)
                link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(shortcut))
                target, _ = link.GetPath(0)
                if target and Path(target).is_absolute() and Path(target).name.casefold() == 'dsh desktop.exe':
                    targets.append(target)
            except (OSError, pythoncom.com_error):
                continue
    finally:
        pythoncom.CoUninitialize()
    return targets


def find_harness(custom=''):
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')
    program_files = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))
    candidates = [custom, local / 'Programs/DeepSeek Harness/DeepSeek Harness.exe',
                  program_files / 'DeepSeek Harness/DeepSeek Harness.exe',
                  local / 'Programs/DSH Desktop/DSH Desktop.exe', program_files / 'DSH Desktop/DSH Desktop.exe']

    def first_usable(paths):
        for candidate in filter(None, paths):
            try:
                return desktop_launcher(candidate)[0]
            except (OSError, TypeError, ValueError):
                continue
        return ''

    return first_usable(candidates) or first_usable(dsh_desktop_shortcuts())


def harness_home():
    return Path(os.environ.get('DSH_HOME') or Path.home() / '.dsh')


def workspaces(home):
    try:
        data = json.loads((home / 'storages/workspace.json').read_text(encoding='utf-8-sig'))
        records = data['tables']['workspaces']
        default = data['global'].get('defaultWorkspaceId')
        order = data['global'].get('workspaceIds', [])
        if not isinstance(records, dict) or not isinstance(order, list):
            return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    result = []
    for key in dict.fromkeys(k for k in [default] + order + list(records) if isinstance(k, str)):
        item = records.get(key)
        if not isinstance(item, dict):
            continue
        place = item.get('path')
        try:
            if not isinstance(place, str) or not Path(place).is_absolute() or not Path(place).is_dir():
                continue
        except (OSError, ValueError):
            continue
        result.append({'path': place, 'title': item.get('title') or Path(place).name,
                       'default': key == default, 'lastUsed': number(item.get('updatedAt'))})
    return result


class AcpError(RuntimeError):
    pass


class WorkspaceError(AcpError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def resolve_workspace(state, settings, engine, home=None, *, prepare=True):
    """Return the effective directory and a path-free source for diagnostics."""
    if engine not in ('deepseek', 'codex'):
        raise ValueError('Unexpected workspace engine')
    restricted = settings.get('capability', 'owner') != 'owner'
    key = 'workspace' if restricted or engine == 'deepseek' else 'codexWorkspace'
    label = 'DSH' if engine == 'deepseek' else 'Codex'
    picked = settings.get(key)
    empty = picked is None or (isinstance(picked, str) and not picked.strip())
    if restricted or not empty:
        # A stale explicit selection must never open some other user project.
        try:
            if isinstance(picked, str) and picked.strip():
                folder = Path(picked)
                if folder.is_absolute() and folder.is_dir():
                    return str(folder.resolve(strict=True)), 'scoped' if restricted else 'selected'
        except (OSError, ValueError, RuntimeError):
            pass
        if restricted:
            raise WorkspaceError('scoped_missing', f'当前会话没有可用的 {label} 隔离工作区。')
        raise WorkspaceError('selected_missing', f'{label} 已选工作区不可用。请在「模型与推理」重新选目录或恢复默认工作区，然后点「保存」。')

    if engine == 'deepseek':
        project = next((item for item in workspaces(home or harness_home()) if item['default']), None)
        if project:
            try:
                return str(Path(project['path']).resolve(strict=True)), 'dsh_default'
            except (OSError, ValueError, RuntimeError):
                pass
    folder = Path(state) / ('dsh-workspace' if engine == 'deepseek' else 'codex-workspace')
    try:
        # Never follow redirects. Diagnostics and group requests only inspect the path.
        folder = folder.absolute()
        for part in reversed((folder, *folder.parents)):
            try:
                info = part.lstat()
            except FileNotFoundError:
                if prepare:
                    return str(make_directory(folder).resolve(strict=True)), 'automatic'
                return str(folder), 'automatic_pending'
            if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Unavailable directory')
        return str(folder.resolve(strict=True)), 'automatic'
    except (OSError, ValueError, RuntimeError) as error:
        raise WorkspaceError('automatic_unavailable', f'无法使用 {label} 专用工作区。请检查 WeBridge 数据目录权限，或在「模型与推理」选择可用目录并保存。') from error


class SessionResumeError(AcpError):
    """A saved session could not be resumed."""


class MissingSessionError(SessionResumeError):
    """The engine explicitly reported that the saved session no longer exists."""


def session_missing(error):
    data = error.get('data')
    if isinstance(data, dict) and data.get('code') in ('session_not_found', 'session_expired'):
        return True
    message = str(error.get('message') or '').strip().casefold()
    return bool(re.fullmatch(
        r'(?:unknown session|no such session)(?::\s*\S+)?'
        r'|session(?:\s+[\w.-]+)?\s+(?:not found|does not exist|(?:has )?expired)(?::\s*\S+)?[.!]?',
        message))


class TurnInterrupted(Exception):
    """A newer message has replaced a reply that has not been sent."""


def config_option(options, *names):
    return next((option for option in options if option.get('id') in names or option.get('category') in names), {})


def choices(option):
    result = []
    for entry in option.get('options') or []:
        if isinstance(entry.get('options'), list):
            result.extend(choices(entry))
        elif isinstance(entry.get('value'), str):
            result.append({'id': entry['value'], 'name': entry.get('name') or entry['value'],
                           'description': entry.get('description') or ''})
    return result


def model_choices(option):
    """Keep the opaque ACP value; names alone are not unique across providers."""
    labels = {'deepseek-account': 'DSH 账号', 'deepseek-official': 'API Key'}
    groups = {group.get('group'): group.get('name') for group in option.get('options') or []
              if group.get('group') and isinstance(group.get('options'), list)}
    models = choices(option)
    for item in models:
        provider, _ = selected_model(item['id'])
        source = labels.get(provider) or groups.get(provider) or provider
        if source:
            item['name'] += ' · ' + source
    return models


def acp_error_message(error):
    detail = (str(error.get('message', '')) + ' ' + str(error.get('data', ''))).casefold()
    credential_error = any(term in detail for term in (
        'credential', 'api key', 'api_key', 'sign-in', 'sign in', 'log in', 'logged in', 'unauth', '401'))
    if 'deepseek_api_key' in detail or (credential_error and 'deepseek-official' in detail):
        return ('所选模型使用 DeepSeek API Key。请在模型列表选带「DSH 账号」的版本，'
                '或在 DSH 配置此 API Key。')
    if 'model_unavailable' in detail or 'model unavailable' in detail:
        return '当前模型在 DSH 中不可用，请刷新「模型与推理」并选择可用的模型。'
    if 'transport' in detail or 'econn' in detail or 'network' in detail or 'socket' in detail:
        return 'DSH 账号服务连接失败（网络或服务端波动），这条没有发出去，请稍后重试。'
    if credential_error:
        if 'deepseek-account' in detail or any(term in detail for term in ('sign-in', 'sign in', 'log in', 'logged in')):
            return 'DSH 账号登录状态不可用，请在 DSH Desktop 确认登录后重试。'
        return '所选模型的认证失败，请检查 DSH 中这个模型对应的登录状态或 API Key。'
    if any(term in detail for term in ('session', 'not found', 'invalid params')):
        return '该 Harness 会话暂时无法打开。'
    return 'DeepSeek Harness 未完成请求，请检查其运行和网络状态。'


class AcpClient:
    """One ACP process at a time. Commands, updates and permission replies share stdio."""

    def __init__(self, child, stopping, on_event, permissions):
        self.child = child
        self.stopping = stopping
        self.on_event = on_event
        self.permissions = permissions
        self.frames = queue.Queue()
        self.sequence = 0
        self.answers = []
        self.tool_calls = {}
        self.turn_tools = 0
        self.last_tools = 0
        self.active_session = None
        self.control = None
        self.inline_images = False
        self.policy_ready = threading.Event()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        self.diagnostics = threading.Thread(target=self.read_diagnostics, daemon=True)
        self.diagnostics.start()

    def read_diagnostics(self):
        if self.child.stderr is not None:
            for line in self.child.stderr:
                if line.strip() == 'WEBRIGE_PERMISSIONS_READY':
                    self.policy_ready.set()

    def read(self):
        try:
            for line in self.child.stdout:
                try:
                    frame = json.loads(line)
                    if isinstance(frame, dict):
                        self.frames.put(frame)
                except (UnicodeError, ValueError):
                    continue
        finally:
            self.frames.put(None)

    def write(self, **fields):
        try:
            self.child.stdin.write(json.dumps(dict(jsonrpc='2.0', **fields), ensure_ascii=False) + '\n')
            self.child.stdin.flush()
        except (ValueError, OSError) as exc:
            raise AcpError('与 DeepSeek Harness 的连接已关闭。') from exc

    def call(self, method, params, timeout=35):
        self.sequence += 1
        sequence = self.sequence
        self.write(id=sequence, method=method, params=params)
        deadline = time.monotonic() + timeout
        while not self.stopping.is_set():
            if self.control and self.control.cancelled.is_set():
                if self.active_session:
                    try:
                        self.write(method='session/cancel', params={'sessionId': self.active_session})
                    except AcpError:
                        pass
                raise TurnInterrupted()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AcpError('DeepSeek Harness 等待超时。')
            try:
                frame = self.frames.get(timeout=min(remaining, 0.2))
            except queue.Empty:
                continue
            if frame is None:
                raise AcpError('DeepSeek Harness 已退出。请检查安装版本与登录状态。')
            if 'method' in frame:
                self.handle(frame)
            elif frame.get('id') == sequence:
                if error := frame.get('error'):
                    if method == 'session/resume' and isinstance(error, dict) and session_missing(error):
                        raise MissingSessionError('DeepSeek Harness 的原会话已失效。')
                    raise AcpError(acp_error_message(error))
                return frame.get('result') or {}
        raise AcpError('已停止。')

    def handle(self, frame):
        method, params = frame.get('method'), frame.get('params') or {}
        if 'id' in frame:
            if method == 'session/request_permission':
                choice = None
                if params.get('sessionId') == self.active_session:
                    requested = params.get('toolCall') or {}
                    tool_call = dict(self.tool_calls.get(requested.get('toolCallId'), {}), **requested)
                    choice = self.permissions(dict(params, toolCall=tool_call))
                reply = {'outcome': 'selected', 'optionId': choice} if choice else {'outcome': 'cancelled'}
                self.write(id=frame['id'], result={'outcome': reply})
            else:
                self.write(id=frame['id'], error={'code': -32601, 'message': 'Method not supported'})
            return
        if method != 'session/update' or params.get('sessionId') != self.active_session:
            return
        update = params.get('update') or {}
        if update.get('sessionUpdate') == 'agent_message_chunk':
            content = update.get('content') or {}
            if content.get('type') == 'text' and isinstance(content.get('text'), str):
                self.answers.append(content['text'])
        elif update.get('sessionUpdate') == 'tool_call':
            self.turn_tools += 1
            title = str(update.get('title') or '').casefold()
            if self.control and update.get('kind') not in {'read', 'search', 'fetch', 'think'} and not any(
                    title == name or title.endswith('__' + name) for name in ('ocr', 'computer_info', 'read', 'glob', 'grep')):
                self.control.protect()
            if identifier := update.get('toolCallId'):
                self.tool_calls[identifier] = {key: update[key] for key in ('title', 'rawInput') if key in update}
            self.on_event('tool', message=str(update.get('title') or '正在调用工具')[:240])
        elif update.get('sessionUpdate') == 'tool_call_update':
            if record := self.tool_calls.get(update.get('toolCallId')):
                record.update({key: update[key] for key in ('title', 'rawInput') if key in update})

    def prompt(self, identifier, parts, control=None):
        self.active_session = identifier
        self.control = control
        self.answers = []
        self.tool_calls.clear()
        self.turn_tools = 0
        try:
            done = self.call('session/prompt', {'sessionId': identifier, 'prompt': parts}, timeout=300)
            self.last_tools = self.turn_tools
            result = ''.join(self.answers).strip()
            if not result:
                raise AcpError('Harness 没有返回可发送的回复。')
            if done.get('stopReason') == 'cancelled':
                raise AcpError('Harness 已取消这轮回复。')
            return result
        finally:
            self.active_session = None
            self.control = None
            self.answers = []
            self.tool_calls.clear()

    def close(self):
        try:
            self.child.stdin.close()
        except OSError:
            pass
        try:
            self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()
        self.reader.join(timeout=2)
        self.diagnostics.join(timeout=2)
        self.child.stdout.close()
        if self.child.stderr is not None:
            self.child.stderr.close()


def harness_command(executable, runtime):
    argv = desktop_launcher(executable)
    # The unpacked Desktop CLI clears ELECTRON_RUN_AS_NODE. The DSH Windows
    # sandbox runner then uses process.execPath to launch a second JS process.
    # Give it a real Node executable. The older ASAR CLI requires Electron.
    if Path(executable).name.casefold() == 'dsh desktop.exe' and runtime.is_file():
        argv[0] = str(runtime)
    return argv


class Harness:
    def __init__(self, state, stopping, on_event, permissions, home=None, provider='deepseek-account', tools=None):
        self.state = state
        self.stopping = stopping
        self.on_event = on_event
        self.permissions = permissions
        self.home = home or harness_home()
        self.provider = provider
        self.model_profile = {}
        self.profile_key = None
        self.tools = tools
        self.client = None
        self.signature = ''
        self.loaded = {}
        self.ensure_lock = threading.Lock()

    def prewarm(self, settings, system=''):
        """空闲时先把 ACP 服务进程拉起来，第一条消息就不用再等冷启动。"""
        self.ensure(settings, system or '')

    def workspace(self, settings):
        return resolve_workspace(self.state, settings, 'deepseek', self.home)[0]

    def read_model_profile(self, argv, env):
        # Desktop and ACP have separate profiles. Let DSH's own adapter expand
        # the configured models; never load the desktop's plugins or tool policy.
        path = self.home / 'profiles/desktop/cordis.patch.yml'
        try:
            stat = path.stat()
        except FileNotFoundError:
            self.profile_key, self.model_profile = None, {}
            return
        key = (argv[0], argv[2], stat.st_mtime_ns, stat.st_size)
        if key == self.profile_key:
            return
        reader = Path(__file__).with_name('harness_models.cjs')
        try:
            result = subprocess.run([argv[0], str(reader), argv[2], str(path)], env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=6, check=True)
            self.model_profile = json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise AcpError('无法读取 DSH 的模型配置，请在 DSH 中检查模型设置后刷新。') from error
        self.profile_key = key

    def configured_route(self, settings):
        provider, model = selected_model(settings.get('modelChoice'))
        if provider:
            return provider, model
        if self.model_profile.get('provider') and self.model_profile.get('model'):
            return self.model_profile['provider'], self.model_profile['model']
        return self.provider, settings.get('model') or 'deepseek-v4-flash'

    def default_effort(self, route, options):
        profile = self.model_profile
        if route == (profile.get('provider'), profile.get('model')):
            effort = profile.get('reasoning')
            if effort and any(row['id'] == effort for row in choices(options)):
                return effort
        return ''

    def ensure(self, settings, system):
        with self.ensure_lock:
            return self._ensure_locked(settings, system)

    def _ensure_locked(self, settings, system):
        executable = find_harness(settings.get('harness', ''))
        if not executable:
            raise AcpError('未找到可用的 DeepSeek Harness 或 DSH Desktop。可在「模型与推理 → 高级设置」选择引擎程序。')
        workspace = self.workspace(settings)
        mode = 'read-only' if settings.get('permission') == 'read-only' else 'workspace-write'
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith(
               ('DSH_', 'ELECTRON_', 'NODE_OPTIONS', 'NODE_PATH', 'WEBRIGE_DEEPSEEK'))}
        env.update(DSH_HOME=str(self.home), DSH_PERMISSION_MODE=mode)
        runtime = Path(__file__).resolve().parent / 'persona-runtime' / 'node.exe'
        argv = harness_command(executable, runtime)
        if Path(argv[0]) != runtime:
            env['ELECTRON_RUN_AS_NODE'] = '1'
        self.read_model_profile(argv, env)
        provider, model = self.configured_route(settings)
        scope = settings.get('capability', 'owner')
        binding_text = getattr(system, 'binding_text', system)
        # Display-only product name changes should not invalidate native sessions.
        tools_stamp = [hashlib.sha256(Path(__file__).with_name(name).read_bytes()
                                      .replace(b'WeBridge', b'Webrige')).hexdigest()
                       for name in ('wechat_tools.py', 'harness_permissions.mjs')]
        stamp = hashlib.sha256(json.dumps([executable, workspace, binding_text, settings.get('persona'), provider, model, mode, scope, tools_stamp],
                                         ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
        signature = (stamp, system, self.profile_key)
        if self.client and self.signature == signature and self.client.child.poll() is None:
            return workspace, stamp
        self.close()
        guard = Path(__file__).with_name('harness_permissions.mjs').resolve(strict=True)
        rows = [{'id': 'acp', 'config': {'provider': provider, 'model': model}},
                {'id': 'system-prompt', 'config': {'personaPrefix': system}},
                {'id': 'sandbox-policy', 'config': {'mode': mode, 'workspaceRoot': workspace}},
                {'id': 'approval', 'config': {'policy': 'ask'}},
                {'insert': [{'id': 'webrige-tool-permissions', 'name': guard.as_uri(),
                             'config': {'workspace': workspace, 'trusted': mode == 'workspace-write', 'scope': scope}}]}]
        if providers := self.model_profile.get('providers'):
            rows.append({'id': 'llm-pi-ai', 'config': {'providers': providers}})
        profile = 'webrige' if scope == 'owner' else 'webrige-restricted'
        argv.extend(['--profile', profile])
        if not (self.home / 'profiles' / profile / 'package.json').is_file():
            argv.extend(['--from-default-profile', 'acp'])
        # Catalog discovery and conversations may initialize concurrently.
        patch = tempfile.NamedTemporaryFile(dir=self.state, suffix='.json', mode='w', encoding='utf-8', delete=False)
        try:
            with patch:
                json.dump(rows, patch, ensure_ascii=False)
            argv.extend(['--patch', patch.name])
            process = subprocess.Popen(argv, cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.client = AcpClient(process, self.stopping, self.on_event, self.permissions)
            initialized = self.client.call('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                                                          'clientInfo': {'name': 'WeBridge', 'version': '1.0'}})
            self.client.inline_images = (initialized.get('agentCapabilities', {}).get('promptCapabilities', {})
                                         .get('image') is True)
            if not self.client.policy_ready.wait(3):
                raise AcpError('Harness 未能加载 WeBridge 的工具授权规则。请检查 Harness 版本。')
        except BaseException:
            self.close()
            raise
        finally:
            Path(patch.name).unlink(missing_ok=True)
        self.signature = signature
        self.on_event('engine', message='DeepSeek Harness 已连接', workspace=workspace)
        return workspace, stamp

    def select_config(self, session, options, model='', reasoning=''):
        for names, value in ((('model',), model), (('reasoning_effort', 'thought_level'), reasoning)):
            if not value:
                continue
            option = config_option(options, *names)
            if value == option.get('currentValue'):
                continue
            if value not in {item['id'] for item in choices(option)}:
                raise AcpError('当前 Harness 未提供所选的模型或推理程度，请刷新「模型与推理」。')
            updated = self.client.call('session/set_config_option', {'sessionId': session, 'configId': option['id'], 'value': value})
            options = updated.get('configOptions', options)
            if config_option(options, *names).get('currentValue') != value:
                raise AcpError('DeepSeek Harness 未确认所选的模型或推理档位。')
        return options

    def catalog(self, settings, system, selected=''):
        # A saved selection may have disappeared. Start from the current DSH
        # default so the user can still refresh and choose a replacement.
        workspace, _ = self.ensure(dict(settings, modelChoice=''), system)
        session = self.client.call('session/new', {'cwd': workspace, 'mcpServers': []})
        identifier = session['sessionId']
        try:
            options = session.get('configOptions', [])
            missing = selected and not any(row['id'] == selected for row in choices(config_option(options, 'model')))
            if selected and not missing:
                options = self.select_config(identifier, options, selected)
            model = config_option(options, 'model')
            reasoning = config_option(options, 'reasoning_effort', 'thought_level')
            current = model.get('currentValue', '')
            result = {'models': model_choices(model), 'currentModel': current,
                      'reasoning': [r for r in choices(reasoning) if r['id']] if not missing else [],
                      'currentReasoning': self.default_effort(selected_model(current), reasoning)
                                          or reasoning.get('currentValue', '')}
            if missing:
                result.update(message='DSH 已不再提供所选模型，请重新选择。', currentReasoning='')
            return result
        finally:
            self.client.call('session/close', {'sessionId': identifier})

    def mcp_servers(self, scope='owner'):
        if not self.tools or scope == 'chat':
            return []
        script = Path(__file__).with_name('wechat_tools.py').resolve(strict=True)
        return [{'name': 'webrige_wechat', 'command': sys.executable, 'args': ['-B', str(script)],
                 'env': [{'name': key, 'value': value}
                         for key, value in dict(self.tools, WEBRIGE_TOOL_SCOPE=scope).items()]}]

    def vision_candidates(self, options, model_choice, configured):
        """同一 provider 下，DSH 配置里声明了 image 输入的候选模型。

        不再只认 DeepSeek 账号登录的 provider：任何 provider 只要在 DSH
        配置的 input 列表里声明了 image，其模型就可以作为看图候选。
        实际的图片直传能力仍以 ACP initialize 的 promptCapabilities.image
        为准 —— 切换候选后再核对 self.client.inline_images。
        """
        supported = set()
        providers = self.model_profile.get('providers') or {}
        for provider, info in providers.items():
            models = (info or {}).get('models') or []
            if isinstance(models, dict):
                models = models.values()
            for entry in models:
                if isinstance(entry, dict) and entry.get('id') and 'image' in (entry.get('input') or []):
                    supported.add((str(provider), str(entry['id'])))
        for name in ('deepseek-flash', 'deepseek-v4-flash-vision-exp'):
            supported.add((self.provider, name))
        selected = selected_model(model_choice)
        if not selected[0]:
            selected = configured
        return [option['id'] for option in choices(config_option(options, 'model'))
                if selected_model(option['id']) in supported
                and selected_model(option['id'])[0] == selected[0]
                and selected_model(option['id']) != selected]

    def open_session(self, identifier, workspace, mcp):
        params = {'cwd': workspace, 'mcpServers': mcp}
        if not identifier:
            response = self.client.call('session/new', params)
            identifier = response['sessionId']
            self.loaded[identifier] = response.get('configOptions', [])
        elif identifier not in self.loaded:
            try:
                response = self.client.call('session/resume', dict(params, sessionId=identifier))
            except MissingSessionError:
                raise
            except AcpError as error:
                raise SessionResumeError('DeepSeek Harness 暂时无法恢复原来的会话，本轮未提交。') from error
            self.loaded[identifier] = response.get('configOptions', [])
        return identifier, self.loaded[identifier]

    def execute(self, settings, system, previous, remember, text, context, attachments=(), control=None):
        workspace, stamp = self.ensure(settings, system)
        mcp = self.mcp_servers(settings.get('capability', 'owner'))
        model, reasoning = settings.get('modelChoice', ''), settings.get('reasoning', '')
        images = {item['path']: inline_image(Path(item['path']), item['mime'])
                  for item in attachments if item['mime'].startswith('image/')}
        if model or reasoning:
            stamp += ':' + hashlib.sha256(json.dumps([model, reasoning]).encode('utf-8')).hexdigest()
        saved = previous(stamp)
        try:
            try:
                identifier, options = self.open_session(saved, workspace, mcp)
            except MissingSessionError:
                if control and (control.cancelled.is_set() or not control.authorized()):
                    raise TurnInterrupted()
                identifier, options = self.open_session(None, workspace, mcp)
                self.on_event('log', stage='engine', status='session_reset',
                              message='DeepSeek Harness 的原会话已失效，本轮用此聊天的历史建立新会话。')
            if identifier != saved:
                remember(stamp, identifier)
            configured = self.configured_route(settings)
            requested = model or next((option['id'] for option in choices(config_option(options, 'model'))
                                       if selected_model(option['id']) == configured), '')
            vision = ''
            candidates = (self.vision_candidates(options, model, configured)
                          if any(images.values()) and not self.client.inline_images else [])
            if candidates:
                self.client.call('session/close', {'sessionId': identifier})
                self.loaded.pop(identifier, None)
                switched = ''
                for candidate in candidates:
                    try:
                        self.ensure(dict(settings, modelChoice=candidate), system)
                    except (AcpError, OSError):
                        continue
                    if self.client.inline_images:
                        switched = candidate
                        break
                if switched:
                    requested = switched
                    vision = switched
                    self.on_event('log', stage='image', status='vision_route',
                                  message='在当前 Harness 会话使用视觉模型。')
                else:
                    self.ensure(settings, system)
                    self.on_event('log', stage='image', status='vision_unavailable',
                                  message='当前模型和同一路线的候选模型都没有可用的图片输入。')
                # ensure() may replace the ACP process while probing a vision
                # candidate. The old identifier belongs to the closed process
                # and cannot be resumed in the new one.
                identifier, options = self.open_session(None, workspace, mcp)
                if switched:
                    remember(stamp, identifier)
            verified = self.select_config(identifier, options, requested)
            effort = reasoning or self.default_effort(
                selected_model(requested), config_option(verified, 'reasoning_effort', 'thought_level'))
            verified = self.select_config(identifier, verified, reasoning=effort)
            self.loaded[identifier] = verified
            effective = config_option(verified, 'reasoning_effort', 'thought_level').get('currentValue')
            if effective and (not saved or vision or verified != options):
                self.on_event('log', stage='reasoning', status='configured',
                              message='DeepSeek Harness 推理档位 ' + effective)
            extra = []
            image_status = []
            for item in attachments:
                location = Path(item['path'])
                mime = item['mime']
                if not item.get('inline_only'):
                    extra.append({'type': 'resource_link', 'uri': location.as_uri(), 'name': item['name'], 'mimeType': mime})
                if mime.startswith('image/'):
                    payload = images.get(item['path'])
                    if self.client.inline_images and payload:
                        extra.append(payload)
                        image_status.append('已附上原生图片内容，请看图后根据实际内容回复。')
                    elif payload:
                        image_status.append('桥接已经取得图像文件，但当前没有可用的模型图片输入。'
                                            '如果上下文提供了 OCR 结果，可以根据文字回答。'
                                            '如实说明无法直接看图，不能说图是空白或请用户重复发送。')
                    else:
                        image_status.append('桥接已经取得附件，但未能把此文件转换成模型可读的图像。')
            background = context(new=identifier != saved)
            if image_status:
                background += '\n\n【附件传递的真实状态】\n' + '\n'.join(image_status)
            parts = [{'type': 'text', 'text': background}, {'type': 'text', 'text': text}, *extra]
            if control and control.cancelled.is_set():
                raise TurnInterrupted()
            result = self.client.prompt(identifier, parts, control)
            if self.client.last_tools == 0 and PROMISE.search(result):
                # 只补一次：模型刚才答应去查却没有调用任何工具，用户会一直等。
                self.on_event('log', stage='engine', status='promise_retry',
                              message='引擎只说了「去查」而没有调用工具，正在让它立刻完成。')
                try:
                    retried = self.client.prompt(identifier, [{'type': 'text', 'text': PROMISE_NOTE}], control)
                except AcpError:
                    retried = ''
                if retried.strip():
                    result = retried
            return result
        except (AcpError, OSError, TurnInterrupted):
            self.close()
            raise

    def close(self):
        if self.client:
            self.client.close()
            self.client = None
        self.loaded.clear()
