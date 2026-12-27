#!/usr/bin/env python3
"""Behavioural test: Settings > System > "Roll Back ASR Version" works on Docker
(container-updater) nodes and never fails silently. Runs the real PHP and JS
from every compat settings-controller.php."""
import glob, json, os, re, subprocess, sys, tempfile, textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = sorted(glob.glob(os.path.join(ROOT, "compat/allscan-v*/asr-settings/settings-controller.php")))
if not FILES:
    raise SystemExit("no settings-controller.php found")


class CheckFailed(Exception):
    pass


def check(cond, info=""):
    if not cond:
        raise CheckFailed(str(info))


def php_function(src, name):
    start = src.index("function " + name + "(")
    depth, i = 0, src.index("{", start)
    for j in range(i, len(src)):
        depth += (src[j] == "{") - (src[j] == "}")
        if depth == 0:
            return src[start:j + 1]
    raise SystemExit("unterminated " + name)


def run_php(src, helper_path, env_mode):
    fn = php_function(src, "asrSettingsContainerRollbackOffer").replace("/usr/local/sbin/allscan-reimagined-updater", helper_path)
    clean = php_function(src, "asrSettingsCleanText")
    mode = php_function(src, "asrSettingsContainerUpdateMode")
    code = "<?php\n" + clean + "\n" + mode + "\n" + fn + "\n" + (
        "$e=''; $o=asrSettingsContainerRollbackOffer($e);"
        "echo json_encode(['mode'=>asrSettingsContainerUpdateMode(),'offer'=>$o,'error'=>$e]);")
    env = dict(os.environ, ASR_UPDATE_MODE=env_mode)
    out = subprocess.run(["php", "-r", code[5:]], capture_output=True, text=True, env=env)
    check(out.returncode == 0, out.stderr)
    return json.loads(out.stdout)


def fake_helper(tmp, name, payload, code=0):
    p = os.path.join(tmp, name)
    open(p, "w").write("#!/bin/sh\ncat <<'EOF2'\n" + json.dumps(payload) + "\nEOF2\nexit %d\n" % code)
    os.chmod(p, 0o700)
    return p


def sudo_shim(tmp):
    d = os.path.join(tmp, "bin"); os.makedirs(d, exist_ok=True)
    s = os.path.join(d, "sudo")
    open(s, "w").write('#!/bin/sh\nshift\nexec "$@"\n'); os.chmod(s, 0o700)
    return d


