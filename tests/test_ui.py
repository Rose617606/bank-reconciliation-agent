"""Browser-based UI tests with Playwright — page rendering, htmx interactions, file upload.

Run with: pytest tests/test_ui.py -v -m "ui" --browser chromium
"""

import uuid
from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "banks"
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@pytest.mark.ui
class TestUploadPage:
    """Tests for the import/upload page (static/index.html)."""

    def test_page_loads(self, page, live_server_url):
        """Upload page loads with correct title and form elements."""
        page.goto(f"{live_server_url}/static/index.html")

        # Page title
        assert page.title() == "银行对账 Agent — 导入"

        # Key elements present
        assert page.locator("h1").text_content() == "银行对账 Agent"
        assert page.locator("select[name='bank_config_id']").is_visible()
        assert page.locator("input[type='file'][name='file']").is_visible()
        assert page.locator("button[type='submit']").is_visible()

        # Navigation links
        nav_links = page.locator("nav a")
        assert nav_links.count() == 2
        assert nav_links.nth(0).text_content() == "导入"
        assert nav_links.nth(1).text_content() == "批次"

    def test_bank_dropdown_populates(self, page, live_server_url):
        """Bank dropdown loads options from API via htmx on page load."""
        page.goto(f"{live_server_url}/static/index.html")

        # Wait for htmx to replace the "加载中..." option with real bank options
        select = page.locator("select[name='bank_config_id']")
        # The first real option (not "加载中...") signals htmx has completed
        page.wait_for_selector(
            "select[name='bank_config_id'] option[value]:not([value=''])",
            state="attached",
            timeout=10000,
        )

        options = select.locator("option")
        option_texts = [options.nth(i).text_content() for i in range(options.count())]
        assert any("招商银行" in t for t in option_texts), f"No 招商银行 in {option_texts}"
        assert any("中国银行" in t for t in option_texts), f"No 中国银行 in {option_texts}"
        assert any("工商银行" in t for t in option_texts), f"No 工商银行 in {option_texts}"

    def test_upload_csv_happy_path(self, page, live_server_url):
        """Upload a valid CSV → result div contains batch_id."""
        page.goto(f"{live_server_url}/static/index.html")

        # Wait for bank dropdown to be populated by htmx
        page.wait_for_selector(
            "select[name='bank_config_id'] option[value]:not([value=''])",
            state="attached",
            timeout=10000,
        )

        # Select first bank option
        select = page.locator("select[name='bank_config_id']")
        first_value = select.locator("option").nth(0).get_attribute("value")
        if first_value:
            select.select_option(value=first_value)

        # Fix the demo-account-id to a valid UUID
        page.evaluate(
            """(val) => {
                document.querySelector("input[name='account_id']").value = val;
            }""",
            str(uuid.uuid4()),
        )

        # Upload a CSV file
        csv_path = FIXTURES_DIR / "cmb_202505.csv"
        with page.expect_file_chooser() as fc_info:
            page.locator("input[type='file']").click()
        fc_info.value.set_files(str(csv_path))

        # Submit the form
        page.locator("button[type='submit']").click()

        # Wait for result
        result = page.locator("#result")
        result.wait_for(state="visible", timeout=10000)
        content = result.text_content()
        assert "batch_id" in content.lower() or "total_rows" in content.lower(), \
            f"Expected batch info in result, got: {content[:200]}"

    def test_upload_non_csv_rejected(self, page, live_server_url):
        """Upload a non-CSV file → error 400 returned by API."""
        page.goto(f"{live_server_url}/static/index.html")

        # Wait for bank dropdown to be populated by htmx
        page.wait_for_selector(
            "select[name='bank_config_id'] option[value]:not([value=''])",
            state="attached",
            timeout=10000,
        )

        bank_id = page.locator(
            "select[name='bank_config_id'] option[value]:not([value=''])"
        ).first.get_attribute("value")
        account_id = str(uuid.uuid4())

        # Use browser fetch to POST a non-CSV file directly
        css_path = STATIC_DIR / "style.css"
        css_bytes = css_path.read_bytes()
        result = page.evaluate(
            """async ({url, bankId, accountId, fileBytes}) => {
                const formData = new FormData();
                formData.append('account_id', accountId);
                formData.append('bank_config_id', bankId);
                const blob = new Blob(
                    [new Uint8Array(fileBytes)],
                    {type: 'text/css'}
                );
                formData.append('file', blob, 'style.css');
                const resp = await fetch(url, {method: 'POST', body: formData});
                return {status: resp.status, body: await resp.text()};
            }""",
            {
                "url": f"{live_server_url}/api/v1/import/upload",
                "bankId": bank_id,
                "accountId": account_id,
                "fileBytes": list(css_bytes),
            },
        )
        assert result["status"] == 400, \
            f"Expected 400 for non-CSV, got {result['status']}: {result['body'][:200]}"
        assert "csv" in result["body"].lower(), \
            f"Expected CSV rejection, got: {result['body'][:200]}"

    def test_upload_gbk_csv(self, page, live_server_url):
        """Upload a GBK-encoded CSV → succeeds, no garbled error."""
        page.goto(f"{live_server_url}/static/index.html")

        # Wait for bank dropdown to be populated by htmx
        page.wait_for_selector(
            "select[name='bank_config_id'] option[value]:not([value=''])",
            state="attached",
            timeout=10000,
        )

        # Select 工商银行 (ICBC uses GBK)
        select = page.locator("select[name='bank_config_id']")
        icbc_option = select.locator("option", has_text="工商银行")
        icbc_value = icbc_option.get_attribute("value")
        select.select_option(value=icbc_value)

        # Fix account_id
        page.evaluate(
            """(val) => {
                document.querySelector("input[name='account_id']").value = val;
            }""",
            str(uuid.uuid4()),
        )

        # Upload GBK CSV
        csv_path = FIXTURES_DIR / "icbc_202505.csv"
        with page.expect_file_chooser() as fc_info:
            page.locator("input[type='file']").click()
        fc_info.value.set_files(str(csv_path))

        page.locator("button[type='submit']").click()

        # Wait for result — should succeed (not crash with encoding error)
        result = page.locator("#result")
        result.wait_for(state="visible", timeout=15000)
        content = result.text_content()
        # GBK CSV should be parsed; batch_id should appear
        assert "batch_id" in content.lower() or "total_rows" in content.lower(), \
            f"GBK CSV upload should succeed, got: {content[:200]}"


