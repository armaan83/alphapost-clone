#!/usr/bin/env python3
"""Telegram bot bridge for @Alphpost_bot.

Runs for free on a GitHub Actions runner (no server, no PC needed). It long-polls
Telegram with the repo's TELEGRAM_BOT_TOKEN secret and uses the workflow's
GITHUB_TOKEN (actions: write + contents: write) to dispatch translate-video.yml.

Commands:
  /dub <video_url> [lang=hi] [options]   start a new dub
  <video_url>                            same as /dub <video_url>
  /publish <video_url> [tag=...]         attach corrected JSON from the review UI
  /status                                recent translate workflow runs
  /help, /start                          command help

The bot only listens to TELEGRAM_CHAT_ID (the owner's private chat), so nobody
else can trigger runs, even though the bot username is public.
"""
import base64
import json
import os
import random
import re
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

REPO = (os.environ.get('GITHUB_REPOSITORY') or 'armaan83/alphapost-clone').strip()
BRANCH = (os.environ.get('GITHUB_BRANCH') or 'main').strip()
TG_TOKEN = (os.environ.get('TELEGRAM_BOT_TOKEN') or '').strip()
ALLOWED_CHAT = str(os.environ.get('TELEGRAM_CHAT_ID') or '').strip()
GH_TOKEN = (os.environ.get('GITHUB_TOKEN') or '').strip()
STATE_PATH = (os.environ.get('BOT_STATE_PATH') or 'telegram-bot-state.json').strip()
WORKFLOW_FILE = 'translate-video.yml'
OWNER, NAME = (REPO.split('/', 1) + [''])[:2]
PAGES_REVIEW = f'https://{OWNER}.github.io/{NAME}/review.html'
ACTIONS_URL = f'https://github.com/{REPO}/actions/workflows/{WORKFLOW_FILE}'
RELEASE_BASE = f'https://github.com/{REPO}/releases/tag/translate-'
RUN_SECONDS = float(os.environ.get('BOT_RUN_SECONDS') or '210')
MAX_MESSAGE_AGE = int(os.environ.get('BOT_MAX_MESSAGE_AGE') or '86400')  # 24 hours

