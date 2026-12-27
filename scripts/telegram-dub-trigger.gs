/**
 * Reliable 5-minute trigger for the Telegram dub bot (@Alphpost_bot).
 *
 * GitHub's own `schedule:` cron has not been firing for this repo, so this
 * Apps Script function dispatches .github/workflows/telegram-bot.yml directly.
 * The workflow then polls Telegram and dispatches Translate video as usual.
 *
 * SETUP (one time, in the existing AlphaPost Apps Script project):
 *   1. Paste this file at the bottom of Code.gs (or add it as a new .gs file).
 *   2. Make sure Script Properties contain:
 *        GITHUB_REPO  = armaan83/alphapost-clone
 *        GITHUB_TOKEN = GitHub token with Actions: write (already used by triggerRender)
 *   3. Run setupTelegramDubTrigger() once from the editor.
 *      If Apps Script asks for authorization, allow it.
 *      If trigger creation is blocked by scopes, add the trigger manually:
 *      Triggers -> Add Trigger -> telegramDubTick -> Time-driven ->
 *      Minutes timer -> Every 5 minutes -> Save.
 */

function telegramDubTick() {
  var props = PropertiesService.getScriptProperties();
  var repo = props.getProperty('GITHUB_REPO') || 'armaan83/alphapost-clone';
  var token = props.getProperty('GITHUB_TOKEN');
  if (!token) {
    console.log('telegramDubTick: missing GITHUB_TOKEN in Script Properties');
    return 0;
  }
  var url = 'https://api.github.com/repos/' + repo
    + '/actions/workflows/telegram-bot.yml/dispatches';
  var res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: 'Bearer ' + token,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'AlphaPostDubTrigger'
    },
    payload: JSON.stringify({ ref: 'main', inputs: { loop_seconds: '210' } }),
    muteHttpExceptions: true
  });
  var code = res.getResponseCode();
  if (code === 204) {
    console.log('telegramDubTick: dispatched telegram-bot.yml');
  } else {
    console.log('telegramDubTick: dispatch failed HTTP ' + code + ' '
      + String(res.getContentText()).slice(0, 200));
  }
  return code;
}

function setupTelegramDubTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'telegramDubTick') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('telegramDubTick').timeBased().everyMinutes(5).create();
  console.log('telegramDubTick trigger created: every 5 minutes');
}

function removeTelegramDubTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'telegramDubTick') ScriptApp.deleteTrigger(t);
  });
  console.log('telegramDubTick trigger removed');
}
