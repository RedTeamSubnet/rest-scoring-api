import threading
import time
import traceback
from abc import ABC, abstractmethod

from .config import ScoringApiMainConfig
from .logger import logger, setup_logger
from .router import app


class BaseScoringApi(ABC):
    def __init__(self):
        self.scoring_api_config = ScoringApiMainConfig()
        self.setup_logging()
        self.forward_thread: threading.Thread | None = None

    def setup_logging(self) -> None:
        setup_logger(app=app, level=self.scoring_api_config.LOGGING_LEVEL)
        logger.info(
            f"Starting scoring API: core={self.scoring_api_config.CORE_API.URL} "
            f"port={self.scoring_api_config.PORT} "
            f"poll_interval={self.scoring_api_config.POLL_INTERVAL}s"
        )

    def run(self) -> None:
        """Run scoring passes at the configured polling interval."""
        logger.info("Starting scoring API loop.")
        while True:
            if self.forward_thread is None or not self.forward_thread.is_alive():
                self.forward_thread = threading.Thread(
                    target=self._run_forward,
                    daemon=True,
                    name="scoring_api_forward_thread",
                )
                self.forward_thread.start()
                logger.info("Started new forward thread")
            time.sleep(self.scoring_api_config.POLL_INTERVAL)

    def _run_forward(self) -> None:
        """Run a single forward pass in a separate thread."""
        try:
            start_time = time.time()
            self.forward()
            elapsed = time.time() - start_time
            logger.info(f"Forward completed in {elapsed:.2f} seconds")
        except Exception:
            logger.error(f"Forward error: {traceback.format_exc()}")

    @abstractmethod
    def forward(self) -> None:
        pass