LANG_ALIASES = {
    'hindi': 'hi', 'urdu': 'ur', 'english': 'en', 'bangla': 'bn', 'bengali': 'bn',
    'arabic': 'ar', 'spanish': 'es', 'french': 'fr', 'german': 'de', 'turkish': 'tr',
    'indonesian': 'id', 'portuguese': 'pt', 'russian': 'ru', 'chinese': 'zh',
    'japanese': 'ja', 'korean': 'ko', 'persian': 'fa', 'farsi': 'fa', 'tamil': 'ta',
    'telugu': 'te', 'malayalam': 'ml', 'gujarati': 'gu', 'marathi': 'mr', 'punjabi': 'pa',
    'italian': 'it', 'dutch': 'nl', 'polish': 'pl', 'ukrainian': 'uk', 'vietnamese': 'vi',
    'thai': 'th', 'malay': 'ms', 'swahili': 'sw', 'filipino': 'fil',
}
LANG_NAMES = {
    'hi': 'Hindi', 'ur': 'Urdu', 'en': 'English', 'bn': 'Bangla', 'ar': 'Arabic',
    'es': 'Spanish', 'fr': 'French', 'de': 'German', 'tr': 'Turkish', 'id': 'Indonesian',
    'pt': 'Portuguese', 'ru': 'Russian', 'zh': 'Chinese', 'ja': 'Japanese', 'ko': 'Korean',
    'fa': 'Persian', 'ta': 'Tamil', 'te': 'Telugu', 'ml': 'Malayalam', 'gu': 'Gujarati',
    'mr': 'Marathi', 'pa': 'Punjabi', 'it': 'Italian', 'nl': 'Dutch', 'pl': 'Polish',
    'uk': 'Ukrainian', 'vi': 'Vietnamese', 'th': 'Thai', 'ms': 'Malay', 'sw': 'Swahili',
    'fil': 'Filipino',
}
# Two distinct voices per language (speaker 1, speaker 2). Hindi uses the proven
# Madhur + Kokoro hm_psi pair; the workflow auto-installs Kokoro for hm_psi.
VOICES = {
    'hi': ('hi-IN-MadhurNeural', 'hm_psi'),
    'ur': ('ur-PK-AsadNeural', 'ur-PK-UzmaNeural'),
    'en': ('en-US-AndrewNeural', 'en-US-AvaNeural'),
    'bn': ('bn-BD-PradeepNeural', 'bn-BD-NabanitaNeural'),
    'ar': ('ar-SA-HamedNeural', 'ar-SA-ZariyahNeural'),
    'es': ('es-ES-AlvaroNeural', 'es-ES-XimenaNeural'),
    'fr': ('fr-FR-YvesNeural', 'fr-FR-YvetteNeural'),
    'de': ('de-DE-ChristophNeural', 'de-DE-TanjaNeural'),
    'tr': ('tr-TR-AhmetNeural', 'tr-TR-EmelNeural'),
    'id': ('id-ID-ArdiNeural', 'id-ID-GadisNeural'),
    'pt': ('pt-BR-AntonioNeural', 'pt-BR-FranciscaNeural'),
    'ru': ('ru-RU-DmitryNeural', 'ru-RU-SvetlanaNeural'),
    'zh': ('zh-CN-YunxiNeural', 'zh-CN-XiaoxiaoNeural'),
    'ja': ('ja-JP-KeitaNeural', 'ja-JP-NanamiNeural'),
    'ko': ('ko-KR-InJoonNeural', 'ko-KR-SunHiNeural'),
    'fa': ('fa-IR-FaridNeural', 'fa-IR-DilaraNeural'),
    'ta': ('ta-IN-ValluvarNeural', 'ta-IN-PallaviNeural'),
    'te': ('te-IN-MohanNeural', 'te-IN-ShrutiNeural'),
    'ml': ('ml-IN-MidhunNeural', 'ml-IN-SobhanaNeural'),
    'gu': ('gu-IN-NiranjanNeural', 'gu-IN-DhwaniNeural'),
    'mr': ('mr-IN-ManoharNeural', 'mr-IN-AarohiNeural'),
}


def log(msg):
    print(f'[tg-bot] {msg}', flush=True)


# ---------------------------------------------------------------------------
# Telegram API
# ---------------------------------------------------------------------------
def tg(method, payload=None, timeout=60):
    url = f'https://api.telegram.org/bot{TG_TOKEN}/{method}'
    data = json.dumps(payload or {}).encode('utf-8') if payload is not None else None
    req = urllib.request.Request(url, data=data, method='POST' if data is not None else 'GET')
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'replace')
        raise RuntimeError(f'Telegram {method} HTTP {e.code}: {body[:300]}')
    if not out.get('ok'):
        raise RuntimeError(f'Telegram {method} failed: {str(out)[:300]}')
    return out


def send_message(chat_id, text, reply_to=None):
    text = str(text or '')
    chunks = []
    while len(text) > 3900:
        cut = text.rfind('\n', 0, 3900)
        if cut < 1000:
            cut = 3900
        chunks.append(text[:cut])
        text = text[cut:].lstrip('\n')
    if text:
        chunks.append(text)
    for chunk in chunks:
        payload = {'chat_id': chat_id, 'text': chunk, 'disable_web_page_preview': True}
        if reply_to:
            payload['reply_to_message_id'] = reply_to
        try:
            tg('sendMessage', payload, timeout=30)
        except Exception as e:
            log(f'sendMessage failed: {e}')


def telegram_download(file_id):
    info = tg('getFile', {'file_id': file_id}, timeout=30)['result']
    file_path = info.get('file_path') or ''
    if not file_path:
        raise RuntimeError('Telegram did not return a file path')
    url = f'https://api.telegram.org/file/bot{TG_TOKEN}/{file_path}'
    req = urllib.request.Request(url, headers={'User-Agent': 'AlphaPostTelegramBot'})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(), file_path


