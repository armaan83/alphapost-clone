name: Render storyboard video

on:
  workflow_dispatch:
    inputs:
      payload_url:
        description: 'Public URL of the JSON payload written by Apps Script (Drive "uc?export=download" link)'
        required: true
        type: string
      tag:
        description: 'Run tag used as the release tag (e.g. 2026-12-08)'
        required: true
        type: string
      title:
        description: 'Video title'
        required: true
        type: string

permissions:
  contents: write

concurrency:
  group: render-${{ inputs.tag }}
  cancel-in-progress: false

jobs:
  render:
    runs-on: ubuntu-latest
    timeout-minutes: 45
    env:
      # Agnes key stays in GitHub Secrets; the renderer creates the scene videos
      # here (61s apart) so it can wait out the free shared queue for up to 25 min.
      AGNES_KEY: ${{ secrets.AGNES_KEY }}
      TG_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
      TG_CHAT: ${{ secrets.TELEGRAM_CHAT_ID }}

    steps:
      - uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.11'

      - name: Cache Kokoro model weights
        uses: actions/cache@v4
        with:
          path: ~/.cache/huggingface
          key: kokoro-${{ runner.os }}-v1

      - name: Download payload from Drive
        run: |
          curl -sSL "${{ inputs.payload_url }}" -o payload.json
          python -c "import json; d=json.load(open('payload.json')); print('scenes:', len(d.get('scenes', d.get('assets', []))))"

      - name: Install Python deps
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt
          # Kokoro is only needed when the payload has no ready-made narration MP3.
          if ! python -c "import json,sys; sys.exit(0 if json.load(open('payload.json')).get('audio_url') else 1)"; then
            pip install -r requirements-kokoro.txt
          fi

      - name: Verify ffmpeg (preinstalled on ubuntu-latest)
        run: ffmpeg -version | head -1

      - name: Render narration + MP4s
        run: python render.py --payload payload.json --outdir out

      - name: Upload finished videos to a GitHub Release
        uses: softprops/action-gh-release@v2
        with:
          tag_name: video-${{ inputs.tag }}
          name: ${{ inputs.title }}
          body: |
            Storyboard render produced by Apps Script + Agnes + Kokoro + ffmpeg.
            Payload tag: ${{ inputs.tag }}
          files: |
            out/final_16x9.mp4
            out/final_9x16.mp4
            out/subs.srt
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}

      - name: Notify Telegram
        if: env.TG_TOKEN != '' && env.TG_CHAT != ''
        env:
          TITLE: ${{ inputs.title }}
          RELEASE_URL: https://github.com/${{ github.repository }}/releases/tag/video-${{ inputs.tag }}
        run: |
          curl -sS -X POST "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
            -H 'Content-Type: application/json' \
            -d "$(python -c 'import json,os; print(json.dumps({"chat_id":os.environ["TG_CHAT"],"text":"✅ Rendered: "+os.environ["TITLE"]+"\\n"+os.environ["RELEASE_URL"],"disable_web_page_preview":True}))')"
