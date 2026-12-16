"""Make pipecat's Fish Audio TTS importable inside the stock dograh-api image.

Mounted at ``/app/api/services/pipecat/fish_msgpack_shim.py``.

Why this exists
---------------
``pipecat.services.fish.tts`` imports ``ormsgpack`` at module scope. The
published ``dograhai/dograh-api`` image installs pipecat *without* the
``[fish]`` extra (see dograh's ``api/Dockerfile``: the extras list stops at
``smallest``), so ``ormsgpack`` is not in the venv and that import raises
``ImportError`` before the service class is ever reachable.

The module itself IS in the image — extras only pull wheels, they don't strip
source — so the single missing piece is the msgpack codec.

``msgpack`` is already pinned in dograh's ``api/requirements.txt``
(``msgpack==1.1.2``) and, for every message shape on Fish's wire protocol
(start / text / flush / stop / audio / finish), produces byte-identical output:

    msgpack.packb(obj, use_bin_type=True) == ormsgpack.packb(obj)

so we register a thin shim under the name ``ormsgpack`` before importing
pipecat's service. That keeps Fish Audio a pure volume-mount patch — no image
rebuild, no extra wheel in the container, nothing to redo on the next
``docker compose pull``.

If the real ``ormsgpack`` is present (someone rebuilt the image with
``pipecat[fish]``), it wins and the shim is never installed.
"""

from __future__ import annotations

import sys
import types

SHIM_MARKER = "HOPWHISTLE_FISH_TTS_V1"


def _install_ormsgpack_shim() -> str:
    """Ensure ``sys.modules['ormsgpack']`` exists. Returns the backend used."""
    if "ormsgpack" in sys.modules:
        return "preexisting"

    try:
        import ormsgpack  # noqa: F401

        return "ormsgpack"
    except ModuleNotFoundError:
        pass

    import msgpack

    shim = types.ModuleType("ormsgpack")
    shim.__doc__ = f"msgpack-backed ormsgpack stand-in ({SHIM_MARKER})."
    shim.HOPWHISTLE_FISH_SHIM = True  # type: ignore[attr-defined]

    def packb(obj, *, default=None, option=None):  # noqa: ANN001, ANN202
        # use_bin_type=True is msgpack 1.x's default and matches ormsgpack's
        # str/bin encoding exactly. Stated explicitly so a future msgpack
        # default flip can't silently change the wire format.
        return msgpack.packb(obj, use_bin_type=True, default=default)

    def unpackb(data, *, ext_hook=None, option=None):  # noqa: ANN001, ANN202
        # raw=False decodes msgpack str -> Python str (ormsgpack's behaviour);
        # audio payloads arrive as msgpack bin and stay bytes either way.
        return msgpack.unpackb(data, raw=False, strict_map_key=False)

    shim.packb = packb  # type: ignore[attr-defined]
    shim.unpackb = unpackb  # type: ignore[attr-defined]

    sys.modules["ormsgpack"] = shim
    return "msgpack-shim"


MSGPACK_BACKEND = _install_ormsgpack_shim()

# Import only after the shim is registered.
from pipecat.services.fish.tts import FishAudioTTSService as _FishAudioTTSService  # noqa: E402
from pipecat.services.fish.tts import FishAudioTTSSettings

__all__ = [
    "FishAudioTTSService",
    "FishAudioTTSSettings",
    "MSGPACK_BACKEND",
    "SHIM_MARKER",
]


class FishAudioTTSService(_FishAudioTTSService):
    """Keep the entire decoded PCM payload, including sub-1025 byte tails."""

    async def _receive_messages(self):
        import msgpack
        from loguru import logger

        from pipecat.frames.frames import TTSAudioRawFrame

        socket = self._get_websocket()
        async for packet in socket:
            if socket is not self._websocket:
                return
            if not isinstance(packet, bytes):
                continue
            try:
                message = msgpack.unpackb(packet, raw=False)
                event = message.get("event")
                if event == "finish":
                    if message.get("reason") == "error":
                        await self.push_error(error_msg="Fish Audio synthesis failed")
                    else:
                        logger.info(f"fish finish service={self.id}")
                elif event == "audio":
                    # MessagePack framing is already removed by unpackb.
                    audio = message.get("audio")
                    context_id = self.get_active_audio_context_id()
                    if not context_id or not isinstance(audio, bytes) or not audio:
                        continue
                    await self.append_to_audio_context(
                        context_id,
                        TTSAudioRawFrame(
                            audio, self.sample_rate, 1, context_id=context_id
                        ),
                    )
                    await self.stop_ttfb_metrics()
            except Exception as exc:
                await self.push_error(
                    error_msg="Fish Audio receive error", exception=exc
                )

    async def run_tts(self, text, context_id):
        from loguru import logger

        logger.info(
            f"fish submit service={self.id} tts={context_id} chars={len(text)} "
            f"ends_question={text.rstrip().endswith(('?', '？'))} rate={self.sample_rate}"
        )
        async for frame in super().run_tts(text, context_id):
            yield frame