# ---------------------------------------------------------------------------
# GitHub API
# ---------------------------------------------------------------------------
class GhError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f'GitHub HTTP {status}: {message}')
        self.status = status
        self.message = message


def gh(method, path, body=None, timeout=60):
    url = 'https://api.github.com' + path
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Authorization', 'Bearer ' + GH_TOKEN)
    req.add_header('Accept', 'application/vnd.github+json')
    req.add_header('X-GitHub-Api-Version', '2022-11-28')
    req.add_header('User-Agent', 'AlphpostTelegramBot')
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw.decode('utf-8')) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        try:
            msg = (json.loads(raw) or {}).get('message') or raw
        except Exception:
            msg = raw
        raise GhError(e.code, str(msg)[:400])


def load_state():
    try:
        _, data = gh('GET', f'/repos/{REPO}/contents/{STATE_PATH}?ref={urllib.parse.quote(BRANCH)}')
        content = base64.b64decode((data or {}).get('content') or '').decode('utf-8')
        state = json.loads(content or '{}')
        if not isinstance(state, dict):
            state = {}
        return state, (data or {}).get('sha')
    except GhError as e:
        if e.status == 404:
            return {}, None
        raise


def save_state(state, sha):
    payload = json.dumps(state, separators=(',', ':'), sort_keys=True)
    for attempt in range(3):
        body = {
            'message': 'Update Telegram bot offset',
            'content': base64.b64encode(payload.encode('utf-8')).decode('ascii'),
            'branch': BRANCH,
        }
        if sha:
            body['sha'] = sha
        try:
            _, data = gh('PUT', f'/repos/{REPO}/contents/{STATE_PATH}', body)
            return (data or {}).get('content', {}).get('sha')
        except GhError as e:
            if e.status in (409, 422) and attempt < 2:
                # Someone else updated the file (race); refresh sha and retry.
                try:
                    _, data = gh('GET', f'/repos/{REPO}/contents/{STATE_PATH}?ref={urllib.parse.quote(BRANCH)}')
                    sha = (data or {}).get('sha')
                except Exception:
                    pass
                continue
            raise
    return sha


def put_github_file(path, content_bytes, message):
    body = {
        'message': message,
        'content': base64.b64encode(content_bytes).decode('ascii'),
        'branch': BRANCH,
    }
    _, data = gh('PUT', f'/repos/{REPO}/contents/{path}', body, timeout=90)
    raw_url = f'https://raw.githubusercontent.com/{REPO}/{BRANCH}/{path}'
    return {
        'path': path,
        'raw_url': raw_url,
        'commit_url': ((data or {}).get('commit') or {}).get('html_url') or '',
        'download_url': ((data or {}).get('content') or {}).get('download_url') or raw_url,
    }


def dispatch_workflow(inputs):
    gh('POST', f'/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/dispatches',
       {'ref': BRANCH, 'inputs': inputs}, timeout=90)


def recent_runs(limit=4):
    _, data = gh('GET', f'/repos/{REPO}/actions/workflows/{WORKFLOW_FILE}/runs?per_page={max(1, min(limit, 10))}')
    return (data or {}).get('workflow_runs') or []


# ---------------------------------------------------------------------------
# Helpers & command parsing
# ---------------------------------------------------------------------------
def safe_tag(value, fallback='tg'):
    value = str(value or '').strip()
    value = re.sub(r'[^A-Za-z0-9._-]+', '-', value).strip('-').strip('.')
    return (value[:60] or fallback)


def new_tag(lang, update_id=None):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    tail = str(update_id)[-4:] if update_id is not None else ''.join(random.choices(string.digits, k=4))
    return safe_tag(f'tg-{lang}-{stamp}-{tail}')


def parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on', 'y')


def clamp_float(value, lo, hi, default):
    try:
        n = float(str(value).strip())
    except Exception:
        return default
    return max(lo, min(hi, n))


