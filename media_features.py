"""Media preferences shared by the chat kernel and the existing WeChat transports."""

import json
import os
from pathlib import Path
import random
import re
import tempfile


STICKER_TYPES = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
VOICE_REQUEST = re.compile(r"(?:发|来|说|讲|回复)(?:给我|个|一条|一句|句|段|一段|条|一下|点|一段话|个回复|次|一)?\s*语音|用语音(?:回|说|讲|唱)|语音(?:回我|回复|说一句)|(?:给我|为我)?唱(?:歌|曲|两句|几句|一句|一首|一段|个|首|段)")
VOICE_NEGATIVE = re.compile(r'(?:不要|别|不用|不想|取消|关闭).{0,12}语音|语音.{0,8}(?:不要|取消|关闭)|(?:只用|只要|用)(?:.{0,3})(?:文字|文本)|(?:文字|文本)回复')


def section(settings, name):
    value = settings.get(name)
    return value if isinstance(value, dict) else {}


def probability(value, default=0):
    try:
        return max(0, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def stereo_mix_capture_id():
    """Find an enabled Stereo Mix (loopback) capture endpoint ID for Windows default capture switching."""
    try:
        import winreg
        root_key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture'
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root_key) as base:
            index = 0
            while True:
                try:
                    guid = winreg.EnumKey(base, index)
                    index += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(base, guid) as dev_key:
                        state, _ = winreg.QueryValueEx(dev_key, 'DeviceState')
                    if not (int(state) & 1):
                        continue
                    with winreg.OpenKey(base, guid + r'\Properties') as prop_key:
                        name, _ = winreg.QueryValueEx(prop_key, '{a45c254e-df1c-4efd-8020-67d146a850e0},2')
                    lowered = str(name).lower()
                    if '立体声混音' in str(name) or 'stereo mix' in lowered:
                        return '{0.0.1.00000000}.' + guid
                except OSError:
                    continue
    except Exception:
        pass
    return ''


def voice_config(settings):
    config = section(settings, 'voiceSend')
    provider = config.get('Provider', 'deepseek')
    if provider not in ('deepseek', 'breezeblue', 'minimax', 'siliconflow', 'local'):
        provider = 'deepseek'
    # These IDs match the defaults in the reused voice worker.
    defaults = {'deepseek': ('deepseek-tts', 'stella'), 'breezeblue': ('breeze-tts-2', 'voc_u3nxkd5578wc'),
                'minimax': ('speech-2.8-turbo', 'qiaopi_mengmei'),
                'siliconflow': ('FunAudioLLM/CosyVoice2-0.5B', 'FunAudioLLM/CosyVoice2-0.5B:claire'),
                'local': ('voxd', 'loli12-gsv')}
    result = dict(config, Provider=provider, Enabled=config.get('Enabled') is True,
                Probability=probability(config.get('Probability')), Model=config.get('Model') or defaults[provider][0],
                Voice=config.get('Voice') or defaults[provider][1])
    if provider == 'local' and not result.get('RecordingHotkey'):
        result['RecordingHotkey'] = '右 Alt'
    loopback = (config.get('LoopbackCapture') or settings.get('voiceLoopbackCapture')
                or stereo_mix_capture_id() or '')
    result['LoopbackCapture'] = loopback
    return result


def sync_voice(state, settings):
    folder = state / 'transport' / 'data'
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as output:
        json.dump(voice_config(settings), output, ensure_ascii=False)
    try:
        os.replace(output.name, folder / 'voice-send.json')
    finally:
        Path(output.name).unlink(missing_ok=True)


def choose_voice(settings, incoming, group, reply, rng=random.random):
    config = voice_config(settings)
    if not (config['Enabled'] and config.get('Groups' if group else 'Private', True) is True):
        return False
    if len(reply) > 450 or VOICE_NEGATIVE.search(str(incoming or '')):
        return False
    # Only reply with voice (always) when the other party explicitly asks for speaking/singing;
    # everything else stays text regardless of Probability.
    return bool(VOICE_REQUEST.search(str(incoming or '')))


