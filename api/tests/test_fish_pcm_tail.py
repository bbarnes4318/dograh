"""Exercise the real service decoder with binary WebSocket events."""

from unittest.mock import AsyncMock, Mock

import msgpack
import pytest

from api.services.pipecat.fish_msgpack_shim import FishAudioTTSService


@pytest.mark.parametrize("size", [2, 320, 1024, 1026])
async def test_pcm_tail(size):
    service = FishAudioTTSService(api_key="test", output_format="pcm", sample_rate=8000)
    chunks = [bytes(2048), b"\x01\x02" * (size // 2)]

    async def wire():
        for chunk in chunks:
            yield msgpack.packb({"event": "audio", "audio": chunk})
        yield msgpack.packb({"event": "finish", "reason": "stop"})

    service._websocket = wire()
    service.get_active_audio_context_id = Mock(return_value="generation")
    service.append_to_audio_context = AsyncMock()
    service.stop_ttfb_metrics = AsyncMock()
    service.push_error = AsyncMock()
    await service._receive_messages()
    service.push_error.assert_not_awaited()
    assert [
        call.args[1].audio for call in service.append_to_audio_context.await_args_list
    ] == chunks


async def test_ari_flush_and_audio():
    from pipecat.frames.frames import InterruptionFrame, TTSAudioRawFrame

    from api.services.telephony.providers.ari.serializers import AsteriskFrameSerializer

    serializer = AsteriskFrameSerializer("test", "http://localhost", "test", "test")
    assert await serializer.serialize(InterruptionFrame()) is None
    await serializer.deserialize("MEDIA_START connection_id:test channel:test")
    assert await serializer.serialize(InterruptionFrame()) == "FLUSH_MEDIA"
    await serializer.deserialize('{"event":"MEDIA_START"}')
    assert (
        await serializer.serialize(InterruptionFrame()) == '{"command": "FLUSH_MEDIA"}'
    )
    output = await serializer.serialize(TTSAudioRawFrame(bytes(320), 8000, 1))
    assert len(output) == 160
