"""Credential-bearing edge commands.

Verifying credentials and probing a camera both require the actual password,
and the check has to happen on the edge node because the cloud cannot reach
the camera. That creates the one genuinely awkward problem in this feature:
a password has to travel from the installer's phone, through the cloud, to a
node on the customer's LAN — without ever being written down in plaintext.

How it is handled:

1. The password arrives over TLS and is immediately encrypted with the
   existing tenant-scoped AES-256-GCM ``CredentialCipher``.
2. Only the ciphertext goes into ``edge_commands.payload``. A database dump,
   a log line, or an operator reading the command queue sees nothing usable.
3. The command handed to the agent over the heartbeat carries a *reference*,
   not the secret.
4. The agent fetches the plaintext from ``GET /edge/commands/{id}/credentials``
   — authenticated with its node token, scoped to that one command, over TLS,
   and only while the command is live.

The alternative — putting the password directly in the heartbeat response —
would have been fewer lines and would have written plaintext secrets into
every request log and database backup along the way.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.core.exceptions import ValidationFailed
from app.core.logging import get_logger
from app.core.security import credential_cipher
from app.models.device import EdgeCommand, EdgeNode
from app.models.enums import EdgeCommandKind
from app.services.edge_commands import EdgeCommandService

log = get_logger(__name__)

# Short: a credentialled probe is an interactive action with an installer
# waiting. If it has not run in five minutes, the attempt is stale.
CREDENTIAL_COMMAND_TTL_S = 300


class DeviceProvisioningService:
    """Queues credentialled probe/verify/stream-test work on an edge node."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.commands = EdgeCommandService(db)

    async def queue_credentialled(
        self,
        *,
        node: EdgeNode,
        kind: EdgeCommandKind,
        ip: str,
        username: str,
        password: str,
        ports: dict[str, int] | None = None,
        probe_capabilities: bool = True,
        extra: dict[str, Any] | None = None,
        requested_by: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
    ) -> EdgeCommand:
        if not username:
            raise ValidationFailed(
                "A username is required to verify this device.",
                hints=["Most cameras ship with 'admin'. Check the label or the installer sheet."],
            )

        payload: dict[str, Any] = {
            "ip": ip,
            "username": username,
            # Encrypted at rest with the tenant's derived key. The agent
            # never receives this field.
            "password_enc": credential_cipher.encrypt(password, str(node.org_id)),
            "credentials_via": "fetch",
            "ports": ports,
            "probe_capabilities": probe_capabilities,
        }
        if extra:
            payload.update(extra)

        return await self.commands.enqueue(
            node=node,
            kind=kind,
            payload=payload,
            job_id=job_id,
            requested_by=requested_by,
            ttl_s=CREDENTIAL_COMMAND_TTL_S,
            # One attempt. Repeatedly retrying a rejected password against a
            # camera locks the account out on several brands.
            max_attempts=1,
        )

    @staticmethod
    def redact(payload: dict[str, Any] | None) -> dict[str, Any]:
        """Strip every credential field before a payload leaves the API."""
        clean = dict(payload or {})
        clean.pop("password_enc", None)
        clean.pop("password", None)
        if clean.get("username"):
            clean["username"] = str(clean["username"])[:64]
        return clean

    def reveal_for_node(self, cmd: EdgeCommand) -> dict[str, Any]:
        """Decrypt a command's credentials for the owning node.

        The caller must already have verified that the requesting node owns
        this command; this method only performs the decryption.
        """
        payload = cmd.payload or {}
        enc = payload.get("password_enc")
        if not enc:
            return {"username": payload.get("username") or "", "password": ""}
        try:
            password = credential_cipher.decrypt(enc, str(cmd.org_id))
        except Exception as exc:
            log.error("edge_credential_decrypt_failed", command_id=str(cmd.id), error=str(exc)[:120])
            raise ValidationFailed(
                "The stored credentials for this request could not be read. "
                "Start the verification again."
            ) from exc
        return {"username": payload.get("username") or "", "password": password}
