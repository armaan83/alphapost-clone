#!/usr/bin/env python3
"""Cloud video translator (GitHub Actions) - free, no local PC.

Replicates AlphaPost's Video Translator flow on a cloud runner:

  1. Download the source video (public URL / public Google Drive link).
  2. Extract audio locally and split it into short pieces (default 120 s).
  3. Send ONLY each audio piece to Gemini (user's free Gemini key) to
     transcribe + translate it into subtitle-sized timed segments.
  4. Optionally dub the video:
       - Gemini TTS (natural voices, ~15 requests/day on a free key), or
       - edge-tts / Kokoro fallback (free, no key, unlimited, more robotic).
     Segments that cannot be voiced keep the original sound.
  5. Rebuild the video with ffmpeg: mix the new voice over the original audio
     (at the chosen original volume), burn translated subtitles in the right
     script (incl. RTL Urdu/Arabic), export MP4 + .srt.

Everything runs on the GitHub Actions runner. Nothing is processed on a PC.

Env:
  GEMINI_KEY / GEMINI_KEYS   free Gemini API key(s), comma-separated allowed
  GEMINI_TTS_KEY             optional separate key for Gemini TTS
  TRANSLATE_MODEL            default gemini-3.5-flash (or TRANSLATE_MODELS)
  TTS_MODELS                 default gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts
"""
import argparse
import array
import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

SAMPLE_RATE = 24000
GEMINI_BASE = 'https://generativelanguage.googleapis.com/v1beta'
INTERACTIONS_URL = f'{GEMINI_BASE}/interactions'
DEFAULT_STYLE = 'clear, natural, expressive narration'
# Edge-TTS pads every clip with ~1-1.6 s of leading/trailing silence, which
# wrecks timing when clips are placed on the video timeline. Trim it.
TRIM_AUDIO_FILTER = (
    'silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03,'
    'areverse,'
    'silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03,'
    'areverse,'
    'apad=pad_dur=0.04'
)

# ----------------------------------------------------------------------------
# Language metadata: name, script/RTL, subtitle font, free edge-tts voice
# ----------------------------------------------------------------------------
LANGS = {
    'en': dict(name='English', rtl=False, font='DejaVu Sans', edge='en-US-GuyNeural'),
    'ur': dict(name='Urdu', rtl=True, font='Noto Naskh Arabic', edge='ur-PK-UzmaNeural'),
    'hi': dict(name='Hindi', rtl=False, font='Noto Sans Devanagari', edge='hi-IN-SwaraNeural'),
    'bn': dict(name='Bangla', rtl=False, font='Noto Sans Bengali', edge='bn-BD-NabanitaNeural'),
    'ar': dict(name='Arabic', rtl=True, font='Noto Naskh Arabic', edge='ar-SA-ZariyahNeural'),
    'fa': dict(name='Persian', rtl=True, font='Noto Naskh Arabic', edge='fa-IR-DilaraNeural'),
    'ps': dict(name='Pashto', rtl=True, font='Noto Naskh Arabic', edge='ps-AF-LatifaNeural'),
    'sd': dict(name='Sindhi', rtl=True, font='Noto Naskh Arabic', edge='ur-PK-UzmaNeural'),
    'pa': dict(name='Punjabi', rtl=False, font='Noto Sans Gurmukhi', edge='pa-IN-GurpreetNeural'),
    'mr': dict(name='Marathi', rtl=False, font='Noto Sans Devanagari', edge='mr-IN-AarohiNeural'),
    'ne': dict(name='Nepali', rtl=False, font='Noto Sans Devanagari', edge='ne-NP-SagarNeural'),
    'ta': dict(name='Tamil', rtl=False, font='Noto Sans Tamil', edge='ta-IN-PallaviNeural'),
    'te': dict(name='Telugu', rtl=False, font='Noto Sans Telugu', edge='te-IN-ShrutiNeural'),
    'ml': dict(name='Malayalam', rtl=False, font='Noto Sans Malayalam', edge='ml-IN-MidhunNeural'),
    'kn': dict(name='Kannada', rtl=False, font='Noto Sans Kannada', edge='kn-IN-SapnaNeural'),
    'gu': dict(name='Gujarati', rtl=False, font='Noto Sans Gujarati', edge='gu-IN-DhwaniNeural'),
    'si': dict(name='Sinhala', rtl=False, font='Noto Sans Sinhala', edge='si-LK-ThiliniNeural'),
    'es': dict(name='Spanish', rtl=False, font='DejaVu Sans', edge='es-ES-ElviraNeural'),
    'fr': dict(name='French', rtl=False, font='DejaVu Sans', edge='fr-FR-YvetteNeural'),
    'de': dict(name='German', rtl=False, font='DejaVu Sans', edge='de-DE-KatjaNeural'),
    'it': dict(name='Italian', rtl=False, font='DejaVu Sans', edge='it-IT-ElsaNeural'),
    'pt': dict(name='Portuguese', rtl=False, font='DejaVu Sans', edge='pt-BR-FranciscaNeural'),
    'nl': dict(name='Dutch', rtl=False, font='DejaVu Sans', edge='nl-NL-ColetteNeural'),
    'ru': dict(name='Russian', rtl=False, font='DejaVu Sans', edge='ru-RU-SvetlanaNeural'),
    'uk': dict(name='Ukrainian', rtl=False, font='DejaVu Sans', edge='uk-UA-PolinaNeural'),
    'pl': dict(name='Polish', rtl=False, font='DejaVu Sans', edge='pl-PL-ZofiaNeural'),
    'tr': dict(name='Turkish', rtl=False, font='DejaVu Sans', edge='tr-TR-EmelNeural'),
    'id': dict(name='Indonesian', rtl=False, font='DejaVu Sans', edge='id-ID-GadisNeural'),
    'ms': dict(name='Malay', rtl=False, font='DejaVu Sans', edge='ms-MY-YasminNeural'),
    'vi': dict(name='Vietnamese', rtl=False, font='DejaVu Sans', edge='vi-VN-HoaiMyNeural'),
    'th': dict(name='Thai', rtl=False, font='Noto Sans Thai', edge='th-TH-PremwadeeNeural'),
    'zh': dict(name='Chinese', rtl=False, font='Noto Sans CJK SC', edge='zh-CN-XiaoxiaoNeural'),
    'ja': dict(name='Japanese', rtl=False, font='Noto Sans CJK JP', edge='ja-JP-NanamiNeural'),
    'ko': dict(name='Korean', rtl=False, font='Noto Sans CJK KR', edge='ko-KR-SunHiNeural'),
    'he': dict(name='Hebrew', rtl=True, font='Noto Sans Hebrew', edge='he-IL-HilaNeural'),
    'el': dict(name='Greek', rtl=False, font='DejaVu Sans', edge='el-GR-AthinaNeural'),
    'sv': dict(name='Swedish', rtl=False, font='DejaVu Sans', edge='sv-SE-SofieNeural'),
    'da': dict(name='Danish', rtl=False, font='DejaVu Sans', edge='da-DK-ChristelNeural'),
    'fi': dict(name='Finnish', rtl=False, font='DejaVu Sans', edge='fi-FI-NooraNeural'),
    'no': dict(name='Norwegian', rtl=False, font='DejaVu Sans', edge='nb-NO-PernilleNeural'),
    'cs': dict(name='Czech', rtl=False, font='DejaVu Sans', edge='cs-CZ-VlastaNeural'),
    'ro': dict(name='Romanian', rtl=False, font='DejaVu Sans', edge='ro-RO-AlinaNeural'),
    'hu': dict(name='Hungarian', rtl=False, font='DejaVu Sans', edge='hu-HU-NoemiNeural'),
    'sw': dict(name='Swahili', rtl=False, font='DejaVu Sans', edge='sw-KE-ZuriNeural'),
    'ha': dict(name='Hausa', rtl=False, font='DejaVu Sans', edge='ha-NG-AishatNeural'),
    'fil': dict(name='Filipino', rtl=False, font='DejaVu Sans', edge='fil-PH-BlessicaNeural'),
    'tl': dict(name='Filipino', rtl=False, font='DejaVu Sans', edge='fil-PH-BlessicaNeural'),
}
_RTL_NAMES = {'urdu', 'arabic', 'persian', 'farsi', 'pashto', 'sindhi', 'hebrew', 'dari', 'kurdish'}

