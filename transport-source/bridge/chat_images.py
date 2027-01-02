"""Select a real chat image without holding the message queue for a download."""
from pathlib import Path
import re
import time

from attachments import bounded_file


MAX_WAIT = 12.0
RECHECK_IMAGE = re.compile(r'原图|高清图|看不清|看清[了吗没]?|能看[到见]了?[吗么]|再看(?:看)?(?:这|那|上)?张?图|'
                           r'放大(?:看|这|那|图片)|图[里上中]|[这那上]张图|刚才的图|图片.{0,6}(?:模糊|清晰|太糊)')


def inspect_image(path, directory):
    from PIL import Image

    path, stat = bounded_file(path, directory)
    if path.stem.lower().endswith('_thumb'):
        return None
    original = path.stem.lower().endswith('_h')
    with Image.open(path) as image:
        width, height = image.size
        if width * height > 40_000_000:
            return None
        # A real small original is valid. Reject preview-sized *unmarked* copies.
        if not original and max(width, height) <= 256 and min(width, height) <= 128:
            return None
        image.load()
        if (image.mode in ('1', 'L', 'RGB', 'RGBA') and not getattr(image, 'is_animated', False)
                and 'transparency' not in image.info):
            extrema = image.getextrema()
            if extrema == (255, 255) or extrema == ((255, 255),) * len(image.getbands()):
                return None
    return str(path), original, width, height, stat.st_size


def select_image(read_full, directory, deadline, request_original, log, *, prefer_original=False,
                 clock=time.monotonic, sleep=time.sleep):
    """Read the highest non-thumbnail tier. Never re-encode the selected file."""
    from PIL import Image

    started = clock()
    best = None
    delay = 0.12
    attempted = False
    while True:
        try:
            path = read_full()
            if path:
                candidate = inspect_image(path, directory)
                if candidate:
                    best = candidate
                    if candidate[1] or not prefer_original or not request_original:
                        break
        except (OSError, RuntimeError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
            pass
        remaining = deadline - clock()
        if remaining <= 0:
            break
        if request_original and not attempted and remaining >= 0.7 and (best or clock() - started >= 0.25):
            attempted = True
            triggered = request_original(deadline)
            if not triggered and best:
                break
            continue
        sleep(min(remaining, delay))
        delay = min(0.4, delay * 1.6)
    elapsed = round((clock() - started) * 1000)
    if not best:
        log(f'[image] source=unavailable wait_ms={elapsed}')
        return None
    path, original, width, height, size = best
    tier = 'original' if original else 'standard'
    log(f'[image] source={tier} pixels={width}x{height} bytes={size} wait_ms={elapsed}')
    return path, ''


class RecentImages:
    """Keep only message references for explicit follow-ups, never image bytes."""
    def __init__(self):
        self.items = {}

    def remember(self, key, msg):
        self.items.pop(key, None)
        if len(self.items) >= 256:
            del self.items[next(iter(self.items))]
        self.items[key] = (time.monotonic(), {k: msg.get(k) for k in ('username', 'shard', 'local_id')})

    def lookup(self, key, text):
        if not RECHECK_IMAGE.search(text):
            return None
        entry = self.items.get(key)
        if entry and time.monotonic() - entry[0] <= 1800:
            return dict(entry[1], prefer_original=True)
