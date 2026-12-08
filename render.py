#!/usr/bin/env python3
"""Storyboard video renderer for GitHub Actions.

Two modes:
  * If payload scenes already have "url", those real Agnes clips are used.
  * Otherwise (normal mode) each scene's "video_prompt" is generated through
    the Agnes video API here, with a strict 61-second gap between creation
    requests and patient retries while the free shared queue is busy.

No Ken Burns / zoom effects. ffmpeg only normalises, concatenates, adds
narration and burns subtitles. Output: final_16x9.mp4, final_9x16.mp4, subs.srt.

Env: AGNES_KEY (required when generating), AGNES_VIDEO_MODEL (optional),
     AGNES_BASE (optional), VIDEO_GEN_TIMEOUT_SECONDS (optional, default 1500).
"""
import argparse
import json
import os
import re
import subprocess
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request

FPS = 24
SAMPLE_RATE = 24000
AGNES_BASE = os.environ.get('AGNES_BASE', 'https://apihub.agnes-ai.com')
VIDEO_MODEL = os.environ.get('AGNES_VIDEO_MODEL', 'agnes-video-2.5-flash')
REQUEST_GAP = 61.0
GEN_TIMEOUT = float(os.environ.get('VIDEO_GEN_TIMEOUT_SECONDS', '1500'))
_last_submit = None


def log(msg):
    print(f'[render] {msg}', flush=True)


def download(url, path):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (AlphaPostRenderer)'})
    with urllib.request.urlopen(req, timeout=300) as resp, open(path, 'wb') as f:
        f.write(resp.read())
    log(f'downloaded {os.path.basename(path)} ({os.path.getsize(path)} bytes)')


def run(cmd):
    log(' '.join(cmd))
    subprocess.run(cmd, check=True)


def wait_slot():
    global _last_submit
    if _last_submit is not None:
        wait = REQUEST_GAP - (time.monotonic() - _last_submit)
        if wait > 0:
            log(f'waiting {wait:.0f}s before next video creation (1 req/min limit)')
            time.sleep(wait)


def api_json(url, payload=None, method='GET'):
    headers = {'User-Agent': 'AlphaPostRenderer'}
    key = os.environ.get('AGNES_KEY', '')
    if key:
        headers['Authorization'] = 'Bearer ' + key
    data = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read().decode()), r.status
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode()), e.code
        except Exception:
            return {}, e.code


def extract_id(body):
    if not isinstance(body, dict):
        return None
    for path in (('data', 'id'), ('id',), ('video_id',), ('task_id',), ('data', 'task_id')):
        cur = body
        for p in path:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if cur:
            return str(cur)
    return None


def poll_video(video_id, deadline):
    while time.monotonic() < deadline:
        body, code = api_json(f'{AGNES_BASE}/agnesapi?video_id={urllib.parse.quote(video_id)}')
        if code == 200:
            status = str(body.get('status', '')).lower()
            if status == 'completed':
                url = (body.get('metadata') or {}).get('url') or body.get('video_url') or body.get('url')
                if url:
                    return url
                return None
            if status in ('failed', 'error'):
                log(f'video {video_id} failed')
                return None
        time.sleep(6)
    log(f'timed out polling video {video_id}')
    return None


def generate_video(prompt, deadline):
    """Create one real Agnes clip, retrying on the shared-queue limit."""
    global _last_submit
    key = os.environ.get('AGNES_KEY', '')
    if not key:
        raise SystemExit('AGNES_KEY secret is required for video generation')
    attempts = 0
    while time.monotonic() < deadline:
        attempts += 1
        wait_slot()
        _last_submit = time.monotonic()
        body, code = api_json(
            f'{AGNES_BASE}/v1/videos',
            {'model': VIDEO_MODEL, 'prompt': prompt, 'mode': 'text'},
            method='POST',
        )
        video_id = extract_id(body)
        if code == 200 and video_id:
            log(f'scene submitted (id {video_id}, attempt {attempts})')
            url = poll_video(video_id, deadline)
            if url:
                return url
            continue
        busy = body.get('code') in ('video_queue_full', 'insufficient_user_quota') or code in (429, 503)
        if busy:
            log(f'queue busy (HTTP {code}) - will retry after {REQUEST_GAP:.0f}s')
            continue
        log(f'submit error HTTP {code}: {str(body)[:200]}')
        return None
    log('video generation deadline reached')
    return None


def srt_time(t):
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60); ms = int((t % 1) * 1000)
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def write_srt(narration, total, path):
    sentences = [s.strip() for s in narration.replace('\n', ' ').split('.') if s.strip()]
    if not sentences:
        sentences = [narration.strip() or ' ']
    per = max(2.0, total / len(sentences))
    blocks = []
    for i, s in enumerate(sentences):
        blocks.append(f'{i+1}\n{srt_time(i*per)} --> {srt_time(min(total,(i+1)*per))}\n{s}\n')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('\n'.join(blocks))
    log(f'wrote {path} ({len(sentences)} cues)')


def esc_filter(text):
    return re.sub(r"([\\':%])", r'\\\1', str(text))


