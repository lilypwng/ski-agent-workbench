from __future__ import annotations

import os
import uvicorn


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run("backend.main:app", host=host, port=port)


if __name__ == "__main__":
    main()