def normalize_lang(raw):
    val = str(raw or '').strip().lower().replace('_', '-')
    if not val:
        return ''
    if val in LANG_ALIASES:
        return LANG_ALIASES[val]
    if re.fullmatch(r'[a-z]{2,3}(?:-[a-z]{2,4})?', val):
        return val
    # Language names with punctuation, e.g. "Hindi." or "English"
    key = re.sub(r'[^a-z-]+', '', val)
    if key in LANG_ALIASES:
        return LANG_ALIASES[key]
    return ''


def extract_url(text):
    m = re.search(r'https?://[^\s<>]+', str(text or ''))
    if not m:
        return ''
    return m.group(0).rstrip('.,;:!?)]}>"\'')


def parse_key_values(tokens):
    opts = {}
    positional = []
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith(('http://', 'https://')):
            positional.append(tok)
        elif '=' in tok:
            k, v = tok.split('=', 1)
            opts[k.strip().lower()] = v.strip()
        else:
            positional.append(tok)
    return opts, positional


def parse_dub_request(text):
    """Return (url, lang, opts, positional) from '/dub ...' or a plain message."""
    raw = str(text or '').strip()
    if raw.startswith('/'):
        parts = raw.split(None, 1)
        rest = parts[1] if len(parts) > 1 else ''
    else:
        rest = raw
    tokens = rest.split()
    opts, positional = parse_key_values(tokens)
    url = ''
    positional_no_url = []
    for tok in positional:
        if not url and tok.startswith(('http://', 'https://')):
            url = tok.rstrip('.,;:!?)]}>"\'')
        else:
            positional_no_url.append(tok)
    lang = normalize_lang(opts.get('lang') or opts.get('language') or opts.get('to'))
    if not lang:
        for tok in positional_no_url:
            cand = normalize_lang(tok.rstrip('.,;:!?'))
            if cand:
                lang = cand
                break
    return url, lang, opts, positional_no_url


HELP_TEXT = """Alphpost_bot — dub a public video link with AI voices.

1) Start a new dub
   /dub <video_url> [language] [options]
   or just send the video URL.

   Defaults: Hindi (hi), 2 voices, speed 1.2, original audio muted.
   Works with public Google Drive links ("Anyone with the link") and direct MP4/MOV URLs.

   Options (key=value):
     lang=hi|ur|en|bn|ar|es|fr|de|tr|id|...   target language
     speakers=1|2                             voices to use (default 2 when available)
     mode=dub|subtitles                       dub (default) or subtitles only
     speed=1.2                                voice speed 0.8–2.0
     provider=auto|edge|kokoro|gemini         voice engine
     v1=<voice_id>  v2=<voice_id>             override speaker voices
     subs=on|off                              burn subtitles (default off)
     orig=0.0                                 original volume 0–1
     tag=<name>  title=<text>                 release tag/title

   Examples:
     /dub https://drive.google.com/file/d/FILE_ID/view
     /dub https://example.com/video.mp4 ur speakers=2 speed=1.3
     /dub https://example.com/video.mp4 lang=en mode=subtitles

2) Review & fix speakers/translations
   Open the review page: """ + PAGES_REVIEW + """
   Download the corrected JSON, then send that .json file here.
   Caption it: /publish <video_url> [tag=...] [speed=1.2]
   The bot commits it to reviews/ and re-dubs with your exact edited cues
   (Gemini transcription/translation is skipped).

3) /status — recent runs
   /help — this message

When a dub finishes, the release link arrives in this chat automatically.
"""


