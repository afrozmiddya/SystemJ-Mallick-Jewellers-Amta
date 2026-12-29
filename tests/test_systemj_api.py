"""Comprehensive SystemJ backend, security, concurrency, QR-decode, and Redis-failure tests."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from app import create_app
from systemj.config import validate_public_origin
from systemj.inventory import load_base_pool, validate_pool
from systemj.store import StoreUnavailableError, UpstashRedisStore

ROOT = Path(__file__).resolve().parent.parent
TEST_PW = "StrongOwnerPass!2026"
TEST_ORIGIN = "https://systemj-mallick-jewellers-amta.vercel.app"


def _make_app(tmp_path: Path, **env_overrides):
    db_path = env_overrides.pop("LOCAL_DB", str(tmp_path / "test.sqlite3"))
    env = {
        "ADMIN_PASSWORD": TEST_PW,
        "PUBLIC_URL": TEST_ORIGIN,
        "LOCAL_DB": db_path,
        "CAMPAIGN_ID": "amta-test",
        "VERCEL": None,
        "UPSTASH_REDIS_REST_URL": None,
        "UPSTASH_REDIS_REST_TOKEN": None,
        "COOKIE_SECURE": "false",
        "RATE_LIMIT_PREVIEW_MAX": "200",
        "RATE_LIMIT_EVENT_MAX": "200",
        "RATE_LIMIT_LOGIN_MAX": "50",
    }
    env.update(env_overrides)
    return create_app(env)


def _login(client, password: str = TEST_PW) -> str:
    resp = client.post("/admin/login", data={"password": password}, follow_redirects=False)
    assert resp.status_code == 303
    dash = client.get("/admin")
    assert dash.status_code == 200
    html = dash.get_data(as_text=True)
    marker = 'id="admin-config" type="application/json">'
    raw = html.split(marker, 1)[1].split("</script>", 1)[0]
    return json.loads(raw)["csrf"]


def _set_power(client, csrf: str, power: str) -> None:
    resp = client.post(
        "/admin/api/power",
        json={"power": power},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 200
    assert resp.get_json()["active"] is (power == "on")


def test_amta_inventory(tmp_path):
    assert load_base_pool(ROOT / "reviews.json") == []
    client = _make_app(tmp_path).test_client()
    _set_power(client, _login(client), "on")
    response = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "bn"})
    assert response.get_json() == {"empty": True, "status": "empty"}

    dash = client.get("/admin/api/dashboard").get_json()
    assert not dash["exhausted"]
    assert dash["stats"]["exhausted_hits"] == 0
    assert b"amta-copy-001" not in client.get("/r").data
    assert b"amta-copy-001" in client.get("/admin").data

    # Custom validator still rejects duplicates and unverified claims when enforce_neutral=True
    with pytest.raises(ValueError, match="unverified claim"):
        validate_pool(
            [{"id": "bad-1", "en": "I bought gold at a great price.", "bn": "আমি সোনা কিনেছি দারুণ দামে।"}],
            enforce_neutral=True,
        )


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://systemj-mallick-jewellers-amta.vercel.app",
        "https://localhost:5000",
        "https://127.0.0.1",
        "https://192.168.1.5",
        "https://systemj-mallick-jewellers-amta.vercel.app/r",
        "https://systemj-mallick-jewellers-amta.vercel.app?foo=1",
        "https://user:pass@systemj-mallick-jewellers-amta.vercel.app",
    ],
)
def test_public_url_validation_rejects_unsafe_origins(bad_url: str) -> None:
    assert validate_public_origin(bad_url) == ""


def test_admin_auth_csrf_logout_revocation_and_login_rate_limit(tmp_path: Path) -> None:
    # Missing password fails closed
    app_no_pw = _make_app(tmp_path / "nopw", ADMIN_PASSWORD="")
    assert app_no_pw.test_client().get("/admin").status_code == 503

    app = _make_app(tmp_path, RATE_LIMIT_LOGIN_MAX="3")
    client = app.test_client()

    # Unauthenticated access redirected / 401
    assert client.get("/admin").status_code == 303
    assert client.get("/admin/api/dashboard").status_code == 401
    assert client.get("/admin/qr.png").status_code == 401

    # Wrong password -> 401, then rate limit -> 429
    assert client.post("/admin/login", data={"password": "wrong-password-123"}).status_code == 401
    assert client.post("/admin/login", data={"password": "wrong-password-123"}).status_code == 401
    assert client.post("/admin/login", data={"password": "wrong-password-123"}).status_code == 401
    assert client.post("/admin/login", data={"password": "wrong-password-123"}).status_code == 429

    # Fresh app instance with higher login limit tests CSRF & logout revocation
    app2 = _make_app(tmp_path / "auth2")
    c2 = app2.test_client()
    csrf = _login(c2)

    # CSRF failure blocks toggle
    assert c2.post("/admin/api/power", json={"power": "on"}).status_code == 403
    assert c2.post("/admin/api/power", json={"power": "on"}, headers={"X-CSRF-Token": "bad"}).status_code == 403

    # Save cookie header before logout
    cookie_header = c2.get_cookie("systemj_admin")
    assert cookie_header is not None
    saved_value = cookie_header.value

    # Logout revokes session server-side
    out = c2.post("/admin/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert out.status_code == 303
    assert c2.get("/admin/api/dashboard").status_code == 401

    # Replaying old cookie after logout is rejected!
    c2.set_cookie("systemj_admin", saved_value)
    assert c2.get("/admin/api/dashboard").status_code == 401


@pytest.fixture
def sample_pool(tmp_path):
    path = tmp_path / "sample.json"
    path.write_text(json.dumps([{"id": f"test-{i}", "en": f"Test entry {i}", "bn": f"নমুনা লেখা {i}"} for i in range(55)]))
    return str(path)


def test_power_toggle_qr_decode_and_restart_persistence(tmp_path: Path, sample_pool) -> None:
    db = str(tmp_path / "persist.sqlite3")
    app = _make_app(tmp_path, LOCAL_DB=db, REVIEWS_PATH=sample_pool)
    client = app.test_client()
    csrf = _login(client)

    # Default OFF: QR unavailable, preview 410, /go 410
    assert client.get("/admin/qr.png").status_code == 404
    assert client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"}).status_code == 410
    assert client.get("/go").status_code == 410
    assert "Temporarily unavailable" in client.get("/r").get_data(as_text=True)

    # Turn ON: QR immediately available and decodes to EXACT permanent customer URL
    _set_power(client, csrf, "on")
    png_resp = client.get("/admin/qr.png?download=1")
    assert png_resp.status_code == 200
    assert png_resp.mimetype == "image/png"
    assert "attachment;" in png_resp.headers["Content-Disposition"]

    svg_resp = client.get("/admin/qr.svg?download=1")
    assert svg_resp.status_code == 200
    assert svg_resp.mimetype == "image/svg+xml"
    assert b"<svg" in svg_resp.data

    # Decode generated PNG with OpenCV
    arr = np.frombuffer(png_resp.data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
    assert decoded == f"{TEST_ORIGIN}/r"

    # Issue a draft and check /go preserves exact #lrd fragment
    rid = str(uuid.uuid4())
    p_resp = client.post("/api/preview", json={"id": rid, "lang": "bn"})
    assert p_resp.status_code == 200
    first = p_resp.get_json()
    assert first["status"] == "new"

    # Idempotent replay returns exact same ID
    p_replay = client.post("/api/preview", json={"id": rid, "lang": "en"}).get_json()
    assert p_replay["status"] == "replay"
    assert p_replay["id"] == first["id"]

    # Record clipboard copy event + /go redirect
    assert client.post("/api/event", json={"id": rid, "type": "copy_success", "lang": "bn"}).status_code == 200
    go_resp = client.get(f"/go?rid={rid}&lang=bn", follow_redirects=False)
    assert go_resp.status_code == 302
    assert "#lrd=0x3a02837934df5729:0x767a026ad910f4cb,3,,,," in go_resp.headers["Location"]

    # Restart simulation: fresh app pointing at same SQLite file preserves state & history
    app_restarted = _make_app(tmp_path, LOCAL_DB=db, REVIEWS_PATH=sample_pool)
    c_new = app_restarted.test_client()
    csrf_new = _login(c_new)
    dash = c_new.get("/admin/api/dashboard").get_json()
    assert dash["active"] is True
    assert dash["stats"]["drafts_issued"] == 1
    assert dash["stats"]["clipboard_success"] == 1
    assert dash["stats"]["redirects"] == 1
    assert dash["stats"]["lang_bn"] == 1

    # Turn OFF preserves history; turn ON again reactivates same QR URL
    _set_power(c_new, csrf_new, "off")
    assert c_new.get("/go").status_code == 410
    _set_power(c_new, csrf_new, "on")
    dash2 = c_new.get("/admin/api/dashboard").get_json()
    assert dash2["stats"]["drafts_issued"] == 1
    assert dash2["customer_url"] == f"{TEST_ORIGIN}/r"


def test_50_concurrent_customers_zero_duplicate_allocations(tmp_path: Path, sample_pool) -> None:
    app = _make_app(tmp_path, REVIEWS_PATH=sample_pool)
    admin_client = app.test_client()
    csrf = _login(admin_client)
    _set_power(admin_client, csrf, "on")

    def _scan(_idx: int) -> str:
        c = app.test_client()
        r = c.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"})
        assert r.status_code == 200, r.get_data(as_text=True)
        data = r.get_json()
        assert data["status"] == "new"
        return data["id"]

    with ThreadPoolExecutor(max_workers=50) as pool:
        allocated = list(pool.map(_scan, range(50)))

    assert len(allocated) == 50
    assert len(set(allocated)) == 50

    dash = admin_client.get("/admin/api/dashboard").get_json()
    assert dash["stats"]["drafts_issued"] == 50
    assert dash["stats"]["remaining_drafts"] == 55 - 50


def test_language_preference_and_full_157_exhaustion_without_empty_hash_collision(tmp_path: Path) -> None:
    single = tmp_path / "single.json"
    single.write_text(json.dumps([{"id": str(i), "text": ("আমতার মল্লিক জুয়েলার্স" if i < 66 else "Mallick Jewellers in Amta") + str(i)} for i in range(157)]))
    app = _make_app(tmp_path, RATE_LIMIT_PREVIEW_MAX="500", REVIEWS_PATH=str(single))
    client = app.test_client()
    csrf = _login(client)
    _set_power(client, csrf, "on")

    seen: set[str] = set()
    # First 66 BN requests must all return Bengali-script entries
    for _ in range(66):
        res = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "bn"}).get_json()
        assert res["status"] == "new"
        assert res["lang"] == "bn"
        assert res["text"]
        assert res["id"] not in seen
        seen.add(res["id"])

    # Remaining 91 requests return English/Banglish entries
    for _ in range(91):
        res = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"}).get_json()
        assert res["status"] == "new"
        assert res["lang"] == "en"
        assert res["id"] not in seen
        seen.add(res["id"])

    assert len(seen) == 157
    empty_res = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "bn"}).get_json()
    assert empty_res["empty"] is True


def test_exhaustion_bot_ignore_and_custom_starter_management(tmp_path: Path) -> None:
    mini_reviews = tmp_path / "mini.json"
    mini_reviews.write_text(
        json.dumps(
            [
                {
                    "id": "m1",
                    "en": "I visited Mallick Jewellers in Amta.",
                    "bn": "আমি আমতার মল্লিক জুয়েলার্সে গিয়েছিলাম।",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    app = _make_app(tmp_path, REVIEWS_PATH=str(mini_reviews))
    client = app.test_client()
    csrf = _login(client)
    _set_power(client, csrf, "on")

    # Bots do not consume inventory
    bot_resp = client.post(
        "/api/preview",
        json={"id": str(uuid.uuid4()), "lang": "en"},
        headers={"User-Agent": "WhatsApp/2.24.0"},
    )
    assert bot_resp.status_code == 403

    # Allocate the single starter
    r1 = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"}).get_json()
    assert r1["id"] == "m1"

    # Second scan gets empty (no silent recycling!)
    r2 = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"}).get_json()
    assert r2["empty"] is True

    dash = client.get("/admin/api/dashboard").get_json()
    assert dash["exhausted"] is True
    assert dash["stats"]["remaining_drafts"] == 0

    # Add custom duplicate rejected
    dup = client.post(
        "/admin/api/starters",
        json={
            "id": "c-dup",
            "en": "  i visited mallick jewellers in amta. ",
            "bn": "একবার আমি আমতা শাখায় গিয়েছিলাম।",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert dup.status_code == 409

    # Add valid custom starter -> becomes available immediately
    added = client.post(
        "/admin/api/starters",
        json={
            "id": "custom-1",
            "en": "I stopped by Mallick Jewellers in Amta.",
            "bn": "আমি আমতার মল্লিক জুয়েলার্সে এসেছিলাম।",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert added.status_code == 201

    # Add another unused custom starter and delete it cleanly
    added2 = client.post(
        "/admin/api/starters",
        json={
            "id": "custom-2",
            "en": "I paid a visit to Mallick Jewellers on Howrah–Amta Road.",
            "bn": "আমি হাওড়া–আমতা রোডের মল্লিক জুয়েলার্সে ঘুরে এসেছি।",
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert added2.status_code == 201
    assert client.delete("/admin/api/starters/custom-2", headers={"X-CSRF-Token": csrf}).status_code == 200

    # Issue custom-1, then verify deleting an issued custom starter is rejected
    r3 = client.post("/api/preview", json={"id": str(uuid.uuid4()), "lang": "en"}).get_json()
    assert r3["id"] == "custom-1"
    assert client.delete("/admin/api/starters/custom-1", headers={"X-CSRF-Token": csrf}).status_code == 409


def test_vercel_and_redis_failure_fail_closed(tmp_path: Path) -> None:
    app = _make_app(
        tmp_path,
        VERCEL="1",
        UPSTASH_REDIS_REST_URL="",
        UPSTASH_REDIS_REST_TOKEN="",
    )
    client = app.test_client()
    assert client.get("/health").status_code == 503
    assert client.get("/r").status_code == 503
    assert client.post("/api/preview", json={"id": str(uuid.uuid4())}).status_code == 503

    # Verify UpstashRedisStore handles network error safely (never leaks secrets)
    store = UpstashRedisStore(
        redis_url="https://fake-upstash.invalid",
        redis_token="secret-token",
        campaign_id="c1",
        base_pool=[],
        timeout=1.0,
    )
    with patch("systemj.store.urlopen", side_effect=OSError("connection refused")):
        assert store.ping() is False
        with pytest.raises(StoreUnavailableError):
            store.get_status()


def test_amta_requires_own_namespace_on_vercel(tmp_path):
    with pytest.raises(ValueError, match="amta-"):
        _make_app(tmp_path, VERCEL="1", CAMPAIGN_ID="other-shop")


@pytest.mark.parametrize("missing", [None, "", "  "])
def test_unconfigured_vercel_boot(tmp_path, missing):
    app = _make_app(tmp_path, VERCEL="1", VERCEL_ENV="production", CAMPAIGN_ID=missing,
                    PUBLIC_URL=missing, ADMIN_PASSWORD=None, KV_REST_API_URL=None,
                    KV_REST_API_TOKEN=None)
    cfg = app.extensions["settings"]
    assert cfg.campaign_id == "amta-v1"
    assert cfg.customer_url == TEST_ORIGIN + "/r"
    assert cfg.storage_backend == "upstash-redis"
    client = app.test_client()
    assert client.get("/health").get_json()["storage_ok"] is False
    assert b"Open Google directly" in client.get("/r").data
    assert client.get("/admin/api/dashboard").status_code == 401


def test_amta_store_isolation(tmp_path):
    a = _make_app(tmp_path, CAMPAIGN_ID="amta-v1").test_client()
    b = _make_app(tmp_path, CAMPAIGN_ID="other-shop").test_client()
    _set_power(a, _login(a), "on")
    assert a.get("/go").headers["Location"].endswith("#lrd=0x3a02837934df5729:0x767a026ad910f4cb,3,,,,")
    assert b.get("/go").status_code == 410
    assert "8537138701565752523" in a.get("/r").get_data(as_text=True)


def test_amta_promotional_copy_is_preserved_outside_review_pool():

    source = ROOT / "reviews.json"
    catalog = json.loads(source.read_text(encoding="utf-8"))
    copy = [item for item in catalog if item.get("kind") == "promotional"]
    assert [item["id"] for item in copy] == [f"amta-copy-{i:03d}" for i in range(1, 171)]
    assert len({item["text"].strip() for item in copy}) == 170
    assert len({item["id"] for item in catalog}) == len(catalog)
    assert len(catalog) == 170