# edge-tts voices that can actually read text in the target language's script.
# Listed in preference order (first = best/default male-ish choice, second =
# alternative voice for a second speaker). Used to auto-correct a dropdown
# voice that belongs to another language/script (e.g. an Urdu voice reading
# Hindi/Devanagari text, which edge-tts silently rejects with NoAudioReceived).
COMPATIBLE_EDGE_VOICES = {
    'hi': ['hi-IN-MadhurNeural', 'mr-IN-ManoharNeural', 'ne-NP-SagarNeural',
           'hi-IN-SwaraNeural', 'mr-IN-AarohiNeural', 'ne-NP-HemkalaNeural'],
    'ur': ['ur-PK-AsadNeural', 'ur-IN-SalmanNeural', 'ur-PK-UzmaNeural', 'ur-IN-GulNeural'],
    'mr': ['mr-IN-ManoharNeural', 'mr-IN-AarohiNeural', 'hi-IN-MadhurNeural', 'hi-IN-SwaraNeural'],
    'ne': ['ne-NP-SagarNeural', 'ne-NP-HemkalaNeural', 'hi-IN-MadhurNeural', 'hi-IN-SwaraNeural'],
    'bn': ['bn-BD-PradeepNeural', 'bn-BD-NabanitaNeural', 'bn-IN-BashkarNeural', 'bn-IN-TanishaaNeural'],
    'ar': ['ar-SA-HamedNeural', 'ar-SA-ZariyahNeural', 'ar-EG-ShakirNeural', 'ar-EG-SalmaNeural'],
    'zh': ['zh-CN-YunxiNeural', 'zh-CN-YunjianNeural', 'zh-CN-XiaoxiaoNeural', 'zh-CN-XiaoyiNeural'],
    'en': ['en-US-AndrewNeural', 'en-US-EmmaNeural', 'en-US-BrianNeural', 'en-US-AvaNeural'],
    'es': ['es-ES-AlvaroNeural', 'es-ES-XimenaNeural', 'es-MX-JorgeNeural', 'es-MX-DaliaNeural'],
    'fr': ['fr-FR-YvesNeural', 'fr-FR-YvetteNeural'],
    'de': ['de-DE-ChristophNeural', 'de-DE-TanjaNeural'],
    'it': ['it-IT-DiegoNeural', 'it-IT-IsabellaNeural'],
    'pt': ['pt-BR-AntonioNeural', 'pt-BR-FranciscaNeural'],
    'ru': ['ru-RU-DmitryNeural', 'ru-RU-SvetlanaNeural'],
    'tr': ['tr-TR-AhmetNeural', 'tr-TR-EmelNeural'],
    'id': ['id-ID-ArdiNeural', 'id-ID-GadisNeural'],
    'ms': ['ms-MY-OsmanNeural', 'ms-MY-YasminNeural'],
    'vi': ['vi-VN-NamMinhNeural', 'vi-VN-HoaiMyNeural'],
    'fa': ['fa-IR-FaridNeural', 'fa-IR-DilaraNeural'],
    'ta': ['ta-IN-ValluvarNeural', 'ta-IN-PallaviNeural'],
    'te': ['te-IN-MohanNeural', 'te-IN-ShrutiNeural'],
    'ml': ['ml-IN-MidhunNeural', 'ml-IN-SobhanaNeural'],
    'gu': ['gu-IN-NiranjanNeural', 'gu-IN-DhwaniNeural'],
}


def lang_info(target):
    """Resolve a language code or name to metadata."""
    raw = str(target or 'en').strip()
    key = raw.lower().replace('_', '-')
    code = key.split('-')[0]
    if code in LANGS:
        return dict(LANGS[code], code=code)
    for c, info in LANGS.items():
        if info['name'].lower() == key:
            return dict(info, code=c)
    # Unknown language: let Gemini handle it, use safe defaults.
    rtl = key in _RTL_NAMES
    return dict(name=raw, code=code, rtl=rtl,
                font='Noto Naskh Arabic' if rtl else 'DejaVu Sans',
                edge='en-US-GuyNeural')


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------
def log(msg):
    print(f'[translate] {msg}', flush=True)


def run(cmd, cwd=None, check=True, capture=False):
    log(' '.join(str(c) for c in cmd))
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=capture, text=True)


def has_filter(name):
    out = subprocess.run(['ffmpeg', '-hide_banner', '-filters'],
                         capture_output=True, text=True).stdout or ''
    return re.search(r'\b' + re.escape(name) + r'\b', out) is not None


def probe(path):
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-print_format', 'json',
         '-show_format', '-show_streams', path],
        capture_output=True, text=True).stdout
    try:
        data = json.loads(out)
    except Exception:
        raise SystemExit(f'Could not probe video: {path}')
    streams = data.get('streams') or []
    try:
        duration = float((data.get('format') or {}).get('duration') or 0)
    except Exception:
        duration = 0.0
    if duration <= 0:
        for s in streams:
            if s.get('codec_type') == 'video' and s.get('duration'):
                try:
                    duration = max(duration, float(s['duration']))
                except Exception:
                    pass
    return {
        'duration': duration,
        'has_video': any(s.get('codec_type') == 'video' for s in streams),
        'has_audio': any(s.get('codec_type') == 'audio' for s in streams),
    }


def drive_direct_url(url):
    """Turn a public Google Drive share link into a direct download URL."""
    if 'drive.google.com' not in url and 'docs.google.com' not in url:
        return url
    m = re.search(r'/d/([-\w]{20,})', url) or re.search(r'[?&]id=([-\w]{20,})', url)
    if not m:
        return url
    file_id = m.group(1)
    return ('https://drive.usercontent.google.com/download'
            f'?id={file_id}&export=download&confirm=t')


def download(url, path):
    """Download a URL (or copy a local file) with streaming and size logging."""
    if os.path.isfile(url):
        shutil.copyfile(url, path)
        log(f'copied local source -> {os.path.basename(path)} ({os.path.getsize(path)} bytes)')
        return
    is_drive = 'drive.google.com' in url or 'docs.google.com' in url
    url = drive_direct_url(url)
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (AlphaPostTranslate)',
        'Accept': '*/*',
    })
    tmp = path + '.part'
    with urllib.request.urlopen(req, timeout=600) as resp, open(tmp, 'wb') as f:
        ctype = (resp.headers.get('Content-Type') or '').lower()
        final_url = (resp.geturl() or '').lower()
        total = 0
        checked = False
        while True:
            buf = resp.read(1024 * 1024)
            if not buf:
                break
            if not checked:
                checked = True
                head = buf[:512].lower()
                if 'text/html' in ctype or b'<html' in head or b'<!doctype' in head:
                    f.close()
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    if is_drive or 'accounts.google.com' in final_url:
                        raise SystemExit(
                            'Google Drive returned a sign-in page instead of the video. '
                            'The file is not shared publicly. In Google Drive open Share -> '
                            'General access -> Anyone with the link (Viewer), then resend the link.')
                    raise SystemExit(
                        'Download returned a web page, not a video. '
                        'Use a public direct video link (Google Drive: Anyone with the link).')
            total += len(buf)
            if total > 4 * 1024 * 1024 * 1024:
                raise SystemExit('source video is larger than 4 GB')
            f.write(buf)
    os.replace(tmp, path)
    log(f'downloaded source video ({total} bytes, content-type {ctype or "unknown"})')


# ----------------------------------------------------------------------------
# Gemini transcription + translation
# ----------------------------------------------------------------------------
def gemini_keys():
    keys = []
    for env in ('GEMINI_KEYS', 'GEMINI_KEY'):
        for k in os.environ.get(env, '').split(','):
            k = k.strip()
            if k and k not in keys:
                keys.append(k)
    return keys


def gemini_tts_keys():
    keys = []
    for env in ('GEMINI_TTS_KEYS', 'GEMINI_TTS_KEY'):
        for k in os.environ.get(env, '').split(','):
            k = k.strip()
            if k and k not in keys:
                keys.append(k)
    return keys or gemini_keys()


def http_json(url, body, headers, timeout=180):
    data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=data, method='POST',
                                 headers={'Content-Type': 'application/json',
                                          'User-Agent': 'AlphaPostTranslate', **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8')), r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', errors='replace')
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {'error': {'message': raw[:400]}}
        return parsed, e.code
    except Exception as e:
        return {'error': {'message': str(e)}}, 0


def err_message(body):
    try:
        return str((body.get('error') or {}).get('message') or body)[:300]
    except Exception:
        return str(body)[:300]


