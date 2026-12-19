"""Optional offline browser check. Requires Playwright and a local Chromium/Edge."""

import argparse
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_analyzer as cli


def fixture(tmp):
    sentinel = "private-canary-947"
    csv = tmp / "source.csv"
    gib = 2**30
    csv.write_text(
        "\n".join(
            f'"{drive}:\\Users\\{sentinel}\\{part}",{size * gib}'
            for drive, part, size in [
                ("C", r"AppData\Roaming\Doubao\GPUCache\file", 1),
                ("C", r"AppData\Roaming\Doubao\Preferences", 6),
                ("C", r"AppData\Roaming\Doubao\other.bin", 1),
                ("C", r".ollama\models\blobs\block", 24),
                ("C", r".codex\sessions\session-privacy-82\log.jsonl", 1),
                ("D", r"AppData\Roaming\Doubao\a", 5),
            ]
        ),
        encoding="utf-8",
    )
    system = dict(
        volumes=[
            dict(name=d, mount=d, total_bytes=200 * gib, free_bytes=free * gib)
            for d, free in [("C:", 18), ("D:", 45)]
        ]
    )
    data = cli.draft(dict(system=system, file_inventory={"csv": [{"path": csv.name}]}), tmp, [], deep=True)[0]
    args = argparse.Namespace(
        focus_volume="C:", target_free_gib="40", plan_migration=True, destination=["D:"]
    )
    cli.migration.build(data, args, False, time.time_ns() // 1000)
    report, warnings = cli.report_model.normalize(data)
    assert not warnings, warnings
    assert report["diagnostics"]["target"]["gap_bytes"] == 22 * gib
    page = tmp / "report.html"
    page.write_text(cli.build_report.static_html(report), encoding="utf8")
    return page, sentinel


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        tmp = Path(root)
        src, sentinel = fixture(tmp)
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        page = browser.new_page(offline=True)
        page.set_default_timeout(5000)
        faults = []
        page.on("pageerror", lambda err: faults.append(str(err)))
        page.on("request", lambda r: faults.append(r.url) if r.url.startswith("http") else None)
        page.goto(src.as_uri())
        assert "session-privacy-82" not in page.inner_text("body")
        assert "22 GiB" in page.inner_text("#diagnostic")
        assert "8 GiB" in page.inner_text("#insights")
        for width in (360, 390, 768, 1366, 683):
            page.set_viewport_size(dict(width=width, height=850))
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
            button = page.locator(".record", has_text="豆包").first
            button.focus()
            button.press("Enter")
            assert "6 GiB" in page.inner_text("#panel")
            page.locator("summary").first.click()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
            page.keyboard.press("Escape")
            assert button.evaluate("b=>document.activeElement===b")
        page.set_viewport_size(dict(width=1366, height=900))
        page.evaluate("document.body.style.zoom='200%'")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.evaluate("document.body.style.zoom='100%'")
        page.locator('[data-view="plans"]').click()
        assert "24 GiB" in page.inner_text("#insights")
        ledger = page.evaluate("JSON.stringify(data.ledger)")
        for selected in [True, False]:
            page.locator(".record").first.click()
            page.locator("#selectPlan").click()
            assert ("仅试算" in page.inner_text("#insights")) == selected
            assert page.evaluate("JSON.stringify(data.ledger)") == ledger
        # Two mount points can share one 35 GiB pool. Their combined peak would be 40 GiB.
        page.evaluate("""()=>{
          const migration=data.diagnostics.migration;
          const first=migration.plans[0];
          Object.assign(first,{pool_ref:'common',destination_ref:'drive-d',peak_bytes:28*2**30});
          migration.plans.push({...first,mount:'E:',destination_ref:'drive-e',source_refs:['other'],
            exclusive_group:'other',logical_bytes:12*2**30,peak_bytes:12*2**30});
          renderInsights('plans');
        }""")
        page.locator(".record").first.click()
        page.locator("#selectPlan").click()
        page.locator(".record").last.click()
        assert "7 GiB" in page.inner_text("#panel")
        page.locator("#selectPlan").click()
        assert "5 GiB" in page.inner_text("#toast")
        assert page.evaluate("chosen.size===1 && JSON.stringify(data.ledger)") == ledger
        page.keyboard.press("Escape")
        page.evaluate("applyVolume(1)")
        assert "5 GiB" in page.inner_text("#insights")
        assert "22 GiB" not in page.inner_text("#diagnostic")
        page.evaluate("applyVolume(-1)")
        assert "13 GiB" in page.inner_text("#insights")
        page.locator("#appQuery").fill("豆包")
        assert page.locator(".record").count() == 1
        page.locator("#appQuery").fill("")
        page.evaluate("""()=>{
          data.before_after={drive:"C:",verification_status:"verified_by_rescan",
            free_after_bytes:18.25*2**30,disk_free_delta_bytes:2**28,actual_released_bytes:2**30};
          render(data);
        }""")
        assert "21.75 GiB" in page.inner_text("#diagnostic")
        assert "256 MiB" in page.inner_text("#rescanFacts")
        with page.expect_download() as download:
            page.evaluate("document.getElementById('share').click()")
        dest = tmp / "shared.html"
        download.value.save_as(dest)
        assert sentinel not in dest.read_text(encoding="utf8")
        page.evaluate("showEntry(0)")
        assert sentinel in page.inner_text("#panel")
        page.evaluate("render(sharedReport(data))")
        assert sentinel not in page.content()
        assert not page.evaluate("document.getElementById('drawer').open")
        page.goto(dest.as_uri())
        assert sentinel not in page.content()
        assert page.evaluate("!data.diagnostics && !data.observation_ref && data.redacted")
        assert sentinel not in page.evaluate("portableHTML(data)")
        with page.expect_download() as download:
            page.evaluate("document.getElementById('csv').click()")
        shared_csv = tmp / "shared.csv"
        download.value.save_as(shared_csv)
        assert sentinel not in shared_csv.read_text(encoding="utf8")
        page.evaluate("showEntry(0)")
        assert page.locator("#copy").is_disabled()
        assert sentinel not in page.inner_text("#panel")
        page.keyboard.press("Escape")
        page.evaluate("""render({...data,redacted:false,scan_id:'a',diagnostics:{
            version:1,scan_id:'a',scopes:[],apps:[null]}})""")
        assert "仅展示基础报告" in page.inner_text("#notice")
        page.evaluate("""render({...data,multi_version_groups:[{path:'/tmp/example/bin',
          removable:[{version:'2.6.9',size_bytes:16}]}]})""")
        assert "待核对版本" in page.inner_text("#insights")
        assert "2.6.9" in page.inner_text("#insights")
        assert page.evaluate("!JSON.stringify(data).includes('trash_paths')")
        for count in (0, 1, 2, 5, 20, 200, 2000):
            page.evaluate(
                """n=>{
              const rows=Array.from({length:n},(_,i)=>({name:'长名称🌊'.repeat(40)+i,path:'/tmp/'+i,size_bytes:i}));
              render({...data,redacted:false,system:{},green:[],red:[],yellow:rows});
            }""",
                count,
            )
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), count
            assert page.locator("#rows tr").count() == min(count, 5)
        browser.close()
        assert not faults, faults
        print("BROWSER_OK")


if __name__ == "__main__":
    main()
