"""Small, deterministic group-chat affinity rules. Private chats never call this module."""
import re
import random

MIN_SCORE = -999
MAX_SCORE = 100
ANNOY_REPLY = '你很烦'

# Conservative lexical rules: ambiguous criticism is intentionally ignored.
POSITIVE = (re.compile(r'谢谢|感谢|辛苦|多亏|回答得真好|你真棒|你太棒|做得好|加油|你可以的'),)
NEGATIVE = (re.compile(r'去死|傻逼|煞笔|垃圾|废物|脑残|白痴|蠢货|滚蛋|闭嘴|你很烦|攻击你|辱骂你'),)
GRUDGE = re.compile(r'被机器人记仇|机器人记仇|记仇', re.I)
RECOVERY = re.compile(r'求饶|叫爸爸|喊爸爸|磕头|跪下认错')

def mode(score):
    if score >= 80:
        return 'couple'
    if score >= 50:
        return 'spoiled'
    if score >= 20:
        return 'buddy'
    return 'normal'

def address(score):
    return {'normal': '', 'buddy': '哥们', 'spoiled': '宝宝', 'couple': '老公'}[mode(score)]

def refusal_rate(score):
    return min(max(-score, 0) * 0.02, 1.0)

def _matches(patterns, text):
    return any(pattern.search(text) for pattern in patterns)

def event_for(text, score):
    text = str(text or '')[:5000]
    if score < -10 and RECOVERY.search(text):
        return 'begging_recovery', 10
    if GRUDGE.search(text) or _matches(NEGATIVE, text):
        return ('grudge' if GRUDGE.search(text) else 'explicit_negative'), -1
    if _matches(POSITIVE, text):
        return 'explicit_positive', 1
    return '', 0

def apply(score, text, roll=None):
    """Update first, then make exactly one refusal draw."""
    score = max(MIN_SCORE, min(MAX_SCORE, int(score or 0)))
    event, delta = event_for(text, score)
    score = max(MIN_SCORE, min(MAX_SCORE, score + delta))
    rate = refusal_rate(score)
    draw = (roll or random.random)() if score < 0 else 1.0
    refused = score < 0 and draw < rate
    return {'score': score, 'event': event, 'delta': delta, 'mode': mode(score),
            'address': address(score), 'refusal_rate': rate, 'refused': refused}

def ensure_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS group_affinity(
        account TEXT NOT NULL, chat TEXT NOT NULL, sender TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0,
        positive_count INTEGER NOT NULL DEFAULT 0, negative_count INTEGER NOT NULL DEFAULT 0,
        recovery_count INTEGER NOT NULL DEFAULT 0, refusal_count INTEGER NOT NULL DEFAULT 0,
        last_event TEXT NOT NULL DEFAULT '', updated REAL NOT NULL DEFAULT 0,
        PRIMARY KEY(account, chat, sender))''')

def get(db, account, chat, sender):
    row = db.execute('SELECT * FROM group_affinity WHERE account=? AND chat=? AND sender=?', (account, chat, sender)).fetchone()
    return dict(row) if row else {'score': 0, 'positive_count': 0, 'negative_count': 0, 'recovery_count': 0, 'refusal_count': 0, 'last_event': ''}

def update(db, account, chat, sender, text, now, roll=None):
    old = get(db, account, chat, sender)
    result = apply(old['score'], text, roll)
    event = result['event']
    positive = old['positive_count'] + int(result['delta'] > 0 and result['delta'] == 1)
    negative = old['negative_count'] + int(result['delta'] < 0)
    recovery = old['recovery_count'] + int(event == 'begging_recovery')
    refused = old['refusal_count'] + int(result['refused'])
    db.execute('''INSERT OR REPLACE INTO group_affinity(account,chat,sender,score,positive_count,negative_count,recovery_count,refusal_count,last_event,updated)
                 VALUES(?,?,?,?,?,?,?,?,?,?)''', (account, chat, sender, result['score'], positive, negative, recovery, refused, event, now))
    result.update(positive_count=positive, negative_count=negative, recovery_count=recovery, refusal_count=refused)
    return result
