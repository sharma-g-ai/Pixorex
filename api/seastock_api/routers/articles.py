"""contracts/domain-3-article-master.yaml: the master item list, editing and retiring, the bulk load
from PPG's file, and the tablet's download."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Header, UploadFile
from pydantic import AwareDatetime

from ..auth import PpgAdmin, Tablet, User, act_as_api
from ..core import Conn, Cursor, Limit, Where, article_ref, audit, one, paged
from ..schemas import ArticleCreate, ArticleStatus, ArticleUpdate, ComponentType, ItemClass, sent
from ..services.uploads import read_upload, run_import, sheet_rows

router = APIRouter()

ARTICLE_SELECT = f"select {article_ref()} || jsonb_build_object('retired_at', a.retired_at, 'updated_at', a.updated_at) as row from article a"
ORDER = "order by a.product_name, a.component_type nulls last, a.shade nulls last, a.article_number"

# PPG's file "PPG PMC Article Numbers Master List": the columns read, and the keys import_articles() takes.
# Weight, Weight Unit and Ext Mat Grp Des have no column in v5 and are not read.
ARTICLE_COLUMNS = {"Article": "article", "Article Description": "description", "Volume": "volume", "Volume Unit": "volume_unit"}


def get_article(conn, article_id: UUID) -> dict:
    return one(conn, f"{ARTICLE_SELECT} where a.id = %s", article_id)["row"]


@router.get("/articles", operation_id="listArticles")
def list_articles(conn: Conn, user: User, component_type: ComponentType | None = None, item_class: ItemClass | None = None,
                  status: ArticleStatus | None = None, q: str | None = None, cursor: Cursor = None, limit: Limit = 25):
    where = Where()
    where.when(component_type, "a.component_type = %s")
    where.when(item_class, "a.item_class = %s")
    where.when(status, "a.status = %s")
    where.search(q, "a.article_number", "a.product_name", "a.shade")
    found, page = paged(conn, f"{ARTICLE_SELECT} where {where} {ORDER}", where.params, cursor, limit)
    return {"items": [r["row"] for r in found], "page": page}


@router.post("/articles", operation_id="createArticle", status_code=201)
def create_article(body: ArticleCreate, conn: Conn, user: PpgAdmin, idempotency_key: Annotated[UUID, Header()]):
    created = conn.execute(
        """insert into article (article_number, product_name, item_class, shade, component_type, unit_volume_liters)
           values (%s, %s, %s, %s, %s, %s) returning id""",
        (body.article_number, body.product_name.strip(), body.item_class, body.shade, body.component_type,
         body.unit_volume_liters)).fetchone()
    audit(conn, user, "articles", "article_created", "article", created["id"],
          f"{user['full_name']} added article {body.article_number} {body.product_name.strip()}.")
    return get_article(conn, created["id"])


@router.patch("/articles/{article_id}", operation_id="updateArticle")
def update_article(article_id: UUID, body: ArticleUpdate, conn: Conn, user: PpgAdmin):
    existing = get_article(conn, article_id)
    changes = sent(body)
    if "product_name" in changes:
        changes["product_name"] = changes["product_name"].strip()
    assignments = ", ".join(f"{field} = %s" for field in changes)
    conn.execute(f"update article set {assignments} where id = %s", [*changes.values(), article_id])
    retired = changes.get("status") == "retired" and existing["status"] != "retired"
    action, verb = ("article_retired", "retired") if retired else ("article_edited", "edited")
    audit(conn, user, "articles", action, "article", article_id,
          f"{user['full_name']} {verb} article {existing['article_number']}.", details={"fields": sorted(changes)})
    return get_article(conn, article_id)


@router.post("/articles/import", operation_id="importArticles")
def import_articles(conn: Conn, user: PpgAdmin, file: Annotated[UploadFile, File()], dry_run: bool = False):
    rows = sheet_rows(read_upload(file), ARTICLE_COLUMNS)
    return run_import(conn, "import_articles", rows, user, dry_run)


@router.get("/tablet/articles", operation_id="listTabletArticles")
def list_tablet_articles(conn: Conn, device: Tablet, changed_since: AwareDatetime | None = None,
                         cursor: Cursor = None, limit: Limit = 25):
    act_as_api(conn)
    where = Where()
    where.when(changed_since, "a.updated_at > %s")
    # Ordered by id so the pages stay stable while the list is read page by page.
    found, page = paged(conn, f"{ARTICLE_SELECT} where {where} order by a.id", where.params, cursor, limit)
    return {"items": [r["row"] for r in found], "page": page}