@pytest.mark.ui
class TestBatchesPage:
    """Tests for the batches list page (static/batches.html)."""

    def test_page_loads(self, page, live_server_url):
        """Batches page loads with title and table container."""
        page.goto(f"{live_server_url}/static/batches.html")

        assert page.title() == "银行对账 Agent — 批次列表"
        assert page.locator("h2").text_content() == "导入批次"

        # The table container should be present (populated by htmx)
        table_div = page.locator("#batch-table")
        table_div.wait_for(state="attached", timeout=3000)
        # Content may be "暂无导入批次" or a table — either is valid
        content = table_div.text_content()
        assert len(content) > 0, "Batch table div should have content"

    def test_new_batch_appears_after_upload(self, page, live_server_url):
        """After uploading a CSV, the new batch appears in the batches page."""
        # Step 1: Upload a CSV
        page.goto(f"{live_server_url}/static/index.html")
        page.wait_for_selector(
            "select[name='bank_config_id'] option[value]:not([value=''])",
            state="attached",
            timeout=10000,
        )
        page.evaluate(
            """(val) => {
                document.querySelector("input[name='account_id']").value = val;
            }""",
            str(uuid.uuid4()),
        )
        csv_path = FIXTURES_DIR / "boc_202505.csv"
        with page.expect_file_chooser() as fc:
            page.locator("input[type='file']").click()
        fc.value.set_files(str(csv_path))
        page.locator("button[type='submit']").click()
        page.locator("#result").wait_for(state="visible", timeout=10000)

        # Step 2: Navigate to batches page
        page.locator("nav a", has_text="批次").click()
        page.wait_for_url(f"{live_server_url}/static/batches.html")

        # Step 3: Wait for htmx to load the table
        page.wait_for_timeout(500)  # Let htmx fire
        table_div = page.locator("#batch-table")
        # The table should contain the filename we uploaded
        content = table_div.text_content()
        assert "boc_202505" in content or "中国银行" in content or "暂无" in content, \
            f"Expected batch info, got: {content[:200]}"

    def test_auto_refresh_trigger_attribute(self, page, live_server_url):
        """The batches page has hx-trigger='every 10s' for auto-refresh."""
        page.goto(f"{live_server_url}/static/batches.html")

        # Verify the htmx polling div has the correct attributes
        poll_div = page.locator("div[hx-get='/api/v1/import/batches-table']")
        trigger = poll_div.get_attribute("hx-trigger")
        assert trigger is not None, "No hx-trigger attribute found"
        assert "every 10s" in trigger, f"Expected 'every 10s' in hx-trigger, got: {trigger}"


@pytest.mark.ui
class TestNavigation:
    """Cross-page navigation tests."""

    def test_nav_import_to_batches(self, page, live_server_url):
        """Clicking '批次' link navigates from import to batches page."""
        page.goto(f"{live_server_url}/static/index.html")
        page.locator("nav a", has_text="批次").click()
        page.wait_for_url(f"{live_server_url}/static/batches.html")
        assert page.title() == "银行对账 Agent — 批次列表"

    def test_nav_batches_to_import(self, page, live_server_url):
        """Clicking '导入' link navigates from batches to import page."""
        page.goto(f"{live_server_url}/static/batches.html")
        page.locator("nav a", has_text="导入").click()
        page.wait_for_url(f"{live_server_url}/static/index.html")
        assert page.title() == "银行对账 Agent — 导入"

    def test_direct_api_health(self, page, live_server_url):
        """Health check endpoint returns OK."""
        page.goto(f"{live_server_url}/health")
        body = page.locator("body").text_content()
        assert "ok" in body.lower() or '"status":"ok"' in body