def normalise_clip(src, seconds, target, overlay, out_path):
    w, h = target.split('x')
    filters = [
        f'scale={w}:{h}:force_original_aspect_ratio=increase',
        f'crop={w}:{h},setsar=1,fps={FPS}',
        'fade=t=in:st=0:d=0.5',
        f'fade=t=out:st={max(0.1, (seconds or 1)-0.5)}:d=0.5',
    ]
    if overlay:
        font = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
        filters.append(
            f"drawtext=fontfile={font}:text='{esc_filter(overlay)}':fontcolor=white:fontsize=42:"
            'x=(w-text_w)/2:y=h-140:box=1:boxcolor=black@0.45:boxborderw=12'
        )
    run([
        'ffmpeg', '-y', '-stream_loop', '-1', '-i', src,
        '-vf', ','.join(filters), '-an',
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p',
        out_path,
    ])


def concat(clips, out_path):
    list_path = out_path + '.list.txt'
    with open(list_path, 'w', encoding='utf-8') as f:
        for c in clips:
            f.write(f"file '{os.path.basename(c)}'\n")
    run(['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', list_path, '-c', 'copy', out_path])


def make_narration(payload, workdir):
    out = os.path.join(workdir, 'narration.wav')
    if payload.get('audio_url'):
        mp3 = os.path.join(workdir, 'narration.mp3')
        download(payload['audio_url'], mp3)
        run(['ffmpeg', '-y', '-i', mp3, '-ar', str(SAMPLE_RATE), '-ac', '1', out])
        return out
    log('no audio_url - synthesizing with Kokoro TTS')
    try:
        import numpy as np
        import soundfile as sf
        from kokoro import KPipeline
    except ImportError as exc:
        raise SystemExit('Install requirements-kokoro.txt or supply audio_url') from exc
    pipeline = KPipeline(lang_code='a')
    voice = payload.get('kokoro_voice') or 'af_heart'
    pieces = []
    for chunk in textwrap.wrap(payload.get('narration', ''), 180) or [' ']:
        for item in pipeline(chunk, voice=voice, speed=1.0):
            audio = item[2] if isinstance(item, (tuple, list)) else item
            if hasattr(audio, 'detach'):
                audio = audio.detach().cpu().numpy()
            elif hasattr(audio, 'numpy'):
                audio = audio.numpy()
            pieces.append(np.asarray(audio, dtype=np.float32))
    if not pieces:
        raise SystemExit('Kokoro produced no audio')
    sf.write(out, np.concatenate(pieces), SAMPLE_RATE)
    return out


def encode(clips_only, narration, srt, out_path):
    run([
        'ffmpeg', '-y', '-i', clips_only, '-i', narration,
        '-vf', f'subtitles={srt}',
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-shortest', out_path,
    ])
    log(f'wrote {out_path} ({os.path.getsize(out_path)} bytes)')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--payload', required=True)
    ap.add_argument('--outdir', default='out')
    args = ap.parse_args()

    with open(args.payload, encoding='utf-8') as f:
        payload = json.load(f)

    default_seconds = float(payload.get('scene_duration') or 8)
    os.makedirs(args.outdir, exist_ok=True)
    work = os.path.join(args.outdir, '_work')
    os.makedirs(work, exist_ok=True)

    scenes = payload.get('scenes') or payload.get('assets') or []
    log(f"style={payload.get('style','documentary')} scenes={len(scenes)}")
    deadline = time.monotonic() + GEN_TIMEOUT

    wide, tall = [], []
    total = 0
    for i, scene in enumerate(scenes):
        url = scene.get('url')
        if not url:
            prompt = scene.get('video_prompt') or scene.get('prompt')
            if not prompt:
                log(f'scene {i+1} has no prompt - skipped')
                continue
            log(f'generating real video for scene {i+1}: {prompt[:80]}...')
            url = generate_video(prompt, deadline)
            if not url:
                log(f'scene {i+1} could not be generated')
                continue
        src = os.path.join(work, f'scene_{i}.mp4')
        download(url, src)
        seconds = min(10, float(scene.get('seconds') or default_seconds))
        total += seconds
        overlay = scene.get('overlay_text') or ''
        normalise_clip(src, seconds, '1280x720', overlay, os.path.join(work, f'wide_{i}.mp4'))
        normalise_clip(src, seconds, '720x1280', overlay, os.path.join(work, f'tall_{i}.mp4'))
        wide.append(os.path.join(work, f'wide_{i}.mp4'))
        tall.append(os.path.join(work, f'tall_{i}.mp4'))

    if not wide:
        raise SystemExit('No video scenes were generated')

    concat(wide, os.path.join(work, 'wide_all.mp4'))
    concat(tall, os.path.join(work, 'tall_all.mp4'))

    narration = make_narration(payload, work)
    srt = os.path.join(work, 'subs.srt')
    write_srt(payload.get('narration', ''), total, srt)

    encode(os.path.join(work, 'wide_all.mp4'), narration, srt, os.path.join(args.outdir, 'final_16x9.mp4'))
    encode(os.path.join(work, 'tall_all.mp4'), narration, srt, os.path.join(args.outdir, 'final_9x16.mp4'))
    with open(srt, encoding='utf-8') as src, open(os.path.join(args.outdir, 'subs.srt'), 'w', encoding='utf-8') as dst:
        dst.write(src.read())
    log('done')


if __name__ == '__main__':
    main()
