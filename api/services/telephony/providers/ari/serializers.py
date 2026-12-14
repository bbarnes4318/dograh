"""ARI media control for Asterisk chan_websocket."""

import json

from pipecat.frames.frames import InterruptionFrame
from pipecat.serializers.asterisk import AsteriskFrameSerializer as _Serializer


class AsteriskFrameSerializer(_Serializer):
    """Flush already-sent media using the format announced by MEDIA_START."""

    _flush_command: str | None = None

    async def deserialize(self, data):
        if isinstance(data, str):
            if data.split(maxsplit=1)[:1] == ["MEDIA_START"]:
                self._flush_command = "FLUSH_MEDIA"
                return None
            if data.lstrip().startswith("{"):
                try:
                    message = json.loads(data)
                except json.JSONDecodeError:
                    return None
                if message.get("event") == "MEDIA_START":
                    self._flush_command = json.dumps({"command": "FLUSH_MEDIA"})
                    return None
        return await super().deserialize(data)

    async def serialize(self, frame):
        if isinstance(frame, InterruptionFrame):
            return self._flush_command
        return await super().serialize(frame)
