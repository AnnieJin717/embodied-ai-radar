"""Pull only anonymous public submissions into the existing authenticated review flow."""
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import store
from .publication import PUBLIC

ENDPOINT = "https://embodied-ai-radar-user.onrender.com/internal/public-reviews"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch_page(after):
    token = os.getenv("RADAR_REVIEW_TOKEN", "")
    if len(token) < 32:
        raise ValueError("请在两端配置相同的 RADAR_REVIEW_TOKEN（至少 32 位）。")
    request = Request(f"{ENDPOINT}?after={after}", headers={"Authorization": "Bearer " + token})
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as exc:
        raise ValueError(f"用户端返回 HTTP {exc.code}，请检查部署版本和同步密钥。") from exc
    except (OSError, ValueError) as exc:
        raise ValueError("用户端暂时无法读取，请稍后重试。") from exc


def import_item(db, item):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item["id"]):
        raise ValueError("Invalid submission ID")
    fields = {}
    for key, value in item["fields"].items():
        if key not in PUBLIC:
            raise ValueError("Unknown submission field")
        fields[key] = {"value": value, "verified_quote": False, "evidence": "用户提交，需人工核实"}
    if item["notes"]:
        fields["scope_notes"] = {"value": item["notes"], "verified_quote": False,
                                 "evidence": "用户备注，仅供内部复核"}
    subject = {"name": item["name"], "target": item["target"], "notes": item["notes"],
               "fields": fields, "events": []}
    payload = {"origin": "user", "subjects": [subject], "url": None, "published_at": None}
    row = db.execute("""
        INSERT INTO extractions(source_key,payload) VALUES (?,?)
        ON CONFLICT(source_key) DO NOTHING RETURNING id
    """, ("user:" + item["id"], store.encode(payload))).fetchone()
    if row is None:
        return 0
    db.execute("INSERT INTO reviews VALUES (?,1,0,'pending',CURRENT_TIMESTAMP)", (row[0],))
    return 1


def sync(path, after):
    if type(after) is not int or after < 0:
        raise ValueError("Invalid cursor")
    page = fetch_page(after)
    cursor = page["next"]
    if cursor is not None and (type(cursor) is not int or cursor <= after):
        raise ValueError("Invalid response cursor")
    with store.database(path) as db:
        added = sum(import_item(db, item) for item in page["items"])
    return {"added": added, "next": cursor}