def build_translate_prompt(target_info, source_language, detect_speakers=False, speaker_count=0):
    src = 'the spoken language (detect it automatically)' if str(source_language).lower() in ('', 'auto') \
        else source_language
    script_note = ' Use the standard script of the target language and natural right-to-left punctuation where relevant.' \
        if target_info['rtl'] else ' Use the standard script of the target language.'
    if detect_speakers:
        shape = ('{"language":"<detected source language>","segments":['
                 '{"start":0.0,"end":2.8,"speaker":"1","source":"original words",'
                 '"translation":"translated words"}]}')
        try:
            count = int(speaker_count or 0)
        except Exception:
            count = 0
        if count >= 2:
            speaker_rules = (
                f'This clip contains {count} different speakers in conversation '
                '(they talk to each other, like a dialogue or interview). '
                f'Every cue MUST be assigned to one of the {count} speakers with labels '
                + ', '.join(f'"{i}"' for i in range(1, count + 1)) + '. '
                'NEVER put every cue under "1": whenever the person speaking changes, the label '
                'must change too. Separate the speakers by their voice (pitch, timbre, accent, '
                'age, rhythm) - even two speakers of the same gender with similar-sounding male '
                'or female voices must get different labels. '
                'Label the first/main speaker "1", the next distinct voice "2", and so on. '
                'Use the same label every time the same person speaks. '
            )
        else:
            speaker_rules = (
                'Also identify who is speaking in each cue from the sound of the voice. '
                'Listen closely for pitch, timbre, accent, age and speaking rhythm. '
                'Two different people can both be male (or both female): even if their voices are '
                'similar, separate them into different speaker labels whenever the voice clearly changes. '
                'Label the main/first speaker "1", the next distinct voice "2", then "3" and so on '
                '(up to 4 speakers). Use the same label every time that voice speaks in this clip, '
                'even across sentences. Only use "1" for every cue when you truly hear a single voice. '
            )
    else:
        shape = ('{"language":"<detected source language>","segments":['
                 '{"start":0.0,"end":2.8,"source":"original words","translation":"translated words"}]}')
        speaker_rules = ''
    system = (
        'You are a professional video subtitle translator and transcription engine. '
        f'You receive one short audio clip whose source language is {src}. '
        'First write down every spoken line with accurate timestamps, then translate each line into '
        f'{target_info["name"]}.{script_note} '
        'Return ONLY valid JSON with this exact shape:\n'
        f'{shape}\n'
        'Rules: start/end are seconds relative to the START of the audio clip (0.0 at clip start). '
        'Split the speech into natural subtitle-sized cues: one sentence or clause per cue, '
        'usually 2-7 seconds and at most about 12 words per cue; never merge unrelated sentences. '
        'TIMING: each translated line is spoken by a TTS voice inside the same start-end window, '
        'so keep it CONCISE. Aim for at most ~8-10 characters per second of cue duration '
        '(Indic/Arabic scripts) or ~3-4 words per second (Latin scripts). If a literal translation '
        'is longer, shorten the wording naturally instead of adding extra words, but never drop '
        'names, numbers or the key meaning. '
        + speaker_rules +
        'Do not skip speech or leave out lines; keep names, numbers and meaning. '
        'If there is no speech, return an empty segments array.'
    )
    user = (f'Transcribe this audio clip and translate the spoken words to {target_info["name"]}. '
            'Timestamps must be relative to the start of this clip. Return JSON only.')
    return system, user


def strip_fences(text):
    text = (text or '').strip()
    text = re.sub(r'^```(?:json)?\s*', '', text)
    text = re.sub(r'\s*```$', '', text)
    return text.strip()


def parse_json_loose(text):
    text = strip_fences(text)
    try:
        return json.loads(text)
    except Exception:
        pass
    # Try to find the outermost JSON object/array in the text.
    for open_ch, close_ch in (('{', '}'), ('[', ']')):
        i = text.find(open_ch)
        j = text.rfind(close_ch)
        if i >= 0 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except Exception:
                pass
    return None


def normalise_segments(raw, chunk_duration, offset):
    """Return validated global-timed segments from parsed JSON."""
    items = raw.get('segments') if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        return []
    parsed = []
    for it in items:
        if not isinstance(it, dict):
            continue
        translation = str(it.get('translation') or it.get('text') or it.get('translated') or '').strip()
        if not translation:
            continue
        source = str(it.get('source') or it.get('original') or '').strip()
        try:
            start = float(it.get('start', it.get('start_time', 0)))
        except Exception:
            start = None
        try:
            end = float(it.get('end', it.get('end_time', 0)))
        except Exception:
            end = None
        speaker = str(it.get('speaker', it.get('speaker_id', it.get('speakerId', '1'))) or '1').strip()
        m = re.search(r'\d+', speaker)
        speaker = m.group(0) if m else '1'
        parsed.append({'start': start, 'end': end, 'translation': translation,
                       'source': source, 'speaker': speaker})

    if not parsed:
        return []

    # Fallback timing: distribute the clip duration by text length.
    bad_times = any(s['start'] is None or s['end'] is None or
                    s['start'] < 0 or s['end'] <= s['start'] or
                    s['start'] > chunk_duration + 1 or s['end'] > chunk_duration + 5
                    for s in parsed)
    if bad_times:
        weights = [max(1, len(s['translation'])) for s in parsed]
        total_w = float(sum(weights))
        cur = 0.0
        for s, w in zip(parsed, weights):
            dur = chunk_duration * (w / total_w)
            s['start'], s['end'] = cur, cur + dur
            cur += dur

    # Clamp and make monotonic / non-overlapping.
    out = []
    prev_end = 0.0
    for s in sorted(parsed, key=lambda x: float(x['start'])):
        start = max(prev_end, min(float(s['start']), max(0.0, chunk_duration - 0.3)))
        end = max(start + 0.3, min(float(s['end']), chunk_duration))
        if end <= start + 0.05:
            end = min(chunk_duration, start + 0.8)
        if end > chunk_duration:
            end = chunk_duration
            if end <= start:
                start = max(0.0, end - 0.5)
        out.append({
            'start': round(offset + start, 3),
            'end': round(offset + end, 3),
            'translation': s['translation'],
            'source': s['source'],
            'speaker': s.get('speaker') or '1',
        })
        prev_end = end
    return out


