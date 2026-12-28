import os
import uvicorn
from fastapi import FastAPI

from .logger import logger

app = FastAPI()


@app.get("/ping")
def ping():
    return {"status": "ok", "process_id": os.getpid()}


def start_ping_server(port: int = 8000):
    logger.info(f"Starting ping server on port {port}")
    # Uvicorn must not install its own handlers: our logger intercepts its records
    # and the logger middleware writes the access log.
    uvicorn.run(app, host="0.0.0.0", port=port, log_config=None, access_log=False)