def build_dub_inputs(url, lang, opts, update_id):
    lang = normalize_lang(lang) or 'hi'
    code = lang.split('-')[0]
    def_v1, def_v2 = VOICES.get(code, ('', ''))
    v1 = (opts.get('v1') or opts.get('voice1') or def_v1 or '').strip()
    v2_src = opts.get('v2') or opts.get('voice2')
    v2 = (v2_src if v2_src is not None else def_v2 or '').strip()
    if v2.lower() in ('none', 'off', '0'):
        v2 = ''
    try:
        speakers = int(str(opts.get('speakers') or opts.get('speaker_count') or '').strip() or (2 if v2 else 1))
    except Exception:
        speakers = 2 if v2 else 1
    speakers = max(1, min(4, speakers))
    if speakers == 1:
        v2 = ''
    mode = (opts.get('mode') or 'dub').strip().lower()
    if mode not in ('dub', 'subtitles'):
        mode = 'dub'
    provider = (opts.get('provider') or opts.get('voice_provider') or 'edge').strip().lower()
    if provider not in ('auto', 'edge', 'gemini', 'kokoro'):
        provider = 'edge'
    speed = clamp_float(opts.get('speed') or opts.get('voice_speed'), 0.8, 2.0, 1.2)
    orig = clamp_float(opts.get('orig') or opts.get('original_volume'), 0.0, 1.0, 0.0)
    subs = parse_bool(opts.get('subs') or opts.get('burn_subtitles'), False)
    source = (opts.get('source') or opts.get('source_language') or 'auto').strip() or 'auto'
    tag = safe_tag(opts.get('tag')) if opts.get('tag') else new_tag(code, update_id)
    if tag == 'tg':
        tag = new_tag(code, update_id)
    lang_name = LANG_NAMES.get(code, lang)
    title = (opts.get('title') or f'{lang_name} dub — {tag}').strip()[:100]
    inputs = {
        'video_url': url,
        'transcript_url': '',
        'target_language': lang,
        'source_language': source,
        'mode': mode,
        'voice_provider': provider,
        'voice_1': 'default',
        'voice_1_custom': v1,
        'voice_2': 'none',
        'voice_2_custom': v2,
        'speaker_count': str(speakers),
        'original_volume': f'{orig:g}',
        'voice_speed': f'{speed:g}',
        'burn_subtitles': 'true' if subs else 'false',
        'tag': tag,
        'title': title,
    }
    summary = {
        'tag': tag,
        'lang': lang_name,
        'v1': v1,
        'v2': v2,
        'speakers': speakers,
        'speed': speed,
        'mode': mode,
        'provider': provider,
    }
    return inputs, summary


def handle_dub(chat_id, text, update_id, message_id=None):
    url, lang, opts, _ = parse_dub_request(text)
    if not url:
        send_message(chat_id, 'Send a public video URL, e.g.\n/dub https://drive.google.com/file/d/FILE_ID/view\n\n/help for all options.', reply_to=message_id)
        return
    if not re.match(r'^https?://', url):
        send_message(chat_id, 'The video link must start with http:// or https://', reply_to=message_id)
        return
    inputs, s = build_dub_inputs(url, lang, opts, update_id)
    try:
        dispatch_workflow(inputs)
    except Exception as e:
        log(f'dispatch failed: {e}')
        send_message(chat_id, f'❌ Could not start the dub: {e}', reply_to=message_id)
        return
    log(f'dispatched dub tag={s["tag"]} lang={s["lang"]} url={url[:120]}')
    voices_text = ' + '.join([v for v in (s['v1'], s['v2']) if v]) or 'auto'
    msg = (
        '🎬 Dub started\n'
        f'Tag: {s["tag"]}\n'
        f'Language: {s["lang"]} · {s["mode"]} · {s["speakers"]} speaker(s) · speed {s["speed"]:g}\n'
        f'Voices: {voices_text}\n\n'
        f'▶ Progress: {ACTIONS_URL}\n'
        f'📝 Review page (opens newest transcript when done): {PAGES_REVIEW}\n'
        f'📦 Release: {RELEASE_BASE}{s["tag"]}\n\n'
        'Usually ready in ~4–8 minutes. The release link will be sent here automatically.'
    )
    send_message(chat_id, msg, reply_to=message_id)