def sticker_enabled(settings, group):
    config = section(settings, 'stickers')
    return config.get('enabled') is True and config.get('groups' if group else 'private', True) is True


def choose_sticker(state, settings, group, incoming, rng=random.random):
    if not sticker_enabled(settings, group):
        return ''
    config = section(settings, 'stickers')
    if '别发表情' in incoming or '不要发表情' in incoming:
        return ''
    if not re.search(r'(?:发|来)(?:一张|个|一个)?表情包', incoming) and rng() * 100 >= probability(config.get('chance')):
        return ''
    library = (state / 'stickers').resolve()
    category = config.get('category', '')
    if not isinstance(category, str) or any(char in category for char in '/\\:') or category in ('.', '..'):
        return ''
    try:
        folder = (library / category).resolve(strict=True)
        if not folder.is_relative_to(library):
            return ''
        pictures = []
        for entry in folder.glob('*' if category else '*/*'):
            if entry.suffix.lower() in STICKER_TYPES and not entry.is_symlink() and entry.is_file() and entry.resolve().is_relative_to(library):
                pictures.append(entry)
            if len(pictures) >= 500:
                break
        return str(random.choice(pictures)) if pictures else ''
    except (OSError, ValueError):
        return ''


def asr_runtime(state, settings):
    import os
    from urllib.parse import urlsplit

    config = section(settings, 'voiceAsr')
    provider = config.get('provider', 'deepseek')
    known = {'dashscope': 'https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation',
             'deepseek': 'https://api.deepseek.com/v1/tools/asr'}
    supplied = str(config.get('baseUrl') or '').strip()
    if provider == 'follow':
        provider = 'deepseek' if settings.get('engine', 'deepseek') == 'deepseek' else ''
        supplied = ''
    elif provider == 'auto':
        if not supplied:
            provider = 'deepseek'
        else:
            try:
                host = urlsplit(supplied).hostname
            except ValueError:
                host = ''
            provider = {'api.deepseek.com': 'deepseek', 'dashscope.aliyuncs.com': 'dashscope',
                        'dashscope-intl.aliyuncs.com': 'dashscope'}.get(host, '')
            if provider:
                supplied = known[provider].replace(urlsplit(known[provider]).hostname, host)
    endpoint = supplied if provider == 'custom' or config.get('provider') == 'auto' else known.get(provider, '')
    endpoint = endpoint or known.get(provider, '')
    try:
        parsed = urlsplit(endpoint)
        valid = ((parsed.scheme == 'https' or (parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1', '::1')))
                 and parsed.hostname and not (parsed.username or parsed.password or parsed.fragment))
    except ValueError:
        valid = False
    key = ''
    if config.get('enabled') is True and valid and provider in (*known, 'custom'):
        for identifier in dict.fromkeys((config.get('provider', provider), provider)):
            try:
                import win32crypt
                encrypted = (state / (identifier + '-asr.key')).read_bytes()
                key = win32crypt.CryptUnprotectData(encrypted, None, None, None, 0)[1].decode('utf-8')
                break
            except Exception:
                continue
        if not key and provider in known:
            key = os.environ.get('DEEPSEEK_API_KEY' if provider == 'deepseek' else 'DASHSCOPE_API_KEY', '')
    def bounded(name, default, minimum, maximum):
        try:
            return max(minimum, min(maximum, int(config.get(name, default))))
        except (TypeError, ValueError):
            return default
    return {'VOICE_ENABLED': config.get('enabled') is True and bool(valid and provider), 'VOICE_API_KEY': key,
            'VOICE_BASE_URL': endpoint, 'VOICE_TIMEOUT': bounded('timeout', 70, 1, 300),
            'VOICE_MAX_SECONDS': bounded('maxSeconds', 60, 1, 600), 'VOICE_PROVIDER': provider,
            'VOICE_MODEL': str(config.get('model') or ('qwen3-asr-flash' if provider == 'dashscope' else ''))}
