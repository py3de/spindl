"""python -m services.mock_erp [--port 8070]"""
import argparse

import uvicorn

ap = argparse.ArgumentParser(description="Run the mock ERP/PLM API (synthetic demo data)")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8070)
a = ap.parse_args()
uvicorn.run("services.mock_erp.app:app", host=a.host, port=a.port)
