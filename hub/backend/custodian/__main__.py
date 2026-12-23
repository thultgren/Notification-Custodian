import logging

import uvicorn

from .app import create_app
from .config import Settings
from .protocol import MAX_MESSAGE_BYTES


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # httpx logs full URLs, and webhook URLs often hold secrets.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings()
    proxies = [x.strip() for x in settings.trusted_proxies.split(",") if x.strip()]
    uvicorn.run(
        create_app(settings), host=settings.host, port=settings.port, proxy_headers=bool(proxies),
        forwarded_allow_ips=proxies, ws_max_size=MAX_MESSAGE_BYTES, access_log=False, server_header=False,
        timeout_graceful_shutdown=5,
    )  # fmt: skip


if __name__ == "__main__":
    main()
