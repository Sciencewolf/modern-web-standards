"""Pi Drive: a Level 3 RESTful file storage API (HAL, Basic auth, problem details)."""

from __future__ import annotations

import logging

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db
from .auth import build_accounts
from .config import Config
from .hooks import register_hooks
from .httputil import PiResponse
from .limits import limiter
from .problems import register_error_handlers
from .storage import MetadataPathConverter


def create_app(config: Config | None = None) -> Flask:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = config or Config.from_env()

    # No Flask static folder and no secret key: the API has no cookies and no sessions.
    app = Flask(__name__, static_folder=None)
    app.response_class = PiResponse
    app.config.update(
        TESTING=config.testing,
        MAX_CONTENT_LENGTH=config.max_upload_mb * 1024 * 1024,
        JSON_SORT_KEYS=False,
    )
    if config.trust_proxy:
        app.wsgi_app = ProxyFix(
            app.wsgi_app, x_for=config.trust_proxy, x_proto=config.trust_proxy, x_host=config.trust_proxy
        )

    config.data_dir.mkdir(parents=True, exist_ok=True)
    (config.data_dir / config.guest_folder).mkdir(exist_ok=True)
    (config.data_dir / ".trash").mkdir(exist_ok=True)
    db.init_db(config.db_path)

    app.extensions["pidrive"] = {"config": config, "accounts": build_accounts(config)}

    register_hooks(app)
    register_error_handlers(app)
    app.teardown_appcontext(db.close_db)

    app.url_map.converters["meta"] = MetadataPathConverter

    limiter.init_app(app)

    from .api import docs, files, folders, root, shares, trash

    app.register_blueprint(root.bp)
    app.register_blueprint(folders.bp)
    app.register_blueprint(files.bp)
    app.register_blueprint(shares.bp)
    app.register_blueprint(trash.bp)
    app.register_blueprint(docs.bp)
    return app
