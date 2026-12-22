"""Handing an import to the worker (docs/IMPORT-CONTRACT.md § Worker).

Reading a year of school calendar takes minutes and an API request has 30 seconds, so
the job runs in its own function and the request only starts it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any, Protocol


class Launcher(Protocol):
    def launch(self, *, household_id: str, import_id: str) -> None:
        """Start the worker on a queued import. Raises when it could not be started."""
        ...


class LambdaLauncher:
    def __init__(self, function_name: str, *, client: Any = None) -> None:
        self._function_name = function_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            # botocore's 60s defaults outlive the calling Lambda, which would leave the
            # import `queued` with nobody told that the start failed.
            self._client = boto3.client(
                "lambda",
                config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 2}),
            )
        return self._client

    def launch(self, *, household_id: str, import_id: str) -> None:
        self.client.invoke(
            FunctionName=self._function_name,
            InvocationType="Event",
            Payload=json.dumps({"householdId": household_id, "importId": import_id}).encode(),
        )


class LocalLauncher:
    """Runs the worker in this process: inline for tests, in a thread for the dev server,
    where the phone should see the import go through its states."""

    def __init__(self, run: Callable[[str, str], object], *, background: bool = False) -> None:
        self._run = run
        self._background = background

    def launch(self, *, household_id: str, import_id: str) -> None:
        if self._background:
            threading.Thread(target=self._run, args=(household_id, import_id), daemon=True).start()
        else:
            self._run(household_id, import_id)
