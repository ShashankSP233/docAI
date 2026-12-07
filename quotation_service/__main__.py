"""Entry point:  python -m quotation_service"""

from __future__ import annotations

import logging
import os
import sys

from .config import ConfigError, Settings, load_env_file


def main() -> int:
    load_env_file(os.environ.get("QUOTATION_SERVICE_ENV_FILE", ".env"))
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    log = logging.getLogger("quotation_service")
    for note in settings.startup_warnings():
        log.warning(note)

    from waitress import serve

    from .app import create_app

    app = create_app(settings)
    log.info("Quotation extraction service v1 listening on %s:%s (model %s, concurrency %s)",
             settings.host, settings.port, settings.model, settings.max_concurrency)
    serve(
        app,
        host=settings.host,
        port=settings.port,
        threads=settings.max_concurrency + 4,       # spare threads keep /v1/health responsive
        channel_timeout=int(settings.queue_wait_s + settings.request_timeout_s) + 60,
        max_request_body_size=settings.max_upload_bytes + 1024 * 1024,
        ident="quotation-service",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
