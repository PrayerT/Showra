import asyncio
import base64
import json
from contextlib import suppress
from uuid import uuid4

import websockets
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.contrib.auth import get_user_model

from domains.accounts.models import OrganizationMember

from .asr_ticket import decode_realtime_asr_ticket
from .models import AudioTranscript, CaptureSession

User = get_user_model()


class RealtimeASRConsumer(AsyncJsonWebsocketConsumer):
    """Authenticated relay from the mobile PCM stream to Qwen-ASR-Realtime."""

    async def connect(self):
        query = self._query_params()
        ticket = (query.get("ticket") or [""])[0]
        try:
            payload = decode_realtime_asr_ticket(ticket)
            session_id = str(self.scope["url_route"]["kwargs"]["session_id"])
            if payload["session_id"] != session_id:
                raise PermissionError
            self.session = await self._authorize(
                payload["user_id"],
                payload["organization_id"],
                session_id,
            )
        except Exception:
            await self.close(code=4401)
            return

        if not settings.DASHSCOPE_API_KEY:
            await self.accept()
            await self.send_json({"type": "error", "message": "实时语音服务尚未配置。"})
            await self.close(code=1011)
            return

        self.upstream = None
        self.receiver_task = None
        self.transcript_text = ""
        self.transcript_saved = False
        self.finishing = False
        try:
            self.upstream = await asyncio.wait_for(
                websockets.connect(
                    self._upstream_url(),
                    additional_headers={
                        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
                        "OpenAI-Beta": "realtime=v1",
                    },
                    open_timeout=10,
                    close_timeout=3,
                    max_size=2 * 1024 * 1024,
                ),
                timeout=12,
            )
            await self.upstream.send(
                json.dumps(
                    {
                        "event_id": f"event_{uuid4().hex}",
                        "type": "session.update",
                        "session": {
                            "modalities": ["text"],
                            "input_audio_format": "pcm",
                            "sample_rate": 16000,
                            "input_audio_transcription": {"language": "zh"},
                            "turn_detection": None,
                        },
                    }
                )
            )
            await self._wait_until_ready()
        except Exception:
            if self.upstream is not None:
                with suppress(Exception):
                    await self.upstream.close()
            await self.accept()
            await self.send_json(
                {"type": "error", "message": "暂时无法连接实时语音识别服务，请稍后重试。"}
            )
            await self.close(code=1011)
            return

        await self.accept()
        self.receiver_task = asyncio.create_task(self._receive_upstream())
        await self.send_json(
            {
                "type": "ready",
                "session_id": str(self.session.id),
                "provider": "dashscope",
                "model": settings.SHOWRA_ASR_MODEL,
            }
        )

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if self.upstream is None:
            return
        try:
            if bytes_data is not None:
                if self.finishing:
                    return
                await self.upstream.send(
                    json.dumps(
                        {
                            "event_id": f"event_{uuid4().hex}",
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(bytes_data).decode("ascii"),
                        }
                    )
                )
                return
            if text_data:
                message = json.loads(text_data)
                if message.get("type") == "stop" and not self.finishing:
                    self.finishing = True
                    await self.upstream.send(
                        json.dumps(
                            {
                                "event_id": f"event_{uuid4().hex}",
                                "type": "input_audio_buffer.commit",
                            }
                        )
                    )
                    await self.upstream.send(
                        json.dumps(
                            {
                                "event_id": f"event_{uuid4().hex}",
                                "type": "session.finish",
                            }
                        )
                    )
        except Exception:
            await self.send_json({"type": "error", "message": "语音数据发送失败，请重新录制。"})

    async def disconnect(self, close_code):
        if self.receiver_task is not None:
            self.receiver_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.receiver_task
        if self.upstream is not None:
            with suppress(Exception):
                await self.upstream.close()

    def _query_params(self):
        from urllib.parse import parse_qs

        return parse_qs(self.scope["query_string"].decode())

    def _upstream_url(self):
        model = settings.SHOWRA_ASR_MODEL
        if settings.DASHSCOPE_WORKSPACE_ID:
            return (
                f"wss://{settings.DASHSCOPE_WORKSPACE_ID}.{settings.DASHSCOPE_REGION}."
                f"maas.aliyuncs.com/api-ws/v1/realtime?model={model}"
            )
        return f"wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model={model}"

    async def _wait_until_ready(self):
        for _ in range(6):
            raw = await asyncio.wait_for(self.upstream.recv(), timeout=10)
            event = json.loads(raw)
            if event.get("type") == "session.updated":
                return
            if event.get("type") == "error":
                raise RuntimeError(event.get("error", {}).get("message", "ASR setup failed"))
        raise RuntimeError("ASR session did not become ready")

    async def _receive_upstream(self):
        try:
            async for raw in self.upstream:
                event = json.loads(raw)
                event_type = event.get("type")
                if event_type in {
                    "conversation.item.input_audio_transcription.text",
                    "conversation.item.input_audio_transcription.delta",
                }:
                    text = f"{event.get('text', '')}{event.get('stash', '')}"
                    if not text:
                        text = str(event.get("delta") or "")
                    if text:
                        self.transcript_text = text
                        await self.send_json({"type": "partial", "text": text, "is_final": False})
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    text = str(event.get("transcript") or "").strip()
                    if text:
                        self.transcript_text = text
                        transcript = await self._save_transcript_once(text)
                        await self.send_json(
                            {
                                "type": "final",
                                "text": text,
                                "transcript_id": str(transcript.id),
                                "is_final": True,
                            }
                        )
                elif event_type in {
                    "conversation.item.input_audio_transcription.failed",
                    "error",
                }:
                    detail = event.get("error") or {}
                    await self.send_json(
                        {
                            "type": "error",
                            "message": str(detail.get("message") or "实时语音识别失败。"),
                        }
                    )
                elif event_type == "session.finished":
                    if not self.transcript_text:
                        await self.send_json(
                            {"type": "empty", "message": "没有识别到清晰语音，请重新录制。"}
                        )
                    await self.close(code=1000)
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            with suppress(Exception):
                await self.send_json({"type": "error", "message": "实时语音连接中断，请重新录制。"})

    @database_sync_to_async
    def _authorize(self, user_id, organization_id, session_id):
        member = OrganizationMember.objects.filter(
            user_id=user_id,
            organization_id=organization_id,
            is_active=True,
        ).first()
        if member is None:
            raise PermissionError
        return CaptureSession.objects.get(id=session_id, organization_id=organization_id)

    @database_sync_to_async
    def _save_transcript_once(self, text):
        if self.transcript_saved:
            return AudioTranscript.objects.filter(
                session=self.session,
                text=text,
                is_final=True,
            ).latest("created_at")
        self.transcript_saved = True
        return AudioTranscript.objects.create(
            organization=self.session.organization,
            session=self.session,
            text=text,
            language="zh-CN",
            is_final=True,
        )
