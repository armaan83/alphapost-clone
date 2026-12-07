# GitHub Actions renderer (no VPS, no local device)

Turns an Apps Script storyboard payload into finished **16:9 + 9:16 MP4s** on
GitHub's free runners, then publishes them to a GitHub Release and notifies
Telegram. ffmpeg is preinstalled on `ubuntu-latest`; Kokoro TTS is used only if
the payload has no ready-made narration audio.

## Files

- `.github/workflows/render-video.yml` — the workflow (copy to your repo root)
- `render.py` — payload → assets → TTS → ffmpeg → final MP4s + SRT
- `requirements.txt` — base deps
- `requirements-kokoro.txt` — extra deps only for in-cloud Kokoro TTS
- `appsscript-trigger.gs` — the Apps Script function (already appended to
  `../scripts/Code.gs`; kept here as a standalone reference)

## Setup

1. Create a **private** GitHub repo and push this `renderer/` folder contents to
   its root (so the workflow lives at `.github/workflows/render-video.yml`).
   Private is recommended because it lets you hold secrets safely.
2. In repo **Settings → Secrets and variables → Actions**, add:
   - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (optional, for the completion notice)
   - No Agnes key is needed here — Agnes runs in Apps Script.
3. In Apps Script **Script Properties**, add:
   - `GITHUB_REPO` = `your-user/your-render-repo`
   - `GITHUB_TOKEN` = a fine-grained PAT for that repo with **Actions: write**
     and **Contents: write** permissions (the default `GITHUB_TOKEN` cannot be
     used from Apps Script).
   - Optional: `GITHUB_WORKFLOW` (default `render-video.yml`), `GITHUB_REF`
     (default `main`).
4. That's it. Every successful Apps Script run now queues a render.

## How it works

1. Apps Script generates the storyboard + several real Agnes video clips + narration MP3, writes a JSON
   payload to Drive, shares it "anyone with the link", and calls GitHub's
   `workflow_dispatch` API with the payload URL.
2. The runner downloads the payload, assets and (if needed) Kokoro model, then
   builds uniform 6-second clips, concatenates them, burns subtitles and
   encodes `final_16x9.mp4` and `final_9x16.mp4`.
3. `softprops/action-gh-release` publishes both MP4s + `subs.srt` to a Release
   tagged `video-<tag>`.
4. Telegram gets the Release link.

## Cost / limits

- GitHub Actions free tier: unlimited minutes for public repos, 2,000 min/month
  for private repos. One short render takes a few minutes.
- Release assets: up to 2 GB per file — fine for shorts.
- Runner disk is ephemeral; persistent output lives in the Release (or copy it
  to Drive/YouTube if you prefer).

## Optional: upload straight to YouTube

Add a step before the Release step using an OAuth refresh token stored as a
GitHub Secret, for example `youtubeuploader` with `client_secrets.json` +
`request.token` secrets, or a small `google-api-python-client` script. This
scaffold deliberately stops at a Release so no Google credentials are needed
in the runner.

## Kaggle instead?

Kaggle notebooks also offer free CPU/GPU hours, but they have no clean on-demand
trigger, outputs need login to download, and sessions expire. GitHub Actions is
the better fit here. Kaggle is only worth considering if you add GPU-heavy work
(video upscaling, etc.) later.
