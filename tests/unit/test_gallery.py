import re
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from waive.ai.client import ZDRRequired
from waive.atlas.publish import publish_sheet
from waive.atlas.samples import st_example_sheet
from waive.cases.vault import new_key
from waive.config import Settings
from waive.db import init_db, make_engine, session_scope
from waive.demo import seed_demo, write_demo_images
from waive.gallery import (
    CHROME_CANDIDATES,
    KROKI_URL,
    LAPTOP,
    PHONE,
    README_PATH,
    TALL,
    GalleryError,
    ScriptedAI,
    Shot,
    ShotPlan,
    capture,
    chrome_command,
    discard_case,
    export_mermaid,
    find_chrome,
    frame_target,
    gallery_app,
    html_target,
    mermaid_blocks,
    plan_shots,
)

from tests.unit.test_web_app import make_client

BASE = "http://testserver"
# Phase 9: shots 01 to 09 are the nine screens of the one-link flow, in order.
EXPECTED_SHOTS = [
    "01-home-phone",
    "02-bill-photo-phone",
    "03-readback-phone",
    "04-household-phone",
    "05-income-phone",
    "06-result-phone",
    "07-check-laptop",
    "08-form-phone",
    "09-letter-phone",
    "10-atlas-list-laptop",
    "11-atlas-sheet-laptop",
    "12-metrics-laptop",
]


def demo_client(tmp_path):
    client, engine = make_client(ai=ScriptedAI())
    with session_scope(engine) as session:
        seed_demo(session)
        publish_sheet(session, st_example_sheet())
    write_demo_images(tmp_path / "demo")
    bill = (tmp_path / "demo" / "bill.jpg").read_bytes()
    letter = (tmp_path / "demo" / "letter.jpg").read_bytes()
    return client, bill, letter


def test_plan_shots_walks_the_one_link_flow_and_every_get_page_renders(tmp_path):
    client, bill, letter = demo_client(tmp_path)
    plan = plan_shots(client, BASE, bill=bill, letter=letter, atlas_ccn="229999")
    assert [shot.name for shot in plan.shots] == EXPECTED_SHOTS
    assert len(plan.shots) == 12 and plan.skipped == {}
    # One case, one link: every case page in the pictures is under it.
    assert plan.case is not None and re.fullmatch(r"/c/[^/]+", plan.case)
    for shot in plan.shots[1:9]:
        assert (shot.url or "").startswith(BASE + plan.case) or plan.case in (shot.html or "")
        assert 'href="/s/' not in (shot.html or "") and "/s/" not in (shot.url or ""), shot.name
    for shot in plan.shots:
        assert (shot.url is None) != (shot.html is None), shot.name
        if shot.url:
            assert shot.url.startswith(BASE + "/")
            # follow_redirects=False: a URL shot that redirects (how 05/06 came to photograph
            # the result page) fails here instead of passing on the page it was sent to.
            page = client.get(shot.url.removeprefix(BASE), follow_redirects=False)
            assert page.status_code == 200, shot.name
    by_name = {shot.name: shot for shot in plan.shots}
    assert all("Two links" not in (shot.html or "") for shot in plan.shots)
    assert "Take a photo of the bill" in by_name["02-bill-photo-phone"].html
    assert "Copy my link" in by_name["02-bill-photo-phone"].html
    assert "$1,850.00" in by_name["03-readback-phone"].html
    assert "ST. EXAMPLE MEDICAL CENTER" in by_name["03-readback-phone"].html
    # The result changes once the case is approved (its button then leads to the form), so it
    # is kept as it looks when the person first sees it.
    result = by_name["06-result-phone"].html
    assert "may not have to pay this bill" in result and "Check what we read" in result
    check = by_name["07-check-laptop"].html
    # The pre-approval page already contains the word "Approved" (the by-hand outcome form's
    # "Approved: free care" option), so the assertion is on the approval banner.
    assert "<h1>Check what we read</h1>" in check
    assert "Likely free care" in check and "250%" in check
    assert "Looks right, make my form" in check and "Approved. Print the packet" not in check
    form = client.get(by_name["08-form-phone"].url.removeprefix(BASE))
    assert "<h1>Your form and reminders</h1>" in form.text and "Download the packet" in form.text
    letter_step = client.get(by_name["09-letter-phone"].url.removeprefix(BASE))
    assert "<h1>Did the hospital answer?</h1>" in letter_step.text
    assert by_name["01-home-phone"].size == PHONE and by_name["01-home-phone"].scale == 2
    assert by_name["10-atlas-list-laptop"].size == LAPTOP
    assert by_name["10-atlas-list-laptop"].scale == 1
    # The check page's "Dates that matter" card and the metrics page's coverage table sit below
    # a laptop fold, and their captions promise them, so those pages are photographed tall.
    assert by_name["07-check-laptop"].size == TALL
    assert by_name["12-metrics-laptop"].size == TALL
    assert plan.files["packet-sample.pdf"][:5] == b"%PDF-"