def translate_chunk(chunk, target_info, source_language, models, keys, workdir,
                    detect_speakers=False, speaker_count=0, model_state=None):
    """Transcribe + translate one audio chunk with Gemini. Returns segments or None.

    Rotates across every (model, key) pair. A model/key that returns 429 or
    5xx is put on a short cooldown and the next model is tried immediately,
    so one model's per-minute limit cannot leave a chunk untranslated.
    """
    cache = os.path.join(workdir, 'translate', f'chunk_{chunk["index"]:03d}.json')
    if os.path.isfile(cache):
        try:
            data = json.load(open(cache, encoding='utf-8'))
            meta = data.get('_meta') or {}
            if (meta.get('target') == target_info['name'] and
                    meta.get('source') == str(source_language) and
                    bool(meta.get('speakers')) == bool(detect_speakers) and
                    int(meta.get('speaker_count') or 0) == int(speaker_count or 0) and
                    isinstance(data.get('segments'), list)):
                log(f'chunk {chunk["index"]+1} translation cached ({len(data["segments"])} cues)')
                return data['segments']
        except Exception:
            pass

    if not keys:
        log('GEMINI_KEY is not set - cannot transcribe/translate audio')
        return None

    audio_b64 = base64.b64encode(open(chunk['path'], 'rb').read()).decode()
    system, user = build_translate_prompt(target_info, source_language, detect_speakers, speaker_count)
    body = {
        'systemInstruction': {'parts': [{'text': system}]},
        'contents': [{'role': 'user', 'parts': [
            {'text': user},
            {'inlineData': {'mimeType': 'audio/wav', 'data': audio_b64}},
        ]}],
        'generationConfig': {
            'temperature': 0.15,
            'responseMimeType': 'application/json',
            'maxOutputTokens': 8192,
        },
    }

    if model_state is None:
        model_state = {}
    cooldown = model_state.setdefault('cooldown', {})
    total_pairs = max(1, len(models) * len(keys))
    max_attempts = max(total_pairs + 2, int(os.environ.get('TRANSLATE_MAX_ATTEMPTS', '0') or 0))
    attempt = 0
    wait_rounds = 0
    while attempt < max_attempts:
        now = time.time()
        pair = None
        for step in range(total_pairs):
            idx = (attempt + step) % total_pairs
            cand_model = models[idx % len(models)]
            cand_key = keys[(idx // len(models)) % len(keys)]
            key_id = hashlib.sha256(cand_key.encode('utf-8')).hexdigest()[:8]
            if cooldown.get((cand_model, key_id), 0) <= now:
                pair = (cand_model, cand_key, cand_model, key_id)
                break
        if pair is None:
            soonest = min(cooldown.values()) if cooldown else now
            wait_s = max(1.0, min(70.0, soonest - now))
            if wait_rounds >= 2:
                break
            wait_rounds += 1
            log(f'chunk {chunk["index"]+1}: all Gemini models rate-limited, waiting {wait_s:.0f}s')
            time.sleep(wait_s)
            continue
        model, key, _, key_id = pair
        url = f'{GEMINI_BASE}/models/{urllib.parse.quote(model)}:generateContent'
        resp, code = http_json(url, body, {'x-goog-api-key': key}, timeout=240)
        if code == 200:
            try:
                parts = resp['candidates'][0]['content']['parts']
                text = ''.join(p.get('text', '') for p in parts)
            except Exception:
                text = ''
            parsed = parse_json_loose(text)
            segs = normalise_segments(parsed, chunk['duration'], chunk['start'])
            if segs:
                with open(cache, 'w', encoding='utf-8') as f:
                    json.dump({'_meta': {'target': target_info['name'],
                                         'source': str(source_language),
                                         'speakers': bool(detect_speakers),
                                         'speaker_count': int(speaker_count or 0),
                                         'model': model},
                               'segments': segs}, f, ensure_ascii=False, indent=1)
                log(f'chunk {chunk["index"]+1} translated ({model}, {len(segs)} cues)')
                return segs
            log(f'chunk {chunk["index"]+1} returned no usable segments ({model}); trying next model')
        elif code == 429:
            log(f'chunk {chunk["index"]+1} Gemini quota/rate limit HTTP 429 ({model}) - trying next model')
            cooldown[(model, key_id)] = time.time() + 65
            time.sleep(1.0)
        elif code in (500, 502, 503, 504):
            log(f'chunk {chunk["index"]+1} Gemini busy HTTP {code} ({model}) - trying next model')
            cooldown[(model, key_id)] = time.time() + 15
            time.sleep(1.0)
        else:
            log(f'chunk {chunk["index"]+1} Gemini HTTP {code} ({model}): {err_message(resp)[:180]}')
            # Some Gemini endpoints reject JSON response mode together with audio
            # input; drop it and let parse_json_loose handle fenced/plain output.
            gc = body.get('generationConfig') or {}
            if code == 400 and 'responseMimeType' in gc:
                gc.pop('responseMimeType', None)
                attempt += 1
                log('retrying without responseMimeType')
                continue
            if code in (400, 401, 403):
                cooldown[(model, key_id)] = time.time() + 600
                if len(keys) == 1 and len(models) == 1:
                    return None
        attempt += 1
        if attempt < max_attempts and code not in (429, 500, 502, 503, 504):
            time.sleep(min(15, 3 * (2 ** min(attempt - 1, 3))))
    log(f'chunk {chunk["index"]+1} could not be translated - keeping original sound there')
    return None


# ----------------------------------------------------------------------------
# TTS providers
# ----------------------------------------------------------------------------
class QuotaExhausted(Exception):
    pass


def gemini_tts_wav(text, voice, style, model, key):
    """Generate WAV bytes using Gemini TTS interactions API."""
    body = {
        'model': model,
        'input': [{'type': 'user_input', 'content': [{
            'type': 'text', 'text': text,
            'annotations': [{'type': 'speech_metadata', 'style': style}],
        }]}],
        'response_format': {'type': 'audio', 'mime_type': 'audio/wav', 'sample_rate': 24000},
        'generation_config': {'speech_config': [{'voice': voice}]},
    }
    resp, code = http_json(INTERACTIONS_URL, body, {'x-goog-api-key': key})
    if code in (429, 403):
        raise QuotaExhausted(f'HTTP {code}: {err_message(resp)[:140]}')
    if code != 200:
        raise RuntimeError(f'Gemini TTS HTTP {code}: {err_message(resp)[:160]}')
    b64 = (resp.get('output_audio') or {}).get('data')
    if not b64:
        for step in resp.get('steps', []) or []:
            for c in (step.get('content') or []):
                if c.get('type') == 'audio' and c.get('data'):
                    b64 = c['data']
                    break
            if b64:
                break
    if not b64:
        raise RuntimeError('Gemini TTS returned no audio')
    return base64.b64decode(b64)


def edge_tts_mp3(text, voice, out_mp3):
    """Free unlimited Microsoft Edge read-aloud voice (no key). Retries transient failures.

    Returns (ok, error_text). Fails fast when the voice cannot speak the text's
    language/script (NoAudioReceived) instead of wasting retries.
    """
    def cannot_speak(err):
        name = type(err).__name__
        msg = str(err).lower()
        return 'noaudioreceived' in name.lower() or 'may not be able to speak' in msg

    try:
        import edge_tts  # type: ignore
        async def go():
            await edge_tts.Communicate(text, voice).save(out_mp3)
        last_err = None
        for attempt in range(3):
            try:
                asyncio.run(go())
                if os.path.isfile(out_mp3) and os.path.getsize(out_mp3) > 500:
                    return True, ''
                last_err = RuntimeError('edge-tts produced no audio file')
            except Exception as e:
                last_err = e
                if cannot_speak(e):
                    return False, f'{type(e).__name__}: voice cannot speak this text/language'
                log(f'edge-tts attempt {attempt+1} failed: {str(e)[:120]}')
                time.sleep(1.5 * (attempt + 1))
        log(f'edge-tts python API failed: {str(last_err)[:140]} - trying CLI')
    except Exception as e:
        last_err = e
        log(f'edge-tts import failed: {str(e)[:140]} - trying CLI')
    exe = shutil.which('edge-tts')
    if exe:
        for attempt in range(2):
            try:
                subprocess.run([exe, '--voice', voice, '--text', text,
                                '--write-media', out_mp3],
                               check=True, capture_output=True, timeout=180)
                if os.path.isfile(out_mp3) and os.path.getsize(out_mp3) > 500:
                    return True, ''
            except Exception as e:
                last_err = e
                if 'no audio was received' in str(e).lower():
                    return False, 'NoAudioReceived: voice cannot speak this text/language'
                log(f'edge-tts CLI attempt {attempt+1} failed: {str(e)[:140]}')
                time.sleep(1.5 * (attempt + 1))
    return False, str(last_err)[:160] if last_err else 'edge-tts failed'


_KOKORO = None


def kokoro_tts_wav(text, lang_code, voice, out_wav):
    """Optional local/runner Kokoro TTS (English + a few languages)."""
    global _KOKORO
    kcode = {'en': 'a', 'es': 'e', 'fr': 'f', 'hi': 'h', 'it': 'i',
             'ja': 'j', 'pt': 'p', 'zh': 'z'}.get(lang_code)
    if not kcode:
        raise RuntimeError(f'Kokoro has no voice pipeline for language {lang_code}')
    try:
        from kokoro import KPipeline  # type: ignore
        import numpy as np  # type: ignore
        import soundfile as sf  # type: ignore
    except ImportError:
        raise RuntimeError('Kokoro is not installed')
    if _KOKORO is None or _KOKORO[0] != kcode:
        _KOKORO = (kcode, KPipeline(lang_code=kcode))
    pipeline = _KOKORO[1]
    pieces = []
    for item in pipeline(text, voice=voice or 'af_heart', speed=1.0):
        if hasattr(item, 'audio'):
            audio = item.audio
        elif isinstance(item, (tuple, list)):
            audio = item[2]
        elif hasattr(item, '__len__') and len(item) >= 3:
            audio = item[2]
        else:
            audio = item
        if hasattr(audio, 'detach'):
            audio = audio.detach().cpu().numpy()
        elif hasattr(audio, 'numpy'):
            audio = audio.numpy()
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim > 1:
            audio = audio.reshape(-1)
        pieces.append(audio)
    if not pieces:
        raise RuntimeError('Kokoro produced no audio')
    sf.write(out_wav, np.concatenate(pieces), SAMPLE_RATE)


def normalise_voices(raw):
    """Map speaker id -> {'provider': ..., 'voice': ...} from payload.voices.

    Accepts {"1": "ur-PK-AsadNeural", "2": "ur-PK-UzmaNeural"},
    ["voice1", "voice2"], or {"1": {"provider": "edge", "voice": "..."}}.
    Prefixes like "edge:...", "gemini:...", "kokoro:..." are also understood.
    """
    out = {}
    if isinstance(raw, list):
        raw = {str(i + 1): v for i, v in enumerate(raw) if v}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        key = str(k).strip().lower()
        m = re.search(r'\d+', key)
        if m:
            key = m.group(0)
        provider, voice = None, ''
        if isinstance(v, dict):
            provider = str(v.get('provider') or '').strip().lower() or None
            voice = str(v.get('voice') or v.get('name') or '').strip()
        else:
            voice = str(v or '').strip()
        if voice.lower().startswith(('edge:', 'gemini:', 'kokoro:')):
            p, _, rest = voice.partition(':')
            provider, voice = p.lower(), rest.strip()
        if provider not in ('edge', 'gemini', 'kokoro'):
            provider = None
        if voice or provider:
            out[key] = {'provider': provider, 'voice': voice}
    return out


def resolve_voice_compat(voices_map, target_info):
    """Swap edge voices that cannot speak the target language's script.

    Example: an Urdu voice (ur-IN-SalmanNeural) on a Hindi target cannot read
    Devanagari text - edge-tts returns NoAudioReceived for almost every batch.
    We detect it up front and switch to the best compatible voice for the
    target language, warning clearly in the log.
    """
    code = str(target_info.get('code') or '').lower()
    compat = COMPATIBLE_EDGE_VOICES.get(code) or [target_info.get('edge') or '']
    compat = [v for v in compat if v]
    resolved = {}
    used = set()
    for k in sorted(voices_map.keys()):
        spec = dict(voices_map[k])
        v = str(spec.get('voice') or '').strip()
        hint = str(spec.get('provider') or '').strip().lower() or None
        is_edge = (hint == 'edge') or (not hint and v.endswith('Neural') and '-' in v)
        if is_edge and v and compat:
            vlang = v.split('-')[0].lower()
            if vlang != code and v not in compat:
                replacement = next((c for c in compat if c not in used and c != v), compat[0])
                log(f'WARNING: voice {v} (speaker {k}) cannot speak '
                    f'{target_info.get("name")} text - switching to {replacement}')
                spec = {'provider': 'edge', 'voice': replacement}
                v = replacement
        resolved[k] = spec
        if v:
            used.add(v)
    return resolved


def speaker_voice(voices, speaker):
    """Pick the configured voice for one speaker (falls back to speaker 1)."""
    spec = voices.get(str(speaker or '1'))
    if not spec:
        spec = voices.get('1') or voices.get('default') or {}
    return dict(spec) if isinstance(spec, dict) else {'provider': None, 'voice': str(spec)}


def synth_batch(text, batch_index, cfg, target_info, workdir, gemini_state, voice_spec=None):
    """Synthesize one TTS batch -> normalized 24 kHz mono WAV path (or None)."""
    tts_dir = os.path.join(workdir, 'tts')
    os.makedirs(tts_dir, exist_ok=True)
    final_wav = os.path.join(tts_dir, f'batch_{batch_index:03d}.wav')
    meta_path = os.path.join(tts_dir, f'batch_{batch_index:03d}.json')

    voice_spec = voice_spec or {}
    hint = str(voice_spec.get('provider') or '').strip().lower() or None
    vname = str(voice_spec.get('voice') or '').strip()
    if vname.lower().startswith(('edge:', 'gemini:', 'kokoro:')):
        p, _, rest = vname.partition(':')
        hint, vname = p.lower(), rest.strip()
    if hint not in ('edge', 'gemini', 'kokoro'):
        hint = None
    edge_like = bool(vname) and vname.endswith('Neural') and '-' in vname
    if hint is None and edge_like:
        hint = 'edge'
    # Kokoro voice ids look like hm_omega / am_michael / af_heart.
    if hint is None and vname and re.match(r'^(af|am|bf|bm|ef|em|ff|hf|hm|if|im|jf|jm|pf|pm|zf|zm)_', vname):
        hint = 'kokoro'

    provider = (cfg.get('voice_provider') or 'auto').lower()
    if provider not in ('auto', 'gemini', 'edge', 'kokoro', 'none'):
        provider = 'auto'
    default_orders = {
        'auto': ['gemini', 'edge', 'kokoro'],
        'gemini': ['gemini', 'edge'],
        'edge': ['edge'],
        'kokoro': ['kokoro', 'edge'],
        'none': [],
    }
    if hint == 'edge':
        order = ['edge']
    elif hint == 'gemini':
        order = ['gemini', 'edge']
    elif hint == 'kokoro':
        order = ['kokoro', 'edge']
    elif vname:
        # A bare voice name that is not an edge-tts voice: treat it as the
        # configured provider's native voice (Gemini voice for auto/gemini).
        if provider == 'edge':
            order = ['edge']
        elif provider == 'kokoro':
            order = ['kokoro', 'edge']
        elif provider == 'gemini':
            order = ['gemini', 'edge']
        elif provider == 'none':
            order = []
        else:
            order = ['gemini', 'edge', 'kokoro']
    else:
        order = default_orders.get(provider, ['gemini', 'edge', 'kokoro'])

    voice_sig = '|'.join([
        str(voice_spec.get('provider') or ''), vname,
        str(cfg.get('voice_provider') or ''), str(cfg.get('voice') or ''),
        str(cfg.get('edge_voice') or ''), str(cfg.get('kokoro_voice') or ''),
        'trim2',
        'sync3',
    ])
    text_hash = hashlib.sha256((voice_sig + '\n' + text).encode('utf-8')).hexdigest()[:16]
    if os.path.isfile(final_wav) and os.path.getsize(final_wav) > 1000 and os.path.isfile(meta_path):
        try:
            meta = json.load(open(meta_path, encoding='utf-8'))
            if meta.get('hash') == text_hash and meta.get('provider'):
                log(f'batch {batch_index+1} TTS cached ({meta.get("provider")})')
                return final_wav, meta.get('provider')
        except Exception:
            pass

    def normalise(raw_path):
        # Trim leading/trailing silence (edge-tts pads every clip by 1-1.6 s).
        trimmed = final_wav + '.trim.wav'
        run(['ffmpeg', '-y', '-loglevel', 'error', '-i', raw_path, '-af', TRIM_AUDIO_FILTER,
             '-ar', str(SAMPLE_RATE), '-ac', '1', '-c:a', 'pcm_s16le', trimmed])
        if os.path.isfile(trimmed) and os.path.getsize(trimmed) > 1200:
            os.replace(trimmed, final_wav)
        else:
            if os.path.isfile(trimmed):
                try:
                    os.remove(trimmed)
                except OSError:
                    pass
            run(['ffmpeg', '-y', '-loglevel', 'error', '-i', raw_path, '-ar', str(SAMPLE_RATE),
                 '-ac', '1', '-c:a', 'pcm_s16le', final_wav])

    gemini_voice = vname if (vname and not edge_like) else (cfg.get('voice') or 'Charon')
    if vname and (hint == 'edge' or edge_like):
        edge_voice = vname
    elif provider == 'edge' and vname and hint != 'kokoro':
        edge_voice = vname
    else:
        # Includes a Kokoro voice under voice_provider=edge: if Kokoro fails,
        # fall back to the language's compatible edge voice (not "hm_psi").
        edge_voice = cfg.get('edge_voice') or target_info['edge']
    edge_candidates = []
    if edge_voice:
        edge_candidates.append(edge_voice)
    for alt in COMPATIBLE_EDGE_VOICES.get(str(target_info.get('code') or '').lower(), []):
        if alt and alt not in edge_candidates:
            edge_candidates.append(alt)
    # Configured voice first, then at most two script-compatible fallbacks.
    edge_candidates = edge_candidates[:1] + edge_candidates[1:3]
    if vname and (hint == 'kokoro' or (provider == 'kokoro' and not edge_like)):
        kokoro_voice = vname
    else:
        kokoro_voice = cfg.get('kokoro_voice') or 'af_heart'

    used = None
    for p in order:
        if p == 'gemini':
            if gemini_state.get('exhausted') or not gemini_state.get('keys'):
                continue
            models = gemini_state['models']
            for attempt in range(len(models) * max(1, len(gemini_state['keys']))):
                model = models[attempt % len(models)]
                key = gemini_state['keys'][(attempt // len(models)) % len(gemini_state['keys'])]
                try:
                    raw = gemini_tts_wav(text, gemini_voice,
                                         cfg.get('tts_style') or DEFAULT_STYLE, model, key)
                    tmp_raw = os.path.join(tts_dir, f'batch_{batch_index:03d}_gemini.wav')
                    open(tmp_raw, 'wb').write(raw)
                    normalise(tmp_raw)
                    os.remove(tmp_raw)
                    used = f'gemini:{model}:{gemini_voice}'
                    break
                except QuotaExhausted as e:
                    log(f'Gemini TTS limit ({model}): {e}')
                    gemini_state['exhausted'] = True
                    break
                except Exception as e:
                    log(f'Gemini TTS failed ({model}): {str(e)[:160]}')
            if used:
                break
        elif p == 'edge':
            try:
                for cand in edge_candidates:
                    tmp_mp3 = os.path.join(tts_dir, f'batch_{batch_index:03d}_edge.mp3')
                    if os.path.isfile(tmp_mp3):
                        try:
                            os.remove(tmp_mp3)
                        except OSError:
                            pass
                    ok, err = edge_tts_mp3(text, cand, tmp_mp3)
                    if ok:
                        normalise(tmp_mp3)
                        try:
                            os.remove(tmp_mp3)
                        except OSError:
                            pass
                        used = f'edge:{cand}'
                        break
                    log(f'edge-tts voice {cand} failed for batch {batch_index+1}: {err[:140]}')
                    if 'cannot speak' not in err:
                        break  # transient failure - another voice will not help
                if used:
                    break
            except Exception as e:
                log(f'edge-tts error: {str(e)[:140]}')
        elif p == 'kokoro':
            try:
                tmp_k = os.path.join(tts_dir, f'batch_{batch_index:03d}_kokoro.wav')
                kokoro_tts_wav(text, target_info['code'], kokoro_voice, tmp_k)
                normalise(tmp_k)
                os.remove(tmp_k)
                used = f'kokoro:{kokoro_voice}'
                break
            except Exception as e:
                log(f'Kokoro TTS unavailable: {str(e)[:120]}')
                if 'not installed' in str(e).lower():
                    # Don't retry an uninstalled provider on every batch.
                    order = [x for x in order if x != 'kokoro']

    if not used:
        return None, None
    with wave.open(final_wav, 'rb') as w:
        dur = w.getnframes() / float(w.getframerate())
    json.dump({'hash': text_hash, 'provider': used, 'duration': round(dur, 2),
               'text': text[:200]}, open(meta_path, 'w', encoding='utf-8'), ensure_ascii=False)
    log(f'batch {batch_index+1} TTS ok ({used}, {dur:.1f}s, {len(text)} chars)')
    return final_wav, used


# ----------------------------------------------------------------------------
# Subtitle files (SRT + ASS)
# ----------------------------------------------------------------------------
def srt_time(t):
    t = max(0.0, float(t))
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60); ms = int(round((t - int(t)) * 1000))
    if ms >= 1000:
        ms = 0; s += 1
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def ass_time(t):
    t = max(0.0, float(t))
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f'{h}:{m:02d}:{s:05.2f}'


def wrap_caption(text, max_chars, max_lines=2):
    words = str(text).replace('\n', ' ').split()
    if not words:
        return ['']
    lines, cur = [], ''
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + ' ' + w).strip()
    if cur:
        lines.append(cur)
    if len(lines) <= max_lines:
        return lines
    # Re-balance to max_lines if possible, else leave as is.
    full = ' '.join(words)
    target = max(1, (len(full) + max_lines - 1) // max_lines)
    out, cur = [], ''
    for w in words:
        if cur and (len(cur) + 1 + len(w) > target and len(out) < max_lines - 1):
            out.append(cur)
            cur = w
        else:
            cur = (cur + ' ' + w).strip()
    if cur:
        out.append(cur)
    return out


def write_srt(segments, path, max_chars=42):
    blocks = []
    for i, seg in enumerate(segments):
        lines = wrap_caption(seg['translation'], max_chars)
        blocks.append(f'{i+1}\n{srt_time(seg["start"])} --> {srt_time(seg["end"])}\n'
                      + '\n'.join(lines) + '\n')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(blocks))
    log(f'wrote {path} ({len(segments)} cues)')


def ass_escape(text):
    return text.replace('\\', '\\\\').replace('{', '(').replace('}', ')')


def write_ass(segments, path, target_info, font_size=22, max_chars=42):
    rtl = target_info['rtl']
    font = target_info['font']
    # WrapStyle 2 = no automatic word wrapping (we wrap ourselves).
    header = (
        '[Script Info]\n'
        'ScriptType: v4.00+\n'
        'PlayResX: 1280\n'
        'PlayResY: 720\n'
        'WrapStyle: 2\n'
        'ScaledBorderAndShadow: yes\n'
        '\n'
        '[V4+ Styles]\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, '
        'Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, '
        'Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
        f'Style: Default,{font},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,'
        '-1,0,0,0,100,100,0,0,1,1.6,0,2,40,40,34,1\n'
        '\n'
        '[Events]\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
    )
    lines = []
    for seg in segments:
        wrapped = wrap_caption(seg['translation'], max_chars, max_lines=2)
        txt = '\\N'.join(ass_escape(x) for x in wrapped)
        # Small fade in/out; RTL handled by libass bidi + proper font.
        lines.append(f'Dialogue: 0,{ass_time(seg["start"])},{ass_time(seg["end"])},'
                     f'Default,,0,0,0,,{{\\fad(120,120)}}{txt}')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(header + '\n'.join(lines) + '\n')
    log(f'wrote {path} ({len(segments)} cues, font={font}, rtl={rtl})')


# ----------------------------------------------------------------------------
# Audio timeline assembly (pure stdlib wave/array)
# ----------------------------------------------------------------------------
def read_pcm16_mono(path):
    with wave.open(path, 'rb') as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != SAMPLE_RATE:
            raise RuntimeError(f'expected 24k mono PCM16 WAV: {path}')
        data = array.array('h')
        data.frombytes(w.readframes(w.getnframes()))
    return data


def write_pcm16_mono(path, data):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(data.tobytes())


def atempo_chain(factor):
    """ffmpeg atempo filter chain that supports factors above 2.0x."""
    factor = float(factor)
    if factor <= 1.02:
        return ''
    parts = []
    left = factor
    while left > 2.0:
        parts.append('atempo=2.0')
        left /= 2.0
    parts.append(f'atempo={left:.4f}')
    return ','.join(parts)


def build_voice_track(batches, duration, workdir, base_speed=1.2):
    """Place every TTS line at its EXACT original timestamp (strict sync).

    Returns (voice_wav, failed_regions, placed_info).

    - Each TTS clip is silence-trimmed (see TRIM_AUDIO_FILTER) so short lines
      like "हाँ।" take ~0.3 s, not ~1.9 s.
    - Every line starts at its own original cue start time. A line is never
      delayed to wait for the previous one, so delay can never accumulate.
    - base_speed (default 1.2x) makes the voice-over sound brisker than the
      slow natural TTS pacing while still finishing each line inside its slot.
    - If a translated line is still longer than the time until the next
      original cue starts, it is time-compressed further (pitch-preserving
      atempo, chained for speeds above 2x) just enough to end inside its slot.
      The next line still starts on its original timestamp.
    - The timeline therefore stays locked to the source video from start to
      finish.
    """
    base_speed = max(0.8, min(2.0, float(base_speed or 1.0)))
    total = int(duration * SAMPLE_RATE)
    track = array.array('h', [0]) * total
    failed = []
    placed = [{'start': None, 'end': None, 'speed': None} for _ in batches]
    tts_dir = os.path.join(workdir, 'tts')

    clips = []
    for i, b in enumerate(batches):
        path = b.get('wav')
        if not path or not os.path.isfile(path):
            failed.append((float(b['start']), float(b['end'])))
            log(f'line {i+1}: no TTS audio - original sound kept at {b["start"]:.1f}-{b["end"]:.1f}s')
            clips.append(None)
            continue
        data = read_pcm16_mono(path)
        clips.append({'path': path, 'data': data,
                      'dur': len(data) / float(SAMPLE_RATE), 'index': i, 'batch': b})

    order = sorted(range(len(batches)), key=lambda k: float(batches[k]['start']))
    factors = []
    max_speed_used = 0.0
    fast_count = 0
    for pos, i in enumerate(order):
        b = batches[i]
        c = clips[i]
        if not c:
            continue
        desired = float(b['start'])
        next_idx = order[pos + 1] if pos + 1 < len(order) else None
        next_start = float(batches[next_idx]['start']) if next_idx is not None else float(duration)
        # Hard slot: from this line's original start until the next line's
        # original start (minus 20 ms safety gap).
        window = max(0.08, min(float(duration), next_start) - desired - 0.02)
        raw_dur = c['dur']
        # At least base_speed (brisker natural pacing); speed up further only
        # when needed to finish before the next original cue starts.
        factor = max(base_speed, raw_dur / window)
        data = c['data']
        if factor > 1.02:
            chain = atempo_chain(factor)
            sped = os.path.join(tts_dir, f'batch_{i:03d}_fit.wav')
            run(['ffmpeg', '-y', '-loglevel', 'error', '-i', c['path'],
                 '-filter:a', chain, '-ar', str(SAMPLE_RATE), '-ac', '1',
                 '-c:a', 'pcm_s16le', sped])
            data = read_pcm16_mono(sped)
        max_samples = int(window * SAMPLE_RATE)
        if len(data) > max_samples:
            data = data[:max(0, max_samples)]
        if factor > base_speed + 0.05:
            fast_count += 1
            log(f'line {i+1}: speed x{factor:.2f} to fit {window:.2f}s slot')
        max_speed_used = max(max_speed_used, factor)
        factors.append(factor)
        start_idx = int(desired * SAMPLE_RATE)
        if start_idx >= total:
            failed.append((float(b['start']), float(b['end'])))
            log(f'line {i+1}: starts after video end - skipped')
            continue
        data = data[:max(0, total - start_idx)]
        if data:
            track[start_idx:start_idx + len(data)] = data
        end = desired + len(data) / float(SAMPLE_RATE)
        placed[i] = {'start': round(desired, 2), 'end': round(end, 2),
                     'speed': round(factor, 3)}

    voice_path = os.path.join(workdir, 'voice_track.wav')
    write_pcm16_mono(voice_path, track)
    avg = (sum(factors) / len(factors)) if factors else 1.0
    log(f'wrote {voice_path} ({duration:.1f}s timeline, {len(batches)-len(failed)}/{len(batches)} lines voiced, '
        f'{len(failed)} kept original sound, fixed timestamps (0.0s drift), '
        f'base speed x{base_speed:.2f}, avg speed x{avg:.2f}, max speed x{max_speed_used:.2f}, '
        f'{fast_count} line(s) compressed to fit)')
    return voice_path, failed, placed


def write_silence(duration, path):
    total = max(1, int(duration * SAMPLE_RATE))
    write_pcm16_mono(path, array.array('h', [0]) * total)


# ----------------------------------------------------------------------------
# Final mux
# ----------------------------------------------------------------------------
def orig_volume_filter(orig_volume, failed_regions):
    ov = max(0.0, min(1.0, float(orig_volume)))
    if not failed_regions:
        return f'volume={ov:.3f}'
    boost = max(0.0, 1.0 - ov)
    cond = '+'.join(f'between(t,{max(0.0, s):.2f},{max(0.0, e):.2f})' for s, e in failed_regions[:80])
    expr = f'{ov:.3f}+{boost:.3f}*min(1,{cond})'
    return f"volume='{expr}':eval=frame"


def final_mux(workdir, source_name, out_mp4, mode, has_audio, burn_ass, voice_wav,
              orig_volume, failed_regions, duration):
    out_abs = os.path.abspath(out_mp4)
    dur = max(0.1, duration)
    use_subtitles = bool(burn_ass) and has_filter('subtitles')
    if burn_ass and not use_subtitles:
        log('this ffmpeg has no subtitles filter - burning skipped (SRT/ASS still saved)')
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    # Make sure every input lives inside workdir so filter paths stay simple.
    input_args = ['-i', source_name]
    use_voice = mode == 'dub' and voice_wav is not None and os.path.isfile(voice_wav)
    silence_name = None
    if use_voice:
        input_args += ['-i', os.path.basename(voice_wav)]
    elif not has_audio:
        silence_name = 'silence.wav'
        write_silence(dur, os.path.join(workdir, silence_name))
        input_args += ['-i', silence_name]

    cmd = ['ffmpeg', '-y', '-loglevel', 'warning', *input_args]
    filter_complex = []
    maps = ['-map', '0:v:0']

    if use_voice:
        if has_audio:
            of = orig_volume_filter(orig_volume, failed_regions)
            filter_complex.append(f'[0:a]{of}[orig]')
            filter_complex.append('[1:a]volume=1.0[voice]')
            filter_complex.append('[orig][voice]amix=inputs=2:duration=first:normalize=0[aout]')
            maps += ['-map', '[aout]']
        else:
            maps += ['-map', '1:a:0']
    else:
        # Subtitles-only mode (or no voice at all): keep original audio.
        if has_audio:
            maps += ['-map', '0:a:0']
        elif silence_name:
            maps += ['-map', '1:a:0']

    if use_subtitles:
        filter_complex.append('[0:v]subtitles=subs.ass[vout]')
        maps = ['-map', '[vout]'] + maps[2:]

    if filter_complex:
        cmd += ['-filter_complex', ';'.join(filter_complex)]
    cmd += maps

    if use_subtitles:
        cmd += ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '22', '-pix_fmt', 'yuv420p']
    else:
        # No burn-in: copy video stream when possible, fall back to re-encode.
        cmd += ['-c:v', 'copy']
    cmd += ['-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', '-shortest', out_abs]

    def execute(c):
        log('ffmpeg ' + ' '.join(c))
        return subprocess.run(c, cwd=workdir).returncode

    rc = execute(cmd)
    if rc != 0 and not use_subtitles and '-c:v' in cmd:
        log('stream copy failed - re-encoding video instead')
        i = cmd.index('-c:v')
        cmd[i:i + 2] = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '22', '-pix_fmt', 'yuv420p']
        rc = execute(cmd)
    if rc != 0:
        raise SystemExit(f'final ffmpeg failed with exit code {rc}')
    log(f'wrote {out_abs} ({os.path.getsize(out_abs)} bytes)')


