"""Send through a verified, visible WeChat composer when UIA exposes only a shell."""
import ctypes
import re
import time
from pathlib import Path

import cv2
import numpy as np
import uiautomation as auto
import win32gui
from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageOps

from moments_ocr import MomentsOCR
from send_input import reply_clipboard
from bridge_log import log


def checked_click(point, ready, wait=.10):
    """Move first, then submit one left click only if Windows confirms the position."""
    from ctypes import wintypes

    class Mouse(ctypes.Structure):
        _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('data', wintypes.DWORD),
                    ('flags', wintypes.DWORD), ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]

    class Input(ctypes.Structure):
        _fields_ = [('type', wintypes.DWORD), ('mouse', Mouse)]

    if not ready():
        return False
    user = ctypes.windll.user32
    # Use one coordinate system across displays and check the actual position.
    left, top, width, height = (user.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    x, y = point[0] - left, point[1] - top
    if not (0 <= x < width and 0 <= y < height):
        return False
    move = Input(0, Mouse(dx=int((x+.5)*65536/width), dy=int((y+.5)*65536/height),
                          flags=0x8000 | 0x4000 | 1))  # absolute, virtual desktop, move
    if user.SendInput(1, ctypes.byref(move), ctypes.sizeof(Input)) != 1:
        log('[delivery] stage=pointer reason=move_blocked Windows 未接受鼠标移动，已停止点击')
        return False
    for _ in range(5):
        if win32gui.GetCursorPos() == point:
            break
        time.sleep(.01)
    else:
        actual = win32gui.GetCursorPos()
        log('[delivery] stage=pointer reason=move_not_confirmed offset=%d,%d 微信仍在前台，但鼠标未到达目标，已停止点击'
            % (actual[0]-point[0], actual[1]-point[1]))
        return False
    if not ready() or win32gui.GetCursorPos() != point:
        log('[delivery] stage=pointer reason=target_changed')
        return False
    events = (Input * 2)(Input(0, Mouse(flags=2)), Input(0, Mouse(flags=4)))
    count = user.SendInput(2, events, ctypes.sizeof(Input))
    if count != 2:
        if count == 1:
            user.SendInput(1, ctypes.byref(events[1]), ctypes.sizeof(Input))
        log('[delivery] stage=pointer reason=click_blocked Windows 未完整接受点击，请检查微信与桥接权限')
        return False
    time.sleep(wait)
    return True


def composer(image):
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    contours, _ = cv2.findContours(cv2.Canny(gray, 12, 26), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (0.14 * width < x < 0.6 * width and x + w > width * .96 and
                y > height * .5 and y + h > height * .95 and h >= 60 and
                cv2.contourArea(contour) > .94 * w * h):
            boxes.append((x, y, w, h))
    if boxes and all(max(abs(a - b) for a, b in zip(boxes[0], box)) <= 6 for box in boxes):
        return max(boxes, key=lambda box: box[2] * box[3])


def chat_title_label(label, username):
    label = label.strip()
    if username.endswith('@chatroom'):
        # Windows OCR inserts spaces between the glyphs of “（ 3 ）”.
        label = re.sub(r'\s*[（(]\s*[0-9]+(?:\s+[0-9]+)*\s*[)）]$', '', label)
    return label


def short_sidebar_hits(sidebar, rows, name, dpi):
    """Windows OCR can omit a two-character name but still read its timestamp."""
    import os
    if not 1 <= len(name) <= 4:
        return []
    font_path = os.path.join(os.environ['WINDIR'], 'Fonts', 'msyh.ttc')
    try:
        font = ImageFont.truetype(font_path, 43)
    except OSError:
        return []
    left = round(113*dpi)
    hits = []
    anchors = [(x, y) for stamp, x, y, _, _ in rows
               if x >= .72*sidebar.width and y >= 75*dpi and x-left >= 40*dpi and len(stamp) <= 8]
    # A two-character timestamp can disappear together with the name. The
    # message preview sits on the line below the name at the same left edge.
    anchors.extend((round(.85*sidebar.width), y-round(18*dpi)) for _, x, y, _, _ in rows
                   if left <= x <= left+12*dpi and y >= 96*dpi)
    for x, y in anchors:
        top = max(0, y-round(9*dpi))
        crop = sidebar.crop((left, top, x-round(5*dpi), y+round(15*dpi))).convert('L')
        dark = crop.getpixel((crop.width-1, 0)) < 128
        crop = ImageOps.autocontrast(crop)
        if dark:
            crop = ImageOps.invert(crop)
        line = crop.resize((crop.width*3, crop.height*3), Image.Resampling.LANCZOS)
        sample = Image.new('L', (line.width+235, line.height+28), 255)
        sample.paste(line, (202, 14))
        # Context for the OCR engine only. The expected name is never rendered.
        ImageDraw.Draw(sample).text((12, 14+line.height//2), '微信名称', font=font, fill=0, anchor='lm')
        labels = MomentsOCR.recognize(sample.convert('RGB'))
        if (any(label == '微信名称'+name for label, *_ in labels)
                and all(abs(previous_y-(y+round(5*dpi))) > 8*dpi for _,previous_y in hits)):
            hits.append((left+round(10*dpi), y+round(5*dpi)))
    return hits


def send_visual_file(runtime, name, username, path, root, validate, gate, desktop):
    """Use the same pinned foreground composer as text. Never retry a paste."""
    from send_attempt import SendOperation
    from sticker_transport import _file_marker, confirm_delivery, db_identity, result, watermark
    operation = SendOperation()
    db = runtime.db
    identity = db_identity(db)
    approved, original = validate(path, root)
    marker = _file_marker(approved)
    if not marker or not operation.reserve('visual_file'):
        return result('failed', 'file verification failed')

    def allowed():
        return gate() and runtime.db is db and db_identity(db) == identity

    def unchanged():
        return validate(approved, root)[1] == original and desktop.clipboard_matches(approved)

    baseline = watermark(db, username)
    try:
        send_visual(runtime, '', name, username, operation, file_path=approved,
                    file_gate=allowed, file_check=unchanged)
    except Exception as exc:
        log('[delivery] stage=visual_file error=' + type(exc).__name__)
    if not operation.effect_started:
        return dict(result('failed', 'file composer unavailable'), reason=operation.result.reason
                    if operation.result.reason == 'wechat_pointer_failed' else 'file_composer_unavailable')
    if operation.result.status != 'submitted':
        log('[delivery] stage=file_paste state=uncertain reason=' + operation.result.reason)
        return result('unconfirmed', 'file paste not verified; check draft', draft_may_remain=True)
    return confirm_delivery(db, username, baseline, identity, allowed, timeout=20, marker=marker, strict=True)


def send_visual(runtime, text, name, username, operation, *, file_path=None, file_gate=None, file_check=None):
    hwnd = runtime.ACCOUNT['hwnd']
    pid = runtime.ACCOUNT['pid']
    # OCR can confuse Latin I/l and the digit 1. Reject colliding contacts even
    # if one of the OCR scales returns an exact spelling.
    def key(value):
        # Keep case: "Banan1ce" and "bananice" are distinct visible titles.
        return ''.join(value.split()).translate(str.maketrans({'I': '1', 'l': '1', 'O': '0'}))

    contacts = runtime.db.nickname_map(refresh=True).copy()
    if username == 'filehelper':
        contacts['filehelper'] = '文件传输助手'
    if {u for u, label in contacts.items() if key(label) == key(name)} != {username}:
        log('微信画面联系人显示名不唯一或已变化，本次未输入')
        return False

    def foreground():
        return (not operation.expired() and runtime.ACCOUNT['hwnd'] == hwnd and runtime.ACCOUNT['pid'] == pid
                and win32gui.GetForegroundWindow() == hwnd)

    def active():
        return (foreground()
                and runtime.account_send_allowed('微信画面复核')
                and runtime.send_policy_allows(username, name)
                and (file_gate() if file_path is not None else runtime.sticker_quarantine_allows(username, name))
                and foreground())

    def capture():
        if not foreground():
            return None
        x, y = win32gui.ClientToScreen(hwnd, (0, 0))
        _, _, w, h = win32gui.GetClientRect(hwnd)
        if w < 500 or h < 360:
            return None
        im = ImageGrab.grab((x, y, x+w, y+h), all_screens=True)
        box = composer(im)
        if foreground():
            return im, box, (x, y)

    def hit(point):
        return win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2) == hwnd

    def click(point, wait=.10):
        if checked_click(point, lambda: foreground() and hit(point), wait):
            return True
        operation.record('not_sent', 'wechat_pointer_failed')
        return False

    verified_title = None

    def titled(frame):
        nonlocal verified_title
        if not frame or not frame[1]:
            return False
        im, (left, _, _, _), origin = frame
        dpi = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
        top, bottom = int(22.5*dpi), int(79.5*dpi)
        # Include padding around fine glyphs. At 125% scaling, a tight
        # left edge makes Windows OCR split or drop the leading character.
        start = max(0, left-round(23*dpi))
        title = im.crop((start, top, min(im.width, start+round(440*dpi)), bottom))
        if not hit((origin[0]+left+int(25*dpi), origin[1]+(top+bottom)//2)):
            return False
        signature = (origin, title.size, title.tobytes())
        if signature == verified_title:
            return True
        similar = False
        for scale in (1, 2.5, 1.5, 2, 3):
            region = title.resize((int(title.width*scale), int(title.height*scale))) if scale != 1 else title
            for label, x, _, _, _ in MomentsOCR.recognize(region, compact=False):
                label = chat_title_label(label, username)
                if x < (left-start)*scale or x >= (left-start+50*dpi)*scale:
                    continue
                if label == name or (' ' not in name and label.replace(' ', '') == name):
                    verified_title = signature
                    return True
                similar |= key(label.replace(' ', '')) == key(name)
        if similar:
            # Require recent messages from this specific chat as independent
            # evidence when OCR only agrees after a glyph substitution.
            pane = im.crop((left, bottom, im.width, frame[1][1]))
            visible = {t for t, *_ in MomentsOCR.recognize(pane) if len(t) >= 4}
            recent = {''.join(str(m.get('content') or '').split())
                      for m in runtime.db.get_messages(username, limit=25)}
            if len(visible & recent) >= 2:
                verified_title = signature
                return True
        return False

    def prepare():
        frame = capture()
        if not frame:
            log('微信画面未定位到前台聊天输入框')
            return False
        if not titled(frame):
            im, box, (ox, oy) = frame
            # A chat can be closed by clicking its selected sidebar row.
            # Even on an empty page the list is available for navigation.
            edge = box[0] if box else int(im.width * .32)
            sidebar = im.crop((0, 0, edge, im.height))
            rows = MomentsOCR.recognize(sidebar)
            hits = [(ox+x+w//2, oy+y+h//2) for t,x,y,w,h in rows
                    if key(t) == key(name) and y > 75 and .18*edge < x < .7*edge]
            if not hits:
                dpi = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
                hits = [(ox+x, oy+y) for x,y in short_sidebar_hits(sidebar, rows, name, dpi)]
            if not hits and active():
                # An older conversation can be outside the visible list. Use
                # WeChat's visible search box, then verify the opened title.
                dpi = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
                search_area = sidebar.crop((0, 0, edge, min(sidebar.height, round(84*dpi))))
                fields = [(ox+x+w//2, oy+y+h//2) for t,x,y,w,h in MomentsOCR.recognize(search_area)
                          if t.strip() in ('搜索', 'Search') and x > 45*dpi]
                if len(fields) == 1 and hit(fields[0]) and active():
                    if not click(fields[0], .12):
                        return False
                    with reply_clipboard(name) as current:
                        if not current() or not active():
                            return False
                        auto.SendKeys('{Ctrl}v', waitTime=.15)
                    for _ in range(5):
                        time.sleep(.2)
                        found = capture()
                        if not found or found[2] != (ox, oy) or not active():
                            return False
                        results = found[0].crop((0, 0, edge, found[0].height))
                        words = MomentsOCR.recognize(results)
                        # Require the search text in the field, excluding it
                        # from candidate rows. Never submit a search by Enter.
                        if any(t == name and y < 80*dpi for t,x,y,w,h in words):
                            hits = [(ox+x+w//2, oy+y+h//2) for t,x,y,w,h in words
                                    if t == name and y > 80*dpi and x > 45*dpi]
                            if hits:
                                break
            if len(hits) != 1 or not active() or not hit(hits[0]):
                log('微信画面没有唯一可见的目标会话行')
                return False
            if not click(hits[0]):
                return False
            for _ in range(3):
                time.sleep(.25)
                frame = capture()
                if titled(frame):
                    break
            else:
                log('微信画面未能复核切换后的会话标题')
                return False
        im, (x, y, w, h), (ox, oy) = frame
        dpi = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
        point = (ox+x+int(35*dpi), oy+y+int(18*dpi))
        if not active() or not hit(point):
            return False
        # Focus dismisses the dim hint shown in an empty private-chat editor.
        # A click keeps any real draft intact.
        if not click(point, .05):
            return False
        focused = capture()
        if (not titled(focused) or focused[1:] != frame[1:] or not active()):
            return False
        im = focused[0]
        edit = im.crop((x+int(10*dpi), y+int(5*dpi), x+w-int(10*dpi), y+h-int(35*dpi)))
        if min(edit.size) < 10:
            return False
        pixels = np.asarray(edit, dtype=np.int16)
        contrast = np.max(np.abs(pixels - np.median(pixels, axis=(0, 1))), axis=2)
        marks = contrast > 25
        ys, xs = np.nonzero(marks)
        caret_only = (len(xs) and xs.max()-xs.min()+1 <= max(2, round(2.5*dpi))
                      and xs.max() <= 10*dpi and 10*dpi <= ys.max()-ys.min()+1 <= 24*dpi
                      and len(xs) == (xs.max()-xs.min()+1) * (ys.max()-ys.min()+1))
        hint = marks.any() and not caret_only
        if hint and np.count_nonzero(contrast > 65) > round(4*dpi)*round(24*dpi):
            log('微信画面输入框存在内容，本次未粘贴')
            return False
        options = {'file_path': file_path} if file_path is not None else {}
        with reply_clipboard(text, copied_by=pid, **options) as current:
            if hint:
                # Dim placeholder text remains visible even with focus, but
                # WeChat cannot select or copy it. Preserve real draft text.
                if not active():
                    return False
                auto.SendKeys('{Ctrl}a', waitTime=.04)
                if not foreground():
                    return False
                auto.SendKeys('{Ctrl}c', waitTime=.15)
                if not foreground():
                    return False
                auto.SendKeys('{Ctrl}{End}', waitTime=.04)
                if not current() or not titled(capture()):
                    return False
            if file_path is not None:
                def file_card(frame):
                    if not titled(frame) or frame[1:] != focused[1:]:
                        return None
                    return frame[0].crop((x+int(10*dpi), y+int(5*dpi), x+w-int(10*dpi), y+h-int(35*dpi)))

                def card_matches(card):
                    # WeChat can render a document tile without exporting
                    # CF_HDROP on copy. Accept only the complete filename.
                    expected = ''.join(Path(file_path).name.split())
                    for scale in (1, 2):
                        region = card if scale == 1 else card.resize((card.width*scale, card.height*scale))
                        labels = [t for t, *_ in MomentsOCR.recognize(region)]
                        if (labels.count(expected) == 1 and len(labels) == 2 and
                                any(re.fullmatch(r'\d+(?:[.,]\d+)?[KMG]?B', t, re.I) for t in labels)):
                            return True
                    return False

                def paste_file():
                    auto.SendKeys('{Ctrl}v', waitTime=.22)
                    card = file_card(capture())
                    if not current() or not active() or card is None:
                        log('[delivery] stage=file_paste reason=target_changed')
                        return False
                    visual = card_matches(card)
                    if not visual:
                        if not active() or not current() or not titled(capture()):
                            return False
                        auto.SendKeys('{Ctrl}a', waitTime=.04)
                        if not foreground():
                            return False
                        auto.SendKeys('{Ctrl}c', waitTime=.15)
                        if not current(verify_copy=True):
                            log('[delivery] stage=file_paste reason=file_copy_mismatch')
                            return False
                    if not file_check() or not active():
                        return False
                    final = file_card(capture())
                    if (final is None or (visual and final.tobytes() != card.tobytes())
                            or not current() or not foreground()):
                        log('[delivery] stage=file_paste reason=guard_changed')
                        return False
                    auto.SendKeys('{Enter}', waitTime=.05)
                    return True

                return (file_check() and active() and titled(capture()) and current() and foreground()
                        and operation.opaque('wechat_visual_file', paste_file))

            def paste():
                auto.SendKeys('{Ctrl}v', waitTime=.08)
                if not current() or not titled(capture()) or not active():
                    log('微信画面粘贴后，窗口、剪贴板或操作时限已变化')
                    return False
                auto.SendKeys('{Ctrl}a', waitTime=.03)
                if not foreground():
                    return False
                auto.SendKeys('{Ctrl}c', waitTime=.08)
                if not current(verify_copy=True):
                    log('微信画面无法从微信剪贴板核对完整正文')
                    return False
                if not active() or not titled(capture()) or not current() or not foreground():
                    log('微信画面正文匹配，但提交前窗口或操作时限已变化')
                    return False
                auto.SendKeys('{Enter}', waitTime=.05)
                return True
            return current() and active() and operation.opaque('wechat_visual_paste', paste)

    set_dpi = ctypes.windll.user32.SetThreadDpiAwarenessContext
    set_dpi.restype = ctypes.c_void_p
    previous = set_dpi(ctypes.c_void_p(-4))
    try:
        # The text sender has already activated the verified WeChat window.
        # Abort on a focus change instead of pulling it forward mid-reply.
        return foreground() and prepare()
    finally:
        if previous:
            set_dpi(ctypes.c_void_p(previous))