JS_HARNESS = r"""
const vm = require('vm'), fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const m = src.match(/function selectedRollbackOption\(\)[\s\S]*?function containerRollbackFailed[\s\S]*?\n\tif\(rollbackSelect\)\n/);
if (!m) { console.log(JSON.stringify({error: 'rollback JS not found'})); process.exit(0); }
const calls = [], progress = [];
let mode = 'running', pollCount = 0;
const mk = () => ({ disabled: false, hidden: true, textContent: '', value: '', focus() {}, setAttribute() {}, getAttribute(k) { return this.attrs && this.attrs[k] }, });
const option = Object.assign(mk(), { value: 'container', attrs: { 'data-version': '1.0.0-rc.1' }, textContent: '1.0.0-rc.1' });
const select = Object.assign(mk(), { selectedIndex: 1, options: [mk(), option] });
const ctx = {
  rollbackContainerMode: true, rollbackSelect: select, rollbackReview: mk(), rollbackDialog: mk(), rollbackTargetVersion: mk(),
  rollbackCancel: mk(), rollbackConfirm: mk(), rollbackProgress: mk(), rollbackProgressTitle: mk(), rollbackProgressMessage: mk(),
  rollbackCompleteDialog: mk(), rollbackCompleteOk: mk(), rollbackCompletedVersion: mk(),
  rollbackForm: mk(), rollbackId: mk(), rollbackConfirmation: mk(),
  rollbackFocusReturn: null, pendingRollbackId: '', rollbackQueuedVersion: '', rollbackInProgress: false, asrBase: '/asr',
  document: { body: { classList: { add() {}, remove() {} } }, activeElement: null },
  window: { setTimeout(fn) { setImmediate(fn); }, location: { assign() {} } }, console,
  fetch(url, opts) {
    calls.push({ url, method: (opts && opts.method) || 'GET', hdr: opts && opts.headers });
    if (String(url).includes('update-job-status') && mode !== 'running') {
      pollCount++;
      const body = mode === 'failed' ? { ok: false, state: 'failed', jobId: '20261227-120000-abcd1234' } : { ok: false, error: 'Updates are unavailable' };
      return Promise.resolve({ ok: mode === 'failed', status: mode === 'failed' ? 200 : 503, json: () => Promise.resolve(body) });
    }
    const body = String(url).includes('update-rollback') ? { ok: true, jobId: '20261227-120000-abcd1234', state: 'queued' } : { ok: true, state: 'running' };
    return Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
  },
};
vm.createContext(ctx);
vm.runInContext(m[0].replace(/\n\tif\(rollbackSelect\)\n$/, '\n') + '\nthis.__t = { selectedRollbackOption, openRollbackDialog, startContainerRollback, updateRollbackButton }; this.pollContainerRollback = pollContainerRollback;', ctx);
const t = ctx.__t;
const out = {};
t.updateRollbackButton(); out.buttonEnabled = ctx.rollbackReview.disabled === false;
t.openRollbackDialog(); out.dialogOpened = ctx.rollbackDialog.hidden === false && ctx.pendingRollbackId === 'container' && ctx.rollbackTargetVersion.textContent === '1.0.0-rc.1';
t.startContainerRollback();
setTimeout(() => {
  out.posted = calls.some(c => c.method === 'POST' && String(c.url).includes('action=update-rollback') && c.hdr && c.hdr['X-ASR-Requested-With'] === 'asr-update-control');
  out.progressShown = ctx.rollbackProgress.hidden === false && /IN PROGRESS/.test(ctx.rollbackProgressTitle.textContent);
  out.polled = calls.some(c => String(c.url).includes('update-job-status') && String(c.url).includes('20261227-120000-abcd1234'));
  // error answers must end in "could not be confirmed" (bounded), a real failed state in "failed"
  mode = 'failed';
  setTimeout(() => {
  mode = 'error'; pollCount = 0; ctx.rollbackProgressTitle.textContent = '';
  ctx.pollContainerRollback('20261227-120000-abcd1234');
  setTimeout(() => {
    out.errorEnds = /COULD NOT BE CONFIRMED/.test(ctx.rollbackProgressTitle.textContent) && pollCount === 450;
    mode = 'failed'; ctx.rollbackProgressTitle.textContent = '';
    ctx.pollContainerRollback('20261227-120000-abcd1234');
    setTimeout(() => { out.realFailed = /ROLLBACK FAILED/.test(ctx.rollbackProgressTitle.textContent); console.log(JSON.stringify(out)); }, 100);
  }, 400);
  }, 100);
}, 50);
"""


def main():
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        shim = sudo_shim(tmp)
        os.environ["PATH"] = shim + os.pathsep + os.environ["PATH"]
        ok_h2 = fake_helper(tmp, "updater-ok", {"ok": True, "updateMode": "container", "rollback": {"available": True, "toVersion": "1.0.0-rc.1", "fromVersion": "1.0.0-rc.1.1"}})
        no_h = fake_helper(tmp, "updater-no", {"ok": True, "rollback": {"available": False, "reason": "There is no earlier update to go back to."}})
        js = os.path.join(tmp, "harness.js"); open(js, "w").write(JS_HARNESS)
        for f in FILES:
            rel = os.path.relpath(f, ROOT)
            src = open(f).read()
            try:
                r = run_php(src, ok_h2, "container")
                check(r["mode"] is True and r["offer"] == {"label": "1.0.0-rc.1"} and r["error"] == "", r)
                r = run_php(src, no_h, "container")
                check(r["offer"] is None and "no earlier update" in r["error"], r)
                r = run_php(src, os.path.join(tmp, "missing"), "container")
                check(r["offer"] is None and "Going back is not available" in r["error"], r)
                check(run_php(src, ok_h2, "")["mode"] is False)
                check("timeout 10 sudo -n" in php_function(src, "asrSettingsContainerRollbackOffer"))
                check(re.search(r"if\(!\$modernSettings \|\| \$modernSettingsSection === 'system'\)\s*\$rollbackContainerOffer = asrSettingsContainerRollbackOffer", src))
                # native path stays on the native helper
                check("asrSettingsRollbackCandidates($currentAsrVersion, $rollbackListError)" in src)
                out = subprocess.run(["node", js, f], capture_output=True, text=True)
                res = json.loads(out.stdout or "{}")
                check(res.get("buttonEnabled") and res.get("dialogOpened") and res.get("posted") and res.get("progressShown") and res.get("polled") and res.get("errorEnds") and res.get("realFailed"), (res, out.stderr[-300:]))
            except CheckFailed as exc:
                bad.append(f"{rel}: {type(exc).__name__}: {str(exc)[:300]}")
    if bad:
        print("\n".join(bad)); sys.exit(1)
    print(f"container rollback self-test passed for {len(FILES)} settings controllers")


main()