def test_household_and_income_shots_are_kept_from_before_the_approval(tmp_path):
    # 8.10: the security audit locked the steps once the case is approved (GET household/income
    # redirect to the result), and Chrome only runs after the whole flow, approval included,
    # has been driven — so a URL shot of those pages photographed the result page. They are
    # kept as HTML from the moment the person would see them.
    client, bill, letter = demo_client(tmp_path)
    plan = plan_shots(client, BASE, bill=bill, letter=letter, atlas_ccn="229999")
    by_name = {shot.name: shot for shot in plan.shots}
    household, income = by_name["04-household-phone"], by_name["05-income-phone"]
    assert household.url is None and household.html is not None
    assert "How many people live in your home" in household.html
    assert income.url is None and income.html is not None
    assert "Do you have your Social Security letter?" in income.html
    assert "What we found" not in household.html and "What we found" not in income.html
    # The reason, stated: after the approval these steps only lead to the result.
    for page in ("household", "income"):
        response = client.get(f"{plan.case}/{page}", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].endswith("/result")


def test_the_demo_case_is_deleted_once_the_pictures_are_taken(tmp_path):
    # Phase 9: every case page now shows its own link as text ("Copy my link"), so the pictures
    # carry the demo case's link. The case is deleted after the capture: that link opens nothing.
    client, bill, letter = demo_client(tmp_path)
    plan = plan_shots(client, BASE, bill=bill, letter=letter, atlas_ccn="229999")
    assert client.get(plan.case).status_code == 200
    discard_case(client, plan)
    assert client.get(plan.case).status_code == 403
    assert client.get(f"{plan.case}/packet.pdf").status_code == 403
    discard_case(client, plan)  # nothing left to delete: no error
    discard_case(client, ShotPlan(shots=[]))  # a plan that never started a case


def test_gallery_app_never_starts_the_scout_scheduler(tmp_path):
    # 8.10 review: run_gallery handed the operator's Settings to create_app unchanged, so a
    # machine with WAIVE_SCHEDULER=on ran the Tavily scouting job under the gallery server while
    # the README promises the command spends nothing without --live.
    settings = Settings(
        _env_file=None,
        nebius_api_key=SecretStr("k"),
        vault_key=SecretStr(new_key()),
        token_secret=SecretStr("x" * 40),
        ledger_path=tmp_path / "usage.jsonl",
        scheduler="on",
        scheduler_interval_minutes=1,
    )
    engine = make_engine("sqlite+pysqlite:///:memory:")
    init_db(engine)
    app = gallery_app(settings, engine=engine, ai=ScriptedAI())
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"ok": True}
        assert app.state.scheduler is None
    assert app.state.settings.scheduler == "off"
    # The operator's own Settings are not rewritten; only the gallery's copy has it off.
    assert settings.scheduler == "on"


def test_plan_shots_skips_the_sheet_shot_when_the_hospital_has_no_sheet(tmp_path):
    client, bill, letter = demo_client(tmp_path)
    plan = plan_shots(client, BASE, bill=bill, letter=letter, atlas_ccn="220031")
    assert "11-atlas-sheet-laptop" in plan.skipped
    assert len(plan.shots) == len(EXPECTED_SHOTS) - 1


class RefusingAI:
    """What the real client does on a machine where `WAIVE_ZDR_CONFIRMED` is false: it refuses
    every call that carries personal data, so a `--live` gallery run never gets a read-back."""

    def complete_json(self, role, messages, schema, *, phi, purpose, max_tokens=2000):
        raise ZDRRequired("zero data retention is not confirmed")


def test_plan_shots_names_the_zdr_setting_when_the_bill_is_refused(tmp_path):
    # 8.9 review: the hint used to send the operator to a demo-script step that no longer
    # exists (ZDR is confirmed, the step says "no change needed"); it must name the setting.
    client, _engine = make_client(ai=RefusingAI())
    write_demo_images(tmp_path / "demo")
    bill = (tmp_path / "demo" / "bill.jpg").read_bytes()
    letter = (tmp_path / "demo" / "letter.jpg").read_bytes()
    with pytest.raises(GalleryError) as info:
        plan_shots(client, BASE, bill=bill, letter=letter)
    message = str(info.value)
    assert "WAIVE_ZDR_CONFIRMED" in message
    assert "zero data retention" in message
    assert "demo script" not in message


def test_find_chrome_prefers_the_explicit_path_and_tolerates_none(tmp_path):
    fake = tmp_path / "chrome"
    fake.write_text("")
    assert find_chrome(str(fake)) == str(fake)
    found = find_chrome(str(tmp_path / "missing"))
    assert found is None or Path(found).exists() or found in CHROME_CANDIDATES


