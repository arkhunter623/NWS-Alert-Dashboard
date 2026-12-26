#!/usr/bin/env python3
#
# NWS Alert Dashboard
# Copyright (C) 2026 Rob Wolff <rob@borked.io>
# Licensed under the GNU General Public License v3.0 or later.
#
"""Offline-capable local LAN Speech-to-Text client for NOAA Weather Radio WAVs.

Supports two self-hosted local network providers (zero cloud/internet needed):
  1. `wyoming`     — Home Assistant / Rhasspy Wyoming TCP protocol (default port
                     10300, e.g. `rhasspy/wyoming-whisper` or
                     `lscr.io/linuxserver/faster-whisper`). Implemented with
                     pure Python stdlib `socket` + `wave`.
  2. `openai_http` — Any local OpenAI-compatible `/v1/audio/transcriptions`
                     endpoint (e.g. Speaches / `faster-whisper-server`, LocalAI).
"""
import json
import os
import socket
import sys
import wave
from typing import Optional

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config


class STTError(Exception):
    """Raised when local LAN speech-to-text fails."""


def is_enabled() -> bool:
    return config.env_bool('RADIO_STT_ENABLED', False)


def _send_wyoming_event(sock: socket.socket, event_type: str,
                        data: Optional[dict] = None, payload: bytes = b''):
    header: dict = {'type': event_type, 'data': data or {}}
    if payload:
        header['payload_length'] = len(payload)
    line = (json.dumps(header, separators=(',', ':')) + '\n').encode('utf-8')
    sock.sendall(line)
    if payload:
        sock.sendall(payload)


def _recv_exact(rfile, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = rfile.read(n - len(buf))
        if not chunk:
            raise STTError('Unexpected EOF from Wyoming STT server.')
        buf.extend(chunk)
    return bytes(buf)


def _read_wyoming_event(rfile) -> tuple[str, dict, bytes]:
    line = rfile.readline()
    if not line:
        raise STTError('Wyoming STT server closed connection before returning transcript.')
    try:
        hdr = json.loads(line.decode('utf-8'))
    except ValueError as e:
        raise STTError(f'Invalid JSON header from Wyoming server: {e}') from e

    data = dict(hdr.get('data') or {})
    data_len = int(hdr.get('data_length') or 0)
    if data_len > 0:
        extra_bytes = _recv_exact(rfile, data_len)
        try:
            data.update(json.loads(extra_bytes.decode('utf-8')))
        except ValueError:
            pass

    payload_len = int(hdr.get('payload_length') or 0)
    payload = _recv_exact(rfile, payload_len) if payload_len > 0 else b''
    return str(hdr.get('type') or ''), data, payload


def transcribe_wyoming(wav_path: str, host: str, port: int,
                       language: str = 'en', timeout: float = 90.0) -> str:
    """Stream a WAV file over TCP to a Wyoming Faster-Whisper server and return text."""
    with wave.open(wav_path, 'rb') as wf:
        rate = wf.getframerate()
        width = wf.getsampwidth()
        channels = wf.getnchannels()
        pcm_frames = wf.readframes(wf.getnframes())

    if not pcm_frames:
        return ''

    with socket.create_connection((host, port), timeout=min(timeout, 15.0)) as sock:
        sock.settimeout(timeout)
        t_data = {'language': language} if language else {}
        _send_wyoming_event(sock, 'transcribe', t_data)
        audio_meta = {'rate': rate, 'width': width, 'channels': channels}
        _send_wyoming_event(sock, 'audio-start', audio_meta)

        chunk_bytes = 8192
        for offset in range(0, len(pcm_frames), chunk_bytes):
            _send_wyoming_event(
                sock, 'audio-chunk', audio_meta, pcm_frames[offset:offset + chunk_bytes]
            )
        _send_wyoming_event(sock, 'audio-stop', {})

        rfile = sock.makefile('rb')
        try:
            for _ in range(32):
                ev_type, ev_data, _ = _read_wyoming_event(rfile)
                if ev_type == 'transcript':
                    return str(ev_data.get('text') or '').strip()
                if ev_type == 'error':
                    raise STTError(str(ev_data.get('text') or ev_data))
        finally:
            rfile.close()

    raise STTError('Wyoming STT stream ended without a transcript event.')


def transcribe_openai_http(wav_path: str, url: str, model: str = '',
                           api_key: str = '', language: str = 'en',
                           timeout: float = 90.0) -> str:
    """POST a WAV file to a local OpenAI-compatible `/v1/audio/transcriptions` server."""
    if not url:
        raise STTError('RADIO_STT_HTTP_URL is empty.')
    headers = {'Accept': 'application/json'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    form_data = {'response_format': 'json'}
    if model:
        form_data['model'] = model
    if language:
        form_data['language'] = language

    with open(wav_path, 'rb') as f:
        resp = requests.post(
            url,
            headers=headers,
            data=form_data,
            files={'file': (os.path.basename(wav_path), f, 'audio/wav')},
            timeout=timeout,
        )
    if not resp.ok:
        raise STTError(f'HTTP {resp.status_code}: {resp.text[:200]}')

    try:
        body = resp.json()
        return str(body.get('text') or '').strip()
    except ValueError:
        return resp.text.strip()


def transcribe(wav_path: str) -> str:
    """Transcribe `wav_path` using the configured local LAN STT provider."""
    provider = config.env('RADIO_STT_PROVIDER', 'wyoming').strip().lower()
    lang = config.env('RADIO_STT_LANGUAGE', 'en').strip()
    timeout = config.env_float('RADIO_STT_TIMEOUT_SECS', 90.0)

    if provider == 'openai_http':
        return transcribe_openai_http(
            wav_path=wav_path,
            url=config.env('RADIO_STT_HTTP_URL', 'http://whisper:8000/v1/audio/transcriptions').strip(),
            model=config.env('RADIO_STT_HTTP_MODEL', 'Systran/faster-whisper-base.en').strip(),
            api_key=config.env('RADIO_STT_HTTP_KEY', '').strip(),
            language=lang,
            timeout=timeout,
        )

    host = config.env('RADIO_STT_WYOMING_HOST', 'wyoming-whisper').strip()
    port = config.env_int('RADIO_STT_WYOMING_PORT', 10300)
    if not host:
        raise STTError('RADIO_STT_WYOMING_HOST is empty.')
    return transcribe_wyoming(wav_path, host=host, port=port,
                              language=lang, timeout=timeout)
