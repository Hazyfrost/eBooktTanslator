"""Track A: browser runtime smoke test (skips if Chrome is unavailable).

Node is not installed on this machine, so `node --check` cannot catch front-end
syntax/runtime errors. This suite loads the real page in headless Chrome,
captures uncaught errors, switches through the four top-level views, and
checks that the key panels actually rendered.

    .venv/Scripts/python.exe scripts/verify_ui_runtime.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "app" / "static" / "_runtime_probe.html"
CHROME_CANDIDATES = [
    os.getenv("ET_CHROME_PATH", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

PROBE_HTML = """<!DOCTYPE html><html><head><meta charset='utf-8'>
<style>html,body{margin:0}</style></head><body>
<iframe id='f' src='/' style='width:100vw;height:100vh;border:0'></iframe>
<script>
const f=document.getElementById('f');
f.addEventListener('load', async () => {
  const w=f.contentWindow, d=f.contentDocument;
  const errors=[];
  w.addEventListener('error', e => errors.push(String(e.message||e)));
  w.addEventListener('unhandledrejection', e => errors.push('rejection: '+String(e.reason)));
  const out={errors, views:{}};
  try {
    const tabs=['work','templates','web','connect'];
    for (const name of tabs) {
      w.showView(name);
      await new Promise(r=>setTimeout(r,250));
      const view=d.getElementById('view'+name.charAt(0).toUpperCase()+name.slice(1));
      out.views[name]=!!(view && !view.hidden);
    }
    out.tabs=d.querySelectorAll('.tab').length;
    out.firstTab=(d.querySelector('.tab')||{dataset:{}}).dataset.tab||'';
    out.projects=!!d.getElementById('projects');
    out.hasTips=!!w.ETTips;
    const top=d.querySelector('.top');
    out.headerTop=top?Math.round(top.getBoundingClientRect().top):-1;
    out.bodyOverflow=w.getComputedStyle(d.body).overflow;
    out.winControls=!!d.getElementById('winControls');
    out.inApp=!!w.chrome && !!w.chrome.webview;
  } catch(e) { out.fatal=String(e); }
  const pre=document.createElement('pre'); pre.id='probeResult';
  pre.textContent=JSON.stringify(out); document.body.appendChild(pre);
});
</script></body></html>"""


def find_chrome() -> str:
    for path in CHROME_CANDIDATES:
        if path and Path(path).is_file():
            return path
    found = shutil.which("chrome") or shutil.which("msedge")
    return found or ""


def main() -> int:
    chrome = find_chrome()
    if not chrome:
        print("SKIP  Chrome/Edge not found; browser runtime check skipped")
        return 0
    PROBE.write_text(PROBE_HTML, encoding="utf-8")
    work = ROOT / "data" / f"ui-runtime-{os.getpid()}"
    work.mkdir(parents=True, exist_ok=True)
    dom = work / "dom.html"
    profile = work / "profile"
    args = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
            "--disable-dev-shm-usage", "--no-first-run",
            f"--user-data-dir={profile}", "--window-size=1366,900",
            "--virtual-time-budget=12000", "--dump-dom",
            "http://127.0.0.1:8765/static/_runtime_probe.html"]
    err = work / "chrome.err"
    with dom.open("w", encoding="utf-8") as out, err.open("w", encoding="utf-8") as errh:
        proc = subprocess.run(args, stdout=out, stderr=errh, timeout=60)
    raw = dom.read_text(encoding="utf-8", errors="replace")
    chrome_err = err.read_text(encoding="utf-8", errors="replace")
    failures: list[str] = []
    index = raw.find('id="probeResult"')
    if index < 0:
        print("FAIL  页面没有返回探针结果")
        print("  chrome:", chrome)
        print("  returncode:", proc.returncode, "dom bytes:", len(raw))
        print("  stderr:", (chrome_err or "")[-500:])
        return 1
    text = raw[index:index + 1600]
    text = text.split(">", 1)[1].split("</pre>", 1)[0] if ">" in text else ""
    text = (text.replace("&quot;", '"').replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">"))
    try:
        data = json.loads(text)
    except ValueError:
        print("FAIL  无法解析探针 JSON：", text[:200])
        return 1

    def check(ok: bool, label: str) -> None:
        print(("PASS  " if ok else "FAIL  ") + label)
        if not ok:
            failures.append(label)

    check(not data.get("fatal"), f"页面初始化无致命错误（{data.get('fatal', '')[:100]}）")
    check(not data.get("errors"), f"无未捕获 JS 错误（{data.get('errors')}）")
    for name, ok in (data.get("views") or {}).items():
        check(bool(ok), f"视图 {name} 可以显示")
    check(int(data.get("tabs") or 0) == 6, f"书稿页签数量为 {data.get('tabs')}")
    check(data.get("firstTab") == "source", "首个书稿页签为「原文」")
    check(bool(data.get("projects")), "项目列表容器存在")
    check(bool(data.get("hasTips")), "提示系统 ETTips 已加载")
    check(data.get("headerTop") == 0, "顶部标题与导航固定在页面顶部")
    check("hidden" in str(data.get("bodyOverflow")), "页面本身不滚动，滚动条只出现在内容区")
    check(bool(data.get("winControls")), "页面包含窗口最小化/最大化/关闭按钮（仅原生窗口显示）")

    PROBE.unlink(missing_ok=True)
    shutil.rmtree(work, ignore_errors=True)
    print("result:", json.dumps({"ok": not failures, "failures": failures},
                                ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
