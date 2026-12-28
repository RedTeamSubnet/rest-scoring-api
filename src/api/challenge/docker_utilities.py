"""Start, health-check and clean up the containers of one evaluation.

Generic Docker helpers live in ``api.utils.docker``; this module decides which
containers an evaluation needs and when.
"""

from __future__ import annotations

import logging
import time

from ..config.containers import containers_config
from ..utils import docker as docker_utils
from .context import EvaluationContext

logger = logging.getLogger(__name__)


class EvaluationContainers:
    """The challenge container and the miner container of one evaluation."""

    def __init__(self, ctx: EvaluationContext):
        self.ctx = ctx
        self.docker_client = docker_utils.create_docker_client()
        self.local_network = "redteam_local"
        self.challenge_container = None

    def start_challenge(self) -> None:
        """Start the challenge container on an isolated network and wait for health."""
        docker_utils.remove_container(
            client=self.docker_client,
            container_name=self.ctx.challenge_name,
            stop_timeout=10,
            force=True,
            remove_volumes=True,
        )
        docker_utils.create_network(
            client=self.docker_client,
            network_name=self.local_network,
            allow_internet=False,
        )
        self.challenge_container = docker_utils.run_container(
            client=self.docker_client,
            image=self.ctx.challenge_info["challenge_image"],
            detach=True,
            ports={
                f"{containers_config.CHALLENGE_DOCKER_PORT}/tcp": containers_config.CHALLENGE_DOCKER_PORT
            },
            **self.ctx.challenge_info.get("challenge_container_run_kwargs", {}),
        )
        logger.info(
            f"[CONTROLLER] Challenge container started: {self.challenge_container.status}"
        )
        protocol, ssl_verify = self.ctx.check_protocol(is_challenger=True)
        docker_utils.check_container_alive(
            container=self.challenge_container,
            health_port=containers_config.CHALLENGE_DOCKER_PORT,
            protocol=protocol,
            ssl_verify=ssl_verify,
        )

    def start_miner(self) -> None:
        """Start the miner image, record its IP, and wait for it to answer."""
        commit = self.ctx.miner_commit
        if not docker_utils.is_image_digest_format_valid(commit.docker_hub_id):
            raise ValueError("Invalid image format")

        docker_utils.remove_container_by_port(
            client=self.docker_client,
            port=containers_config.MINER_DOCKER_PORT,
        )
        logger.info(
            f"[CONTROLLER] Running miner {commit.miner_uid} - {commit.docker_hub_id}"
        )

        start_time = time.time()
        miner_docker_info = self.ctx.miners_docker_info.get(str(commit.miner_uid), {})
        miner_container = docker_utils.run_container(
            is_miner=True,
            client=self.docker_client,
            image=commit.docker_hub_id,
            detach=True,
            miner_docker_info=miner_docker_info,
            **self.ctx.challenge_info.get("miner_container_run_kwargs", {}),
        )
        miner_container.reload()
        network = miner_container.attrs["NetworkSettings"]["Networks"].get(
            self.local_network, None
        )
        self.ctx.miner_ip = network.get("IPAddress", None) if network else "localhost"

        protocol, ssl_verify = self.ctx.check_protocol(is_challenger=False)
        docker_utils.check_container_alive(
            container=miner_container,
            health_port=containers_config.MINER_DOCKER_PORT,
            protocol=protocol,
            ssl_verify=ssl_verify,
            timeout=self.ctx.challenge_info.get("docker_run_timeout", 600),
            start_time=start_time,
            ip=self.ctx.miner_ip,
        )

    def cleanup(self) -> None:
        docker_utils.remove_container_by_port(
            client=self.docker_client,
            port=containers_config.MINER_DOCKER_PORT,
        )
        docker_utils.clean_docker_resources(
            client=self.docker_client,
            remove_containers=True,
            remove_images=True,
        )
        logger.debug("[CONTROLLER] Challenge completed, cleaning up container")
        docker_utils.remove_container(
            client=self.docker_client,
            container_name=self.ctx.challenge_name,
            stop_timeout=10,
            force=True,
            remove_volumes=True,
        )
        docker_utils.clean_docker_resources(
            client=self.docker_client,
            remove_containers=True,
            remove_images=False,
        )


__all__ = ["EvaluationContainers"]