def handle_status(chat_id, message_id=None):
    try:
        runs = recent_runs(4)
    except Exception as e:
        send_message(chat_id, f'Could not read recent runs: {e}', reply_to=message_id)
        return
    if not runs:
        send_message(chat_id, 'No translate runs yet.', reply_to=message_id)
        return
    lines = ['Recent translate runs:']
    for r in runs:
        status = r.get('status') or '?'
        conc = r.get('conclusion')
        state = f'{status}/{conc}' if conc else status
        title = (r.get('display_title') or '').strip()[:70]
        lines.append(f'#{r.get("run_number", "?")} {state} — {title}\n  {r.get("html_url", "")}')
    send_message(chat_id, '\n'.join(lines), reply_to=message_id)


def _voice_map_from_payload(payload):
    raw = payload.get('voices') if isinstance(payload, dict) else None
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                out[str(k)] = str(v.get('voice') or '').strip()
            elif isinstance(v, str):
                out[str(k)] = v.strip()
    elif isinstance(raw, list):
        for i, v in enumerate(raw):
            if isinstance(v, dict):
                out[str(i + 1)] = str(v.get('voice') or '').strip()
            elif isinstance(v, str):
                out[str(i + 1)] = v.strip()
    return out


def handle_document(msg, caption):
    chat_id = msg['chat']['id']
    message_id = msg.get('message_id')
    doc = msg.get('document') or {}
    file_name = doc.get('file_name') or 'transcript.json'
    caption = str(caption or '').strip()
    raw_caption = caption
    if caption.startswith('/'):
        parts = caption.split(None, 1)
        command = parts[0][1:].split('@')[0].lower()
        if command not in ('publish', 'dub', 'redub'):
            send_message(chat_id, 'To publish a corrected transcript, caption the JSON file: /publish <video_url> [tag=...]', reply_to=message_id)
            return
        rest = parts[1] if len(parts) > 1 else ''
        # Drop leading video URL before generic key=value parsing.
        tokens = rest.split()
        opts, positional = parse_key_values(tokens)
        url = ''
        for tok in positional:
            if tok.startswith(('http://', 'https://')):
                url = tok.rstrip('.,;:!?)]}>"\'')
                break
    else:
        opts, positional = parse_key_values(caption.split())
        url = extract_url(caption)
    if not file_name.lower().endswith('.json') and not caption.startswith('/publish'):
        send_message(chat_id, 'Attach the corrected transcript as a .json file, with caption: /publish <video_url>', reply_to=message_id)
        return
    try:
        blob, _ = telegram_download(doc.get('file_id'))
    except Exception as e:
        send_message(chat_id, f'Could not download that file from Telegram: {e}', reply_to=message_id)
        return
    if len(blob) > 30 * 1024 * 1024:
        send_message(chat_id, 'That JSON file is too large (max 30 MB).', reply_to=message_id)
        return
    try:
        payload = json.loads(blob.decode('utf-8-sig'))
    except Exception as e:
        send_message(chat_id, f'That file is not valid JSON: {e}', reply_to=message_id)
        return
    if not isinstance(payload, dict) or not isinstance(payload.get('segments'), list) or not payload['segments']:
        send_message(chat_id, 'That JSON has no "segments" array — send the corrected translated_transcript.json from the review page.', reply_to=message_id)
        return
    video_url = url or str(payload.get('video_url') or '').strip()
    if not re.match(r'^https?://', video_url):
        send_message(chat_id, 'I need the original video URL. Send the file with caption:\n/publish https://drive.google.com/file/d/FILE_ID/view [tag=...]', reply_to=message_id)
        return
    payload_lang = normalize_lang(opts.get('lang')) or normalize_lang(payload.get('target_code')) or normalize_lang(payload.get('target_language')) or 'hi'
    code = payload_lang.split('-')[0]
    vmap = _voice_map_from_payload(payload)
    seg_ids = set()
    for seg in payload['segments']:
        if isinstance(seg, dict):
            m = re.search(r'\d+', str(seg.get('speaker', '1')))
            seg_ids.add(m.group(0) if m else '1')
    all_ids = set(vmap.keys()) | seg_ids
    def id_key(x):
        return (0, int(x)) if str(x).isdigit() else (1, str(x))
    ids = sorted(all_ids, key=id_key) or ['1']
    def_v1, def_v2 = VOICES.get(code, ('', ''))
    v1 = (opts.get('v1') or vmap.get(ids[0]) or def_v1 or '').strip()
    if len(ids) > 1:
        v2 = (opts.get('v2') if opts.get('v2') is not None else (vmap.get(ids[1]) or def_v2 or '')).strip()
    else:
        v2 = (opts.get('v2') if opts.get('v2') is not None else '').strip()
    if v2.lower() in ('none', 'off', '0'):
        v2 = ''
    try:
        max_speaker = max([int(x) for x in ids if str(x).isdigit()] or [1])
    except Exception:
        max_speaker = 1
    try:
        speakers = int(str(opts.get('speakers') or '').strip() or max(len(ids), max_speaker, 1))
    except Exception:
        speakers = max(len(ids), max_speaker, 1)
    speakers = max(1, min(4, speakers))
    speed = clamp_float(opts.get('speed') or payload.get('voice_speed'), 0.8, 2.0, 1.2)
    orig = clamp_float(opts.get('orig'), 0.0, 1.0, float(payload.get('original_volume') or 0))
    burn = parse_bool(opts.get('subs'), bool(payload.get('burn_subtitles')))
    tag = safe_tag(opts.get('tag')) if opts.get('tag') else new_tag(code, msg.get('message_id'))
    if tag == 'tg':
        tag = new_tag(code, msg.get('message_id'))
    title = (opts.get('title') or f'{LANG_NAMES.get(code, code)} re-dub — {tag}').strip()[:100]
    suffix = ''.join(random.choices(string.ascii_lowercase + string.digits, k=4))
    review_path = f'reviews/{tag}-{suffix}.json'
    try:
        put = put_github_file(review_path, blob if blob.strip() else json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                              f'Add corrected transcript for re-dub: {tag}')
    except Exception as e:
        log(f'commit review failed: {e}')
        send_message(chat_id, f'❌ Could not save the corrected transcript: {e}', reply_to=message_id)
        return
    raw_url = put['raw_url']
    inputs = {
        'video_url': video_url,
        'transcript_url': raw_url,
        'target_language': payload_lang,
        'source_language': str(payload.get('source_language') or 'auto'),
        'mode': 'dub',
        'voice_provider': (opts.get('provider') or 'edge').strip().lower(),
        'voice_1': 'default',
        'voice_1_custom': v1,
        'voice_2': 'none',
        'voice_2_custom': v2,
        'speaker_count': str(speakers),
        'original_volume': f'{orig:g}',
        'voice_speed': f'{speed:g}',
        'burn_subtitles': 'true' if burn else 'false',
        'tag': tag,
        'title': title,
    }
    try:
        dispatch_workflow(inputs)
    except Exception as e:
        log(f'dispatch review failed: {e}')
        send_message(chat_id, f'❌ Saved {review_path} but could not start the workflow: {e}', reply_to=message_id)
        return
    log(f'dispatched review re-dub tag={tag} cues={len(payload["segments"])} path={review_path}')
    voices_text = ' + '.join([v for v in (v1, v2) if v]) or 'auto'
    send_message(chat_id, (
        '✅ Corrected transcript received — re-dub started\n'
        f'Tag: {tag}\n'
        f'Cues: {len(payload["segments"])} · Language: {LANG_NAMES.get(code, payload_lang)} · speed {speed:g}\n'
        f'Voices: {voices_text}\n'
        f'Gemini transcription/translation skipped.\n\n'
        f'▶ Progress: {ACTIONS_URL}\n'
        f'📦 Release: {RELEASE_BASE}{tag}\n'
        f'📝 Saved JSON: {raw_url}'
    ), reply_to=message_id)