def test_chrome_command_sets_size_scale_and_output(tmp_path):
    out = tmp_path / "x.png"
    cmd = chrome_command("/bin/chrome", "http://127.0.0.1:8765/", out, PHONE, 2)
    assert cmd[0] == "/bin/chrome" and cmd[-1] == "http://127.0.0.1:8765/"
    assert "--headless=new" in cmd and "--window-size=390,844" in cmd
    assert "--force-device-scale-factor=2" in cmd
    assert f"--screenshot={out.resolve()}" in cmd
    # Headless Chrome otherwise follows the machine's light/dark appearance (checked with 154:
    # no flag follows the Mac, preferredColorScheme=1 forces light, =0 forces dark), so the
    # scheme is pinned and a re-run on any machine takes the same pictures.
    assert "--blink-settings=preferredColorScheme=0" in cmd


def test_html_target_writes_the_page_with_a_base_href(tmp_path):
    target = html_target(
        "<html><head><title>x</title></head><body></body></html>",
        "http://127.0.0.1:8765",
        tmp_path / "p.html",
    )
    assert target.startswith("file://") and target.endswith("p.html")
    assert '<head><base href="http://127.0.0.1:8765/">' in (tmp_path / "p.html").read_text()


def test_frame_target_wraps_the_page_in_an_iframe_of_the_phone_size(tmp_path):
    target = frame_target("http://127.0.0.1:8765/s/abc", PHONE, tmp_path / "f.html")
    assert target.startswith("file://") and target.endswith("f.html")
    page = (tmp_path / "f.html").read_text()
    assert '<iframe src="http://127.0.0.1:8765/s/abc" width="390" height="844"' in page


def test_capture_runs_chrome_per_shot_writes_files_and_removes_token_bearing_html(tmp_path):
    calls = []
    opened = []  # what Chrome would have read: the URL, or the content of a file:// target

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        target = cmd[-1]
        if target.startswith("file://"):
            opened.append(Path(url2pathname(urlparse(target).path)).read_text())
        else:
            opened.append(target)
        out = next(arg for arg in cmd if arg.startswith("--screenshot="))
        Path(out.removeprefix("--screenshot=")).write_bytes(b"\x89PNG\r\n\x1a\n")

    plan = ShotPlan(
        shots=[
            Shot("a", PHONE, url="http://x/"),
            Shot("b", LAPTOP, html="<html><head></head><body>hi</body></html>", scale=1),
        ],
        skipped={},
        files={"packet-sample.pdf": b"%PDF-1.4"},
    )
    written = capture(plan, "/bin/chrome", tmp_path / "out", "http://x", runner=fake_run)
    assert [path.name for path in written] == ["a.png", "b.png", "packet-sample.pdf"]
    assert len(calls) == 2
    # Chrome refuses a window narrower than 500 CSS px, so a phone shot is framed in an iframe
    # of the phone's size; a laptop-sized page opens directly.
    assert calls[0][-1].startswith("file://") and calls[0][-1].endswith("a-frame.html")
    assert 'src="http://x/"' in opened[0] and 'width="390" height="844"' in opened[0]
    assert calls[1][-1].startswith("file://") and calls[1][-1].endswith("b.html")
    assert "hi" in opened[1] and "<iframe" not in opened[1]
    assert "--force-device-scale-factor=1" in calls[1]
    assert not (tmp_path / "out" / "_html").exists()
    assert (tmp_path / "out" / "packet-sample.pdf").read_bytes() == b"%PDF-1.4"


@respx.mock
def test_export_mermaid_posts_each_readme_diagram_to_kroki(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "# x\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\ntext\n\n"
        "```mermaid\nflowchart TD\n  C --> D\n```\n"
    )
    assert mermaid_blocks(readme.read_text()) == [
        "flowchart LR\n  A --> B\n",
        "flowchart TD\n  C --> D\n",
    ]
    route = respx.post(KROKI_URL).mock(
        return_value=httpx.Response(200, content=b"\x89PNG\r\n\x1a\nfake")
    )
    with httpx.Client() as http:
        written = export_mermaid(readme, tmp_path / "out", http)
    assert [path.name for path in written] == ["diagram-01.png", "diagram-02.png"]
    assert route.call_count == 2
    assert route.calls[0].request.content == b"flowchart LR\n  A --> B\n"
    assert route.calls[0].request.headers["content-type"] == "text/plain"
    assert (tmp_path / "out" / "diagram-02.png").read_bytes().startswith(b"\x89PNG")


def test_readme_is_found_from_the_package_not_the_working_directory():
    # `waive demo gallery` run from another directory used to raise FileNotFoundError (a
    # traceback, not a message) on Path("README.md"); the README is the repository's.
    assert README_PATH.is_absolute() and README_PATH.name == "README.md"
    assert README_PATH.is_file()
    assert len(mermaid_blocks(README_PATH.read_text(encoding="utf-8"))) == 2


def test_export_mermaid_reports_a_missing_readme_as_a_gallery_error(tmp_path):
    with httpx.Client() as http:
        try:
            export_mermaid(tmp_path / "missing.md", tmp_path / "out", http)
        except GalleryError as error:
            assert "missing.md" in str(error)
        else:
            raise AssertionError("a missing README must raise GalleryError")
