"""Optional end-to-end smoke test. Uses an empty environment file and disposable database."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def exercise(browser, url, tmp):
    page = browser.new_page(viewport={"width": 1330, "height": 920})
    page.set_default_timeout(15000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("response", lambda res: errors.append(res.url) if res.status >= 400 else None)

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def send(question, expected):
        page.locator("#question").fill(question)
        page.locator("#ask").click()
        expect(page.locator(".answer").last).to_contain_text(expected)

    def capture(name):
        directory = os.getenv("WORKBENCH_SCREENSHOTS")
        if directory:
            page.wait_for_timeout(350)
            page.screenshot(path=Path(directory) / (name + ".png"))

    page.goto(url)
    expect(page.locator(".canvas canvas")).to_be_visible()
    capture("workbench")
    button("日历热力图").click()
    capture("heatmap")
    button("数据表").click()
    expect(page.locator("tbody tr")).to_have_count(61)
    for index, name in enumerate(["funnel", "value", "users"], 1):
        page.locator(".plot select").select_option(index=index)
        expect(page.locator(".canvas canvas")).to_be_visible()
        capture(name)

    page.locator(".diagnose").click()
    expect(page.locator(".answer").last).to_contain_text("+3.60%")
    page.reload()
    steps = page.locator(".task-report summary")
    expect(steps).to_contain_text("追加 2 项复核")
    steps.click()
    expect(page.locator(".task-report li")).to_have_count(7)
    steps.click()
    page.set_viewport_size({"width": 1400, "height": 1170})
    capture("growth")
    with page.expect_download() as event:
        button("下载 PNG").click()
    assert event.value.path().read_bytes().startswith(bytes.fromhex("89504e47"))
    button("本轮报告").click()
    frame = page.frame_locator("iframe")
    expect(frame.locator("section")).to_have_count(1)
    expect(frame.locator("aside")).to_contain_text("+3.60%")
    button("关闭").click()

    send("剔除异常后呢？", "敏感性分析")
    button("会话报告").click()
    with page.expect_download() as event:
        button("下载 HTML").click()
    out = tmp / "report.html"
    event.value.save_as(out)
    doc = browser.new_page()
    doc.context.set_offline(True)
    doc.goto(out.as_uri())
    expect(doc.locator("section")).to_have_count(2)
    expect(doc.locator("body")).to_contain_text("+3.60%")
    assert doc.evaluate("document.images.length >= 2 && [...document.images].every(i => i.naturalWidth)")
    doc.close()
    button("关闭").click()

    button("评测中心").click()
    traces = page.locator(".trace")
    expect(traces).to_have_count(2)
    traces.first.locator("summary").click()
    expect(traces.first).to_contain_text("指标查询")
    capture("traces")
    button("历史模型评测").click()
    expect(page.locator(".suite").nth(1)).to_contain_text("19 / 20")
    page.locator(".filter input").check()
    page.locator(".suite").nth(1).locator("summary").click()
    expect(page.locator(".suite").nth(1)).to_contain_text("频次使用每位买家")
    capture("evaluation")
    button("离线回归").click()
    button("运行离线评测").click()
    expect(page.locator(".suite").first).to_contain_text("20 / 20", timeout=20000)
    expect(page.locator(".suite").last).to_contain_text("5 / 5")
    expect(page.locator(".retrieval")).to_contain_text("27 / 29")
    capture("regression")
    button("实验与错题").click()
    benchmark = page.locator(".benchmark")
    expect(benchmark).to_contain_text("194 / 200")
    expect(benchmark).to_contain_text("36 / 40")
    expect(benchmark.locator(".comparisons .row")).to_have_count(5)
    capture("benchmark")
    benchmark.locator("select").select_option("metric")
    expect(benchmark.locator("details")).to_have_count(1)
    benchmark.locator("summary").click()
    expect(benchmark).to_contain_text('SUM(a."profit")')
    button("问答监控").click()
    expect(traces).to_have_count(2)
    button("关闭").click()

    page.locator("#browse").click()
    button("填入问题").first.click()
    assert page.locator("#question").input_value()
    page.locator("#source-open").click()
    page.locator("#file-demo").click()
    expect(page.locator("#source-info")).to_contain_text("示例销售")
    page.locator("#external-examples button", has_text="占比").click()
    expect(page.locator(".answer").last).to_contain_text("53.61%")
    expect(button("环形图")).to_be_visible()
    button("数据表").click()
    expect(page.locator("tbody tr")).to_have_count(3)
    expect(page.locator("tbody tr").first).to_contain_text("53.61%")
    button("环形图").click()
    capture("import")
    send("按月汇总金额并分析环比", "+15.56%")
    expect(button("折线图")).to_be_visible()
    page.set_viewport_size({"width": 375, "height": 812})
    page.reload()
    expect(page.locator(".task-report")).to_have_count(2)
    expect(page.locator(".answer").last).to_contain_text("+15.56%")
    capture("mobile")
    assert page.evaluate("document.querySelector('.feed').scrollWidth <= window.innerWidth")
    button("切换菜单").click()
    button("评测中心").click()
    expect(traces).to_have_count(4)
    button("离线回归").click()
    expect(page.locator(".suite").first).to_contain_text("20 / 20")
    assert page.locator("dialog").evaluate("d => d.scrollWidth <= d.clientWidth")
    button("实验与错题").click()
    expect(benchmark).to_contain_text("消融实验")
    benchmark.locator("summary").first.click()
    assert page.locator("dialog").evaluate("d => d.scrollWidth <= d.clientWidth")
    button("关闭").click()
    button("关闭菜单").click()
    page.locator("#source-picker").select_option("")
    expect(page.locator(".diagnose")).to_be_visible()
    capture("small")
    assert not errors, errors


def check(tmp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    envfile = tmp / "empty.env"
    envfile.touch()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AGENT_", "OPENAI_"))}
    env.update(AGENT_PORT=str(port), AGENT_ENV_FILE=str(envfile), AGENT_LLM_URL="",
               AGENT_HOST="127.0.0.1", AGENT_DB_PATH=str(tmp / "chat.db"))
    proc = subprocess.Popen([sys.executable, "-m", "agent.app"], env=env, cwd=ROOT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        url = f"http://127.0.0.1:{port}/"
        client = build_opener(ProxyHandler({}))
        for _ in range(75):
            try:
                with client.open(url + "api/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(.2)
        else:
            raise RuntimeError("工作台服务启动超时")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("WORKBENCH_CHROME"), headless=True)
            exercise(browser, url, tmp)
            browser.close()
    finally:
        proc.terminate()
        proc.wait()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
    print("Workbench smoke test passed.")
