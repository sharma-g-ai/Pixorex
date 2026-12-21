"""contracts/domain-3-article-master.yaml"""

from .conftest import ARTICLE, enrol
from .helpers import XLSX_TYPE, problem, xlsx


def test_list_and_search(alpha):
    numbers = [a["article_number"] for a in alpha.get("/articles").json()["items"]]
    assert numbers == ["6001234", "184520", "179061"]  # by product name: SCRAPER, SIGMA THINNER, SIGMACOVER
    assert [a["article_number"] for a in alpha.get("/articles?q=grey").json()["items"]] == ["179061"]
    assert [a["article_number"] for a in alpha.get("/articles?item_class=misc").json()["items"]] == ["6001234"]
    assert alpha.get("/articles?component_type=thinner").json()["items"][0]["unit_volume_liters"] == 5


def test_create_edit_and_retire(ppg, alpha):
    body = {"article_number": "0123456", "product_name": " SIGMADUR 550 ", "shade": "White", "component_type": "base",
            "unit_volume_liters": 20}
    created = ppg.post("/articles", json=body)
    assert created.status_code == 201, created.text
    article = created.json()
    assert article["article_number"] == "0123456" and article["product_name"] == "SIGMADUR 550" and article["item_class"] == "paint"
    problem(ppg.post("/articles", json=body), 409, "article-number-in-use")
    problem(alpha.post("/articles", json=body | {"article_number": "0123457"}), 403, "forbidden")
    problem(ppg.post("/articles", json=body | {"article_number": "1234"}), 400, "validation")
    problem(ppg.post("/articles", json=body | {"article_number": "1234567", "unit_volume_liters": 0}), 400, "validation")
    retired = ppg.patch(f"/articles/{article['id']}", json={"status": "retired"}).json()
    assert retired["status"] == "retired" and retired["retired_at"] is not None
    again = ppg.patch(f"/articles/{article['id']}", json={"status": "active", "shade": None}).json()
    assert again["retired_at"] is None and again["shade"] is None
    problem(ppg.patch(f"/articles/{article['id']}", json={"article_number": "7654321"}), 400, "validation")
    problem(ppg.patch(f"/articles/{article['id']}", json={"product_name": None}), 400, "validation")
    problem(ppg.patch(f"/articles/{article['id']}", json={}), 400, "validation")
    actions = [e["action"] for e in ppg.get("/audit-log?category=articles").json()["items"]]
    assert actions == ["article_edited", "article_retired", "article_created"]


def test_import_ppg_master_list(ppg):
    header = ["Article", "Article Description", "Volume", "Volume Unit", "Weight", "Weight Unit", "Ext Mat Grp Des"]
    rows = [header, [181201, "  SIGMAPRIME 200  ", 20, "L", 30, "KG", "Paint"], ["191000", "HARDENER", 1, "GLL", 1, "KG", "Paint"],
            ["6009999", "VALVE", None, None, None, None, "Misc"], ["179061", "Changed name", 5, "L", None, None, None]]
    preview = ppg.post("/articles/import?dry_run=true", files={"file": ("m.xlsx", xlsx(rows), XLSX_TYPE)}).json()
    assert preview == {"dry_run": True, "added": 3, "updated": 0, "skipped": []}
    assert ppg.post("/articles/import", files={"file": ("m.xlsx", xlsx(rows), XLSX_TYPE)}).json()["added"] == 3
    found = {a["article_number"]: a for a in ppg.get("/articles?limit=100").json()["items"]}
    assert found["181201"]["product_name"] == "SIGMAPRIME 200" and found["181201"]["unit_volume_liters"] == 20
    assert abs(found["191000"]["unit_volume_liters"] - 3.785) < 0.001
    assert found["6009999"]["item_class"] == "misc" and found["6009999"]["unit_volume_liters"] is None
    assert found["179061"]["product_name"] == "SIGMACOVER 350"  # an article already on the list is left as it is
    bad = rows[:2] + [[181202, "OK", 1, "L"], [181202, "Repeated", 1, "L"]]
    refused = problem(ppg.post("/articles/import", files={"file": ("m.xlsx", xlsx(bad), XLSX_TYPE)}), 422, "import-refused")
    assert refused["errors"] == [{"field": "row 4", "message": "article number repeated in the file"}]
    wrong_unit = rows[:1] + [[181203, "X", 1, "OZ"]]
    refused = problem(ppg.post("/articles/import", files={"file": ("m.xlsx", xlsx(wrong_unit), XLSX_TYPE)}), 422, "import-refused")
    assert refused["errors"][0]["field"] == "row 2"
    problem(ppg.post("/articles/import", files={"file": ("m.xls", b"old", "application/vnd.ms-excel")}), 400, "validation")


def test_tablet_downloads_the_list(ppg, anyone):
    tablet, _ = enrol(ppg, anyone)
    page = tablet.get("/tablet/articles?limit=2").json()
    assert len(page["items"]) == 2 and page["page"]["next_cursor"]
    rest = tablet.get(f"/tablet/articles?limit=2&cursor={page['page']['next_cursor']}").json()
    assert len(rest["items"]) == 1 and rest["page"]["next_cursor"] is None
    ppg.patch(f"/articles/{ARTICLE}", json={"status": "retired"})
    changed = tablet.get("/tablet/articles?changed_since=2026-01-01T00:00:00Z").json()["items"]
    assert any(a["id"] == ARTICLE and a["status"] == "retired" for a in changed)  # retired articles still go down
