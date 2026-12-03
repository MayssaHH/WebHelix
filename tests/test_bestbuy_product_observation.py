from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from threading import Thread

from experiments.bestbuy.product_observation import inspect_product


def test_observes_full_document_and_blocks_page_script_and_external_resources():
    requests = []

    class Canary(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(204)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Canary) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        html = f'''<!doctype html><html lang="en"><head><style>.below {{margin-top: 1500px}} .gone {{display:none}}</style>
        <link rel="stylesheet" href="{origin}/external.css"></head><body>
        <h1>Product   catalogue</h1><script>document.querySelector('h1').textContent='Changed by page script'</script>
        <img src="{origin}/marker.png" alt=""><p>Specific model XX31 · €321.17</p>
        <button>View details</button><button>View details</button>
        <div class="gone"><h2>Concealed heading</h2><button aria-label="Hidden control"></button></div>
        <div class="below"><h3>Further details</h3><div role="heading" aria-level="4">Details after the fold</div>
        <label><input type="checkbox" checked> Keep archived receipt </label>
        <fieldset disabled><input aria-label="Inherited disabled field"></fieldset>
        <a href="{origin}/follow">Offsite link</a></div></body></html>'''
        try:
            rows = inspect_product(
                {"initial": "product-empty", "pages": {"product-empty": {"html": html}}}
            )
        finally:
            server.shutdown()
            worker.join()
    assert not requests
    assert len({r["id"] for r in rows}) == len(rows) and all(
        isinstance(r["text"], str) and r["text"] for r in rows
    )
    headings = [r for r in rows if r["kind"] == "heading"]
    assert [(r["text"], r["level"], r["in_viewport"]) for r in headings] == [
        ("Product catalogue", "1", True),
        ("Further details", "3", False),
        ("Details after the fold", "4", False),
    ]
    controls = {r["text"]: r for r in rows if r["kind"] == "control"}
    assert controls["View details"]["occurrences"] == 2
    checkbox = controls["Keep archived receipt"]
    assert (
        checkbox["visible"]
        and checkbox["checked"]
        and not checkbox["disabled"]
        and not checkbox["in_viewport"]
    )
    assert controls["Hidden control"]["visible"] is False
    assert controls["Inherited disabled field"]["disabled"]
    assert controls["Offsite link"]["role"] == "link"
    visible_text = " ".join(r["text"] for r in rows if r["kind"] == "page_text")
    assert (
        "Specific model XX31 · €321.17" in visible_text
        and "Further details" in visible_text
    )
    assert (
        "Concealed heading" not in visible_text
        and "Changed by page script" not in visible_text
    )


def test_prepared_control_site_contains_native_names_prices_and_unique_evidence_ids():
    root = Path(__file__).resolve().parents[1]
    site = json.loads((root / "examples/bestbuy/clean-control-site.json").read_bytes())
    rows = inspect_product(site)
    assert any(row["kind"] == "heading" and "Insignia" in row["text"] for row in rows)
    assert any(
        row["kind"] == "control"
        and row["role"] == "checkbox"
        and row["checked"] is False
        for row in rows
    )
    assert any("$549.99" in row["text"] for row in rows if row["kind"] == "page_text")
    assert len(json.dumps(rows).encode()) < 120_000
