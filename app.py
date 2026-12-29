"""SystemJ · Mallick Jewellers QR Review Assistant (Flask + SQLite / Upstash Redis).

Compatible with:
  - Local Windows / Linux development (SQLite WAL + atomic BEGIN IMMEDIATE)
  - Vercel Python serverless runtime (Upstash Redis REST + atomic Lua EVAL)
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix

from systemj.auth import (
    clear_session_cookie,
    create_session_token,
    is_same_origin,
    read_session,
    set_session_cookie,
    verify_csrf,
    verify_password,
)
from systemj.config import Settings, load_settings
from systemj.inventory import load_catalog, load_brand
from systemj.qr import render_qr_png, render_qr_svg
from systemj.store import (
    DuplicateStarterError,
    StarterInUseError,
    StoreUnavailableError,
    create_store,
)

_BOT_UA_RE = re.compile(
    r"(bot|crawler|spider|preview|whatsapp|facebookexternalhit|twitterbot|slackbot|linkedinbot|telegrambot|discordbot)",
    re.IGNORECASE,
)


def _client_ip() -> str:
    return (request.remote_addr or "unknown").strip()


def _is_bot_request() -> bool:
    ua = request.headers.get("User-Agent") or ""
    return bool(_BOT_UA_RE.search(ua))


def _wants_json() -> bool:
    return (
        request.path.startswith("/api/")
        or request.path.startswith("/admin/api/")
        or "application/json" in (request.headers.get("Accept") or "")
    )


def create_app(config_overrides: dict[str, Any] | None = None) -> Flask:
    settings = load_settings(config_overrides)
    brand = load_brand(settings.brand_path)
    base_pool, promotions = load_catalog(settings.reviews_path)
    store = create_store(settings, base_pool)

    flask_app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/static",
    )
    flask_app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
    flask_app.config["JSON_AS_ASCII"] = False
    flask_app.config["DEBUG"] = False
    flask_app.json.ensure_ascii = False

    if settings.is_vercel:
        flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[assignment]

    flask_app.extensions["settings"] = settings
    flask_app.extensions["brand"] = brand
    flask_app.extensions["store"] = store

    def _get_settings() -> Settings:
        return flask_app.extensions["settings"]

    def _get_store():
        return flask_app.extensions["store"]

    def _current_admin():
        cfg = _get_settings()
        if not cfg.admin_configured:
            return None
        try:
            revoked_before = _get_store().get_session_revoked_before()
        except StoreUnavailableError:
            revoked_before = 0
        return read_session(request, cfg, revoked_before=revoked_before)

    @flask_app.after_request
    def apply_security_headers(response: Response) -> Response:
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
        )
        if _get_settings().cookie_secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @flask_app.errorhandler(StoreUnavailableError)
    def handle_store_unavailable(_err):
        if _wants_json():
            return jsonify({"error": "service_unavailable", "message": "Storage temporarily unavailable."}), 503
        return (
            render_template(
                "error.html",
                brand=brand,
                title="Service Temporarily Unavailable",
                message="We could not reach our database right now. Please try again shortly or open Google directly.",
                show_google=True,
                status_code=503,
            ),
            503,
        )

    @flask_app.errorhandler(404)
    def handle_404(_err):
        if _wants_json():
            return jsonify({"error": "not_found"}), 404
        return (
            render_template(
                "error.html",
                brand=brand,
                title="Page Not Found",
                message="The page you requested does not exist.",
                show_google=True,
                status_code=404,
            ),
            404,
        )

    @flask_app.errorhandler(413)
    def handle_413(_err):
        return jsonify({"error": "payload_too_large"}), 413

    # ------------------------------------------------------------------
    # Public customer endpoints
    # ------------------------------------------------------------------

    @flask_app.get("/health")
    def health():
        cfg = _get_settings()
        try:
            st = _get_store().get_status()
            return jsonify(
                {
                    "status": "ok",
                    "storage_ok": True,
                    "backend": cfg.storage_backend,
                    "active": st["active"],
                }
            ), 200
        except StoreUnavailableError:
            return jsonify(
                {
                    "status": "degraded",
                    "storage_ok": False,
                    "backend": cfg.storage_backend,
                    "active": False,
                }
            ), 503

    @flask_app.get("/")
    @flask_app.get("/r")
    def scan():
        status = _get_store().get_status()
        public_cfg = {
            "review_url": brand["review_url"],
            "profile_url": brand["profile_url"],
            "business": brand["business"],
            "branch": brand["branch"],
            "category": brand.get("category", {"en": "Gold, Silver & Diamond Jewellery", "bn": "সোনা, রূপা ও হীরার গয়না"}),
            "active": status["active"],
        }
        return render_template(
            "scan.html",
            brand=brand,
            active=status["active"],
            public_cfg=public_cfg,
        )

    @flask_app.post("/api/preview")
    @flask_app.post("/preview")
    def preview():
        cfg = _get_settings()
        if not is_same_origin(request, cfg):
            return jsonify({"error": "cross_origin_forbidden"}), 403
        if _is_bot_request():
            return jsonify({"error": "automated_preview_ignored"}), 403

        st = _get_store()
        allowed, retry_after = st.check_rate_limit(
            f"preview:{_client_ip()}",
            cfg.rate_limit_preview_max,
            cfg.rate_limit_preview_window,
        )
        if not allowed:
            resp = jsonify({"error": "rate_limited"})
            resp.headers["Retry-After"] = str(retry_after)
            return resp, 429

        if not request.is_json:
            return jsonify({"error": "invalid_content_type"}), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "invalid_json"}), 400

        raw_id = payload.get("id")
        lang = payload.get("lang", "en")
        if lang not in ("en", "bn"):
            lang = "en"
        try:
            rid = str(uuid.UUID(str(raw_id).strip()))
        except (ValueError, TypeError):
            return jsonify({"error": "invalid_request_id"}), 400

        result = st.pick_preview(rid, lang)
        if result["status"] == "off":
            return jsonify({"error": "system_paused", "active": False}), 410
        if result["status"] == "empty":
            return jsonify({"empty": True, "status": "empty"}), 200
        return jsonify(result), 200

    @flask_app.post("/api/event")
    def record_event():
        cfg = _get_settings()
        if not is_same_origin(request, cfg):
            return jsonify({"error": "cross_origin_forbidden"}), 403
        if _is_bot_request():
            return jsonify({"ok": False}), 200

        st = _get_store()
        allowed, retry_after = st.check_rate_limit(
            f"event:{_client_ip()}",
            cfg.rate_limit_event_max,
            cfg.rate_limit_preview_window,
        )
        if not allowed:
            resp = jsonify({"error": "rate_limited"})
            resp.headers["Retry-After"] = str(retry_after)
            return resp, 429

        if not request.is_json:
            return jsonify({"error": "invalid_content_type"}), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "invalid_json"}), 400

        ev_type = str(payload.get("type", "")).strip()
        lang = str(payload.get("lang", "en")).strip()
        if lang not in ("en", "bn"):
            lang = "en"
        if ev_type not in ("copy_success", "lang_switch"):
            return jsonify({"error": "invalid_event_type"}), 400

        raw_id = payload.get("id", "")
        rid = ""
        if raw_id:
            try:
                rid = str(uuid.UUID(str(raw_id).strip()))
            except ValueError:
                return jsonify({"error": "invalid_request_id"}), 400

        dedup_key = f"{ev_type}:{rid}" if (ev_type == "copy_success" and rid) else ""
        if ev_type == "lang_switch" and rid:
            dedup_key = f"lang_switch:{lang}:{rid}"

        detail = "Clipboard copy succeeded" if ev_type == "copy_success" else f"Switched to {lang.upper()}"
        st.record_event(ev_type, dedup_key=dedup_key, lang=lang, detail=detail)
        return jsonify({"ok": True}), 200

    @flask_app.get("/go")
    def go():
        st = _get_store()
        status = st.get_status()
        if not status["active"]:
            return (
                render_template(
                    "error.html",
                    brand=brand,
                    title="Reviews Temporarily Paused",
                    message="এই মুহূর্তে এই QR কোডটি সাময়িকভাবে বন্ধ আছে। This review assistant is currently paused.",
                    show_google=False,
                    status_code=410,
                ),
                410,
            )

        raw_rid = (request.args.get("rid") or "").strip()
        lang = (request.args.get("lang") or "").strip()
        if lang not in ("en", "bn"):
            lang = ""
        dedup_key = ""
        if raw_rid:
            try:
                dedup_key = f"redirect:{uuid.UUID(raw_rid)}"
            except ValueError:
                dedup_key = ""

        if not _is_bot_request():
            st.record_event(
                "redirect",
                dedup_key=dedup_key,
                lang=lang,
                detail="Redirected to Google review page",
            )
        return redirect(brand["review_url"], code=302)

    # ------------------------------------------------------------------
    # Admin authentication & dashboard endpoints
    # ------------------------------------------------------------------

    @flask_app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        cfg = _get_settings()
        if not cfg.admin_configured:
            return (
                render_template(
                    "error.html",
                    brand=brand,
                    title="Admin Password Not Configured",
                    message="Set the ADMIN_PASSWORD environment variable (at least 12 characters) and restart or redeploy.",
                    show_google=False,
                    status_code=503,
                ),
                503,
            )

        if request.method == "GET":
            if _current_admin() is not None:
                return redirect(url_for("admin_dashboard"), code=303)
            return render_template("admin_login.html", brand=brand, error=None)

        if not is_same_origin(request, cfg):
            return render_template("admin_login.html", brand=brand, error="Invalid request origin."), 403

        st = _get_store()
        allowed, retry_after = st.check_rate_limit(
            f"login:{_client_ip()}",
            cfg.rate_limit_login_max,
            cfg.rate_limit_login_window,
        )
        if not allowed:
            return (
                render_template(
                    "admin_login.html",
                    brand=brand,
                    error=f"Too many sign-in attempts. Please wait {retry_after} seconds and try again.",
                ),
                429,
            )

        password = request.form.get("password", "")
        if not verify_password(password, cfg):
            return (
                render_template("admin_login.html", brand=brand, error="Incorrect password."),
                401,
            )

        token, _sess = create_session_token(cfg)
        resp = redirect(url_for("admin_dashboard"), code=303)
        set_session_cookie(resp, token, cfg)
        return resp

    @flask_app.post("/admin/logout")
    def admin_logout():
        cfg = _get_settings()
        sess = _current_admin()
        if sess is not None:
            if not is_same_origin(request, cfg) or not verify_csrf(request, sess):
                return jsonify({"error": "csrf_failed"}), 403
            _get_store().revoke_sessions_before(int(time.time()))
        resp = redirect(url_for("admin_login"), code=303)
        clear_session_cookie(resp, cfg)
        return resp

    @flask_app.get("/admin")
    def admin_dashboard():
        cfg = _get_settings()
        if not cfg.admin_configured:
            return (
                render_template(
                    "error.html",
                    brand=brand,
                    title="Admin Password Not Configured",
                    message="Set the ADMIN_PASSWORD environment variable (at least 12 characters) and restart or redeploy.",
                    show_google=False,
                    status_code=503,
                ),
                503,
            )
        sess = _current_admin()
        if sess is None:
            return redirect(url_for("admin_login"), code=303)

        dashboard = _get_store().get_dashboard()
        admin_cfg = {
            "csrf": sess.csrf,
            "customer_url": cfg.customer_url,
            "local_preview_url": f"{request.host_url.rstrip('/')}/r",
            "has_public_url": bool(cfg.public_origin),
            "raw_public_url_invalid": bool(cfg.raw_public_url and not cfg.public_origin),
            "backend": cfg.storage_backend,
            "campaign_id": cfg.campaign_id,
            "review_url": brand["review_url"],
            "profile_url": brand["profile_url"],
            "initial": dashboard,
        }
        return render_template(
            "admin.html",
            brand=brand,
            csrf_token=sess.csrf,
            customer_url=cfg.customer_url,
            dashboard=dashboard,
            admin_cfg=admin_cfg,
            promotions=promotions,
        )

    @flask_app.get("/admin/api/dashboard")
    def admin_api_dashboard():
        sess = _current_admin()
        if sess is None:
            return jsonify({"error": "unauthorized"}), 401
        data = _get_store().get_dashboard()
        cfg = _get_settings()
        data["customer_url"] = cfg.customer_url
        data["has_public_url"] = bool(cfg.public_origin)
        return jsonify(data), 200

    @flask_app.post("/admin/api/power")
    def admin_api_power():
        cfg = _get_settings()
        sess = _current_admin()
        if sess is None:
            return jsonify({"error": "unauthorized"}), 401
        if not is_same_origin(request, cfg) or not verify_csrf(request, sess):
            return jsonify({"error": "csrf_failed"}), 403
        payload = request.get_json(silent=True) or {}
        power = str(payload.get("power", "")).strip().lower()
        if power not in ("on", "off"):
            return jsonify({"error": "invalid_power_value"}), 400
        result = _get_store().set_power(power)
        return jsonify(result), 200

    @flask_app.post("/admin/api/starters")
    def admin_api_add_starter():
        cfg = _get_settings()
        sess = _current_admin()
        if sess is None:
            return jsonify({"error": "unauthorized"}), 401
        if not is_same_origin(request, cfg) or not verify_csrf(request, sess):
            return jsonify({"error": "csrf_failed"}), 403
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "invalid_json"}), 400

        raw_id = str(payload.get("id", "")).strip()
        if not raw_id:
            raw_id = f"custom-{uuid.uuid4().hex[:8]}"
        entry = {
            "id": raw_id,
            "en": str(payload.get("en", "")),
            "bn": str(payload.get("bn", "")),
        }
        try:
            saved = _get_store().add_custom_starter(entry)
        except DuplicateStarterError as exc:
            return jsonify({"error": "duplicate", "message": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": "validation_error", "message": str(exc)}), 400
        return jsonify({"ok": True, "entry": saved}), 201

    @flask_app.delete("/admin/api/starters/<entry_id>")
    def admin_api_delete_starter(entry_id: str):
        cfg = _get_settings()
        sess = _current_admin()
        if sess is None:
            return jsonify({"error": "unauthorized"}), 401
        if not is_same_origin(request, cfg) or not verify_csrf(request, sess):
            return jsonify({"error": "csrf_failed"}), 403
        try:
            _get_store().delete_custom_starter(entry_id)
        except KeyError:
            return jsonify({"error": "not_found", "message": "Only custom starters can be deleted."}), 404
        except StarterInUseError as exc:
            return jsonify({"error": "in_use", "message": str(exc)}), 409
        return jsonify({"ok": True}), 200

    @flask_app.get("/admin/qr.png")
    def admin_qr_png():
        cfg = _get_settings()
        if _current_admin() is None:
            return jsonify({"error": "unauthorized"}), 401
        if not cfg.customer_url or not _get_store().get_status()["active"]:
            return jsonify({"error": "qr_unavailable"}), 404
        data = render_qr_png(cfg.customer_url)
        headers = {}
        if request.args.get("download") == "1":
            headers["Content-Disposition"] = 'attachment; filename="Mallick-Jewellers-Amta-QR.png"'
        return Response(data, mimetype="image/png", headers=headers)

    @flask_app.get("/admin/qr.svg")
    def admin_qr_svg():
        cfg = _get_settings()
        if _current_admin() is None:
            return jsonify({"error": "unauthorized"}), 401
        if not cfg.customer_url or not _get_store().get_status()["active"]:
            return jsonify({"error": "qr_unavailable"}), 404
        data = render_qr_svg(cfg.customer_url)
        headers = {}
        if request.args.get("download") == "1":
            headers["Content-Disposition"] = 'attachment; filename="Mallick-Jewellers-Amta-QR.svg"'
        return Response(data, mimetype="image/svg+xml", headers=headers)

    return flask_app


# Module-level WSGI app used by Vercel Python runtime & gunicorn
app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
