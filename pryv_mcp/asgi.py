from __future__ import annotations

import uvicorn

from pryv_mcp.config import MCPConfig
from pryv_mcp.server import build_server


config = MCPConfig.from_env()
config.ensure_runtime_dirs()
server = build_server(config=config)
app = server.streamable_http_app()


def main() -> None:
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        proxy_headers=True,
        server_header=False,
    )


if __name__ == "__main__":
    main()
