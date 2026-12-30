"""Asking the reminders function for a test push.

The api function holds no private key (ground rule 7), so it cannot send one itself.
"""

from __future__ import annotations

import json
from typing import Any, Protocol


class TestPushLauncher(Protocol):
    __test__ = False  # not a pytest class

    def launch(self, *, member_id: str, subscription_id: str) -> None:
        """Start a test push. Raises when it could not be started."""
        ...


class LambdaTestPushLauncher:
    def __init__(self, function_name: str, *, client: Any = None) -> None:
        self._function_name = function_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3
            from botocore.config import Config

            # botocore's 60s defaults outlive the calling Lambda.
            self._client = boto3.client(
                "lambda",
                config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 2}),
            )
        return self._client

    def launch(self, *, member_id: str, subscription_id: str) -> None:
        self.client.invoke(
            FunctionName=self._function_name,
            InvocationType="Event",
            Payload=json.dumps(
                {"test": {"memberId": member_id, "subscriptionId": subscription_id}}
            ).encode(),
        )