# ----------------------------------------------------------------------------
# Main pipeline
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--payload', required=True, help='JSON payload with video_url + settings')
    ap.add_argument('--outdir', default='out')
    args = ap.parse_args()

    with open(args.payload, encoding='utf-8') as f:
        payload = json.load(f)

    target_info = lang_info(payload.get('target_language') or 'en')
    mode = (payload.get('mode') or 'dub').lower()
    if mode not in ('dub', 'subtitles'):
        raise SystemExit('mode must be "dub" or "subtitles"')
    source_language = payload.get('source_language') or 'auto'
    original_volume = float(payload.get('original_volume', 0.0))
    burn_subtitles = bool(payload.get('burn_subtitles', False))
    voice_speed = max(0.8, min(2.0, float(payload.get('voice_speed', 1.2))))
    max_minutes = float(payload.get('max_minutes', 45))
    chunk_seconds = float(payload.get('chunk_seconds', 120))
    subtitle_font_size = int(payload.get('subtitle_font_size', 22))
    subtitle_max_chars = int(payload.get('subtitle_max_chars', 42))

    # Multi-voice dubbing: payload.voices maps speaker id -> voice, e.g.
    # {"1": "ur-PK-AsadNeural", "2": "ur-PK-UzmaNeural"}.
    voices_map = normalise_voices(payload.get('voices'))
    if not voices_map:
        legacy = {}
        for key, field in (('1', 'voice_1'), ('2', 'voice_2')):
            if payload.get(field):
                legacy[key] = payload[field]
        if legacy:
            voices_map = normalise_voices(legacy)
    voices_map = resolve_voice_compat(voices_map, target_info)
    detect_speakers = bool(payload.get('detect_speakers')) or len(voices_map) > 1 or '2' in voices_map
    try:
        speaker_count = int(payload.get('speaker_count') or 0)
    except Exception:
        speaker_count = 0
    if speaker_count <= 0 and detect_speakers and len(voices_map) > 1:
        # Two configured voices most likely mean a 2-speaker video.
        speaker_count = len(voices_map)

    env_models = [m.strip() for m in os.environ.get('TRANSLATE_MODELS', '').split(',') if m.strip()]
    if not env_models:
        env_models = [m.strip() for m in os.environ.get('TRANSLATE_MODEL', '').split(',') if m.strip()]
    if payload.get('translate_models'):
        models = [str(m).strip() for m in payload['translate_models'] if str(m).strip()]
    elif payload.get('translate_model'):
        models = [str(payload['translate_model']).strip()]
    elif env_models:
        models = env_models
    else:
        # Free-tier quota is per model: if one is rate-limited (HTTP 429),
        # the next model takes over instead of leaving the chunk untranslated.
        models = [
            'gemini-3.5-flash',
            'gemini-3.5-flash-lite',
            'gemini-3.1-flash-lite',
            'gemini-3-flash-preview',
            'gemini-flash-lite-latest',
            'gemini-3.1-flash-lite-preview',
        ]
    log('translation models: ' + ', '.join(models))

    outdir = os.path.abspath(args.outdir)
    workdir = os.path.join(outdir, '_work')
    os.makedirs(os.path.join(workdir, 'translate'), exist_ok=True)
    os.makedirs(os.path.join(workdir, 'tts'), exist_ok=True)

    video_url = (payload.get('video_url') or payload.get('video') or '').strip()
    if not video_url:
        raise SystemExit('payload.video_url is required')

    # 1. Download source video into workdir.
    ext = os.path.splitext(urllib.parse.urlparse(video_url).path)[1].lower()
    if ext not in ('.mp4', '.mov', '.mkv', '.webm', '.m4v', '.avi'):
        ext = '.mp4'
    source_name = 'source' + ext
    source_path = os.path.join(workdir, source_name)
    if not os.path.isfile(source_path):
        download(video_url, source_path)
    else:
        log('source video already cached')

    info = probe(source_path)
    duration = info['duration']
    if duration <= 0:
        raise SystemExit('could not determine video duration')
    limit = max_minutes * 60.0
    log(f'source: {duration/60:.1f} min, {info["has_video"] and "video" or "no video"}, '
        f'{"audio" if info["has_audio"] else "no audio"}; target={target_info["name"]} '
        f'({target_info["code"]}, rtl={target_info["rtl"]}); mode={mode}')
    if duration > limit:
        raise SystemExit(f'video is longer than the {max_minutes:.0f} minute limit '
                         f'(raise payload.max_minutes if needed)')
    if not info['has_audio']:
        raise SystemExit('source video has no audio track - nothing to translate')
    if not info['has_video']:
        raise SystemExit('source input has no video stream')

    # 2. Extract full audio and split into short pieces.
    full_audio = os.path.join(workdir, 'full_audio.wav')
    if not os.path.isfile(full_audio):
        run(['ffmpeg', '-y', '-loglevel', 'error', '-i', source_name, '-vn',
             '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', 'full_audio.wav'], cwd=workdir)

    n_chunks = max(1, int((duration + chunk_seconds - 0.05) // chunk_seconds))
    chunks = []
    for i in range(n_chunks):
        start = i * chunk_seconds
        dur = min(chunk_seconds, duration - start)
        cpath = os.path.join(workdir, 'translate', f'chunk_{i:03d}.wav')
        if not os.path.isfile(cpath):
            run(['ffmpeg', '-y', '-loglevel', 'error', '-ss', f'{start:.3f}', '-t', f'{dur:.3f}',
                 '-i', 'full_audio.wav', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le',
                 f'translate/chunk_{i:03d}.wav'], cwd=workdir)
        chunks.append({'index': i, 'start': start, 'end': start + dur,
                       'duration': dur, 'path': cpath})
    log(f'{len(chunks)} audio chunk(s) of {chunk_seconds:.0f}s')

    # 3. Transcribe + translate each chunk with Gemini (resume-safe cache).
    #    If payload.transcript_url is given, use that corrected transcript
    #    (edited speakers / translations from the review UI) instead.
    keys = gemini_keys()
    segments = []
    translated_chunks = 0
    untranslated_regions = []
    corrected_url = (payload.get('transcript_url') or '').strip()
    if corrected_url:
        tpath = os.path.join(workdir, 'corrected_transcript.json')
        if not os.path.isfile(tpath):
            download(corrected_url, tpath)
        try:
            tdata = json.load(open(tpath, encoding='utf-8'))
        except Exception as e:
            raise SystemExit(f'could not read transcript_url JSON: {e}')
        raw_segs = tdata.get('segments') if isinstance(tdata, dict) else None
        if not isinstance(raw_segs, list) or not raw_segs:
            raise SystemExit('transcript_url JSON has no segments')
        for it in raw_segs:
            if not isinstance(it, dict):
                continue
            tr = str(it.get('translation') or '').strip()
            if not tr:
                continue
            try:
                st = float(it.get('start'))
                en = float(it.get('end'))
            except Exception:
                continue
            st = max(0.0, min(st, duration - 0.1))
            en = max(st + 0.1, min(en, duration))
            spk = str(it.get('speaker', it.get('speaker_id', '1')) or '1').strip()
            m = re.search(r'\d+', spk)
            spk = m.group(0) if m else '1'
            segments.append({'start': round(st, 3), 'end': round(en, 3),
                             'translation': tr,
                             'source': str(it.get('source') or '').strip(),
                             'speaker': spk})
        segments.sort(key=lambda s: (s['start'], s['end']))
        if not segments:
            raise SystemExit('transcript_url JSON had no usable (start, end, translation) segments')
        translated_chunks = len(chunks)
        log(f'using corrected transcript from transcript_url ({len(segments)} cues) - '
            f'skipping Gemini transcription/translation')
    else:
        model_state = {}
        for ch in chunks:
            segs = translate_chunk(ch, target_info, source_language, models, keys, workdir,
                                   detect_speakers=detect_speakers, speaker_count=speaker_count,
                                   model_state=model_state)
            if segs:
                translated_chunks += 1
                segments.extend(segs)
            else:
                untranslated_regions.append((ch['start'], ch['end']))
        segments.sort(key=lambda s: (s['start'], s['end']))
    if not segments:
        raise SystemExit('No translatable speech found (or Gemini unavailable). '
                         'Check GEMINI_KEY and the video audio.')
    log(f'translated {translated_chunks}/{len(chunks)} chunk(s), {len(segments)} subtitle cues')
    if detect_speakers:
        found = sorted({str(s.get('speaker') or '1') for s in segments})
        log(f'speaker detection on (expected {speaker_count or "auto"}); speakers found: '
            f'{", ".join(found)}; configured voices: {", ".join(sorted(voices_map.keys())) or "none"}')
        if speaker_count >= 2 and len(found) < 2:
            log('WARNING: Gemini put every cue under one speaker even though multiple voices '
                'were configured; the other voice will not be used. Try speaker_count or a '
                'clearer audio clip.')

    # 4. Write subtitle files.
    srt_path = os.path.join(outdir, 'translated.srt')
    ass_path = os.path.join(workdir, 'subs.ass')
    write_srt(segments, srt_path, max_chars=subtitle_max_chars)
    write_ass(segments, ass_path, target_info, font_size=subtitle_font_size,
              max_chars=subtitle_max_chars)

    transcript = {
        'video_url': video_url,
        'target_language': target_info['name'],
        'target_code': target_info['code'],
        'source_language': source_language,
        'mode': mode,
        'duration': duration,
        'detect_speakers': detect_speakers,
        'speaker_count': speaker_count,
        'voices': voices_map,
        'segments': segments,
    }
    with open(os.path.join(outdir, 'translated_transcript.json'), 'w', encoding='utf-8') as f:
        json.dump(transcript, f, ensure_ascii=False, indent=1)

    # 5. Dub (TTS) if requested.
    voice_wav = None
    failed_regions = []
    tts_items = []
    if mode == 'dub' and (payload.get('voice_provider') or 'auto').lower() != 'none':
        gemini_state = {
            'keys': gemini_tts_keys(),
            'models': [m.strip() for m in (payload.get('tts_models') or os.environ.get(
                'TTS_MODELS', 'gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts').split(','))
                if m.strip()],
            'exhausted': False,
        }
        tts_items = []
        for bi, seg in enumerate(segments):
            text = (seg.get('translation') or '').strip()
            if not text:
                continue
            spk = str(seg.get('speaker') or '1')
            v_spec = speaker_voice(voices_map, spk)
            wav_path, provider = synth_batch(text, bi, payload, target_info, workdir,
                                             gemini_state, voice_spec=v_spec)
            tts_items.append({'start': float(seg['start']), 'end': float(seg['end']),
                              'wav': wav_path, 'provider': provider, 'speaker': spk,
                              'cue_index': bi})
        log(f'{len(tts_items)} TTS line(s) (one per subtitle cue, timestamp-locked)')
        voice_wav, failed_regions, placed = build_voice_track(
            tts_items, duration, workdir, base_speed=voice_speed)
        voiced = len([x for x in tts_items if x['wav']])
        log(f'voice track: {voiced}/{len(tts_items)} lines voiced, '
            f'{len(failed_regions)} kept original sound')
        # Parts of the video whose audio could not be translated keep the
        # original sound at full volume (not ducked under the new voice).
        failed_regions = list(failed_regions) + list(untranslated_regions)
        transcript['sync_mode'] = 'cue_timestamps'
        transcript['voice_speed'] = voice_speed
        transcript['tts_batches'] = [
            {'start': x['start'], 'end': x['end'], 'speaker': x.get('speaker'),
             'provider': x.get('provider'), 'voiced': bool(x.get('wav')),
             'placed_start': placed[i].get('start'), 'placed_end': placed[i].get('end'),
             'speed': placed[i].get('speed')}
            for i, x in enumerate(tts_items)
        ]
        with open(os.path.join(outdir, 'translated_transcript.json'), 'w', encoding='utf-8') as f:
            json.dump(transcript, f, ensure_ascii=False, indent=1)

    # 6. Final mux + burn subtitles.
    out_mp4 = os.path.join(outdir, 'translated.mp4')
    final_mux(workdir, source_name, out_mp4, mode, info['has_audio'], burn_subtitles,
              voice_wav, original_volume, failed_regions, duration)

    log('done: ' + os.path.basename(out_mp4) + ', translated.srt, translated_transcript.json')


if __name__ == '__main__':
    main()
