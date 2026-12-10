"""
Точка входа. Запуск:  python run.py

Поддерживаемый запуск: один worker; APP_RELOAD=1 только для разработки.
"""
import argparse

import uvicorn

from scripts.check_python import check_python

from app.config import APP_HOST, APP_PORT, APP_RELOAD


def main(argv=None):
    check_python()
    parser=argparse.ArgumentParser(description="Schedule API: one worker, local SQLite")
    parser.add_argument("--production",action="store_true",help="Disable development reload regardless of APP_RELOAD")
    args=parser.parse_args(argv)
    print(f"\n  Swagger UI:  http://localhost:{APP_PORT}/docs")
    print(f"  ReDoc:       http://localhost:{APP_PORT}/redoc")
    print(f"  OpenAPI:     http://localhost:{APP_PORT}/openapi.json\n")
    uvicorn.run(
        "app.api:app",
        host=APP_HOST,
        port=APP_PORT,
        reload=False if args.production else APP_RELOAD,
        workers=1,
        access_log=False,  # Structured request_finished logs replace query-bearing access logs.
    )


if __name__ == "__main__":
    main()