def handle_update(update):
    msg = update.get('message')
    if not isinstance(msg, dict):
        return
    chat = msg.get('chat') or {}
    chat_id = str(chat.get('id') or '')
    if not ALLOWED_CHAT or chat_id != ALLOWED_CHAT:
        log(f'ignored message from chat {chat_id or "?"} (not owner)')
        return
    msg_date = int(msg.get('date') or 0)
    if msg_date and time.time() - msg_date > MAX_MESSAGE_AGE:
        log(f'ignored stale message from {time.strftime("%Y-%m-%d %H:%M", time.gmtime(msg_date))}')
        return
    msg_id = msg.get('message_id')
    text = (msg.get('text') or '').strip()
    caption = (msg.get('caption') or '').strip()
    doc = msg.get('document')
    if doc:
        handle_document(msg, caption or text)
        return
    if not text:
        return
    if text.startswith('/'):
        head = text.split(None, 1)[0][1:]
        command = head.split('@')[0].lower()
        rest = text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ''
        if command in ('start', 'help'):
            send_message(chat_id, HELP_TEXT, reply_to=msg_id)
        elif command == 'dub':
            handle_dub(chat_id, rest, update.get('update_id'), msg_id)
        elif command == 'publish':
            send_message(chat_id, 'Attach the corrected transcript .json file with caption:\n/publish <video_url> [tag=...] [speed=1.2]', reply_to=msg_id)
        elif command == 'status':
            handle_status(chat_id, msg_id)
        else:
            send_message(chat_id, 'Unknown command. Send /help for commands.', reply_to=msg_id)
        return
    if re.search(r'https?://\S+', text):
        handle_dub(chat_id, text, update.get('update_id'), msg_id)
    else:
        send_message(chat_id, 'Send a public video URL to start dubbing, or /help for commands.', reply_to=msg_id)


