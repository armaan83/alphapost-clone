/**
 * GitHub Actions trigger — paste this at the END of your Apps Script Code.gs.
 *
 * Script Properties required (in addition to the pipeline's keys):
 *   GITHUB_REPO   = "owner/repo-name"  (repo that contains render-video.yml)
 *   GITHUB_TOKEN  = fine-grained PAT with Actions: write + Contents: write
 * Optional:
 *   GITHUB_WORKFLOW = "render-video.yml" (default)
 *   GITHUB_REF      = "main" (default)
 *
 * The storyboard payload is written to Drive and shared "anyone with the link"
 * so the GitHub runner can fetch it. It contains no secrets.
 */
function triggerRender(script, clips, voice, tag, log) {
  const repo = PROPS.getProperty('GITHUB_REPO');
  const token = PROPS.getProperty('GITHUB_TOKEN');
  if (!repo || !token) return null;

  try {
    const payload = {
      title: script.title,
      tag: tag,
      narration: voice.text || '',
      // Reuse the narration MP3 already generated in Drive (no Kokoro install needed).
      audio_url: voice.driveUrl || null,
      kokoro_voice: 'af_heart',
      style: PROPS.getProperty('VIDEO_STYLE') || 'documentary',
      scene_duration: Number(PROPS.getProperty('SCENE_SECONDS') || 8),
      scenes: clips.map(c => ({
        url: c.url,
        seconds: c.seconds,
        overlay_text: c.overlay_text,
        video_prompt: c.prompt
      }))
    };
    const file = DriveApp.createFile(
      Utilities.newBlob(JSON.stringify(payload), 'application/json', tag + '_payload.json')
    );
    file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
    const payloadUrl = 'https://drive.google.com/uc?export=download&id=' + file.getId();

    const workflow = PROPS.getProperty('GITHUB_WORKFLOW') || 'render-video.yml';
    const ref = PROPS.getProperty('GITHUB_REF') || 'main';
    const url = 'https://api.github.com/repos/' + repo + '/actions/workflows/'
      + encodeURIComponent(workflow) + '/dispatches';
    const body = JSON.stringify({
      ref: ref,
      inputs: { payload_url: payloadUrl, tag: tag, title: String(script.title).slice(0, 100) }
    });
    const r = UrlFetchApp.fetch(url, {
      method: 'post', contentType: 'application/json', payload: body,
      headers: {
        Authorization: 'Bearer ' + token,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'AlphaPostClone'
      },
      muteHttpExceptions: true
    });
    if (r.getResponseCode() !== 204) {
      log.push('   GitHub dispatch failed: HTTP ' + r.getResponseCode() + ' ' + String(r.getContentText()).slice(0, 160));
      return null;
    }
    return 'https://github.com/' + repo + '/actions';
  } catch (e) {
    log.push('   GitHub dispatch error: ' + e.message);
    return null;
  }
}