def poll_once(offset, timeout):
    payload = {'timeout': max(1, int(timeout)), 'allowed_updates': ['message']}
    if offset is not None:
        payload['offset'] = int(offset)
    res = tg('getUpdates', payload, timeout=max(20, int(timeout) + 15))
    return res.get('result') or []


def main():
    if not TG_TOKEN or not GH_TOKEN or not ALLOWED_CHAT:
        log('missing TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID / GITHUB_TOKEN')
        sys.exit(2)
    try:
        info = tg('getWebhookInfo', timeout=20).get('result') or {}
        log(f'webhook={"set" if info.get("url") else "none"} pending={info.get("pending_update_count", 0)}')
    except Exception as e:
        log(f'getWebhookInfo failed: {e}')
    try:
        state, sha = load_state()
    except Exception as e:
        log(f'load_state failed: {e}')
        state, sha = {}, None
    offset = state.get('offset')
    log(f'starting poll loop seconds={RUN_SECONDS:g} offset={offset}')
    deadline = time.time() + RUN_SECONDS
    while time.time() < deadline:
        remaining = deadline - time.time()
        poll_timeout = min(40, max(1, int(remaining)))
        try:
            updates = poll_once(offset, poll_timeout)
        except Exception as e:
            log(f'getUpdates failed: {e}')
            time.sleep(3)
            continue
        if not updates:
            continue
        log(f'received {len(updates)} update(s)')
        for upd in updates:
            uid = upd.get('update_id')
            if uid is not None:
                offset = int(uid) + 1
            try:
                handle_update(upd)
            except Exception as e:
                log(f'update {uid} failed: {e}')
                try:
                    msg = (upd.get('message') or {})
                    if str((msg.get('chat') or {}).get('id') or '') == ALLOWED_CHAT:
                        send_message(ALLOWED_CHAT, f'⚠️ Bot error while handling that message: {e}')
                except Exception:
                    pass
            if offset is not None:
                try:
                    state['offset'] = offset
                    sha = save_state(state, sha)
                except Exception as e:
                    log(f'save_state failed: {e}')
    log('run window finished')


if __name__ == '__main__':
    main()
