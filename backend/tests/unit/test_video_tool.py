"""Tests for the video tool (app.tools.video): captions first, ASR fallback."""
import asyncio
import os
import sys
import types

from app.tools import video as video_tool

_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.000 align:start position:0%
<v Speaker>Hello</v> <c>world</c>

00:00:02.000 --> 00:00:04.000
Hello world

00:00:04.000 --> 00:00:06.000
second line
"""

_SRT = """1
00:00:01,000 --> 00:00:02,000
first cue

2
00:00:02,500 --> 00:00:03,500
second cue
"""


class TestVttToText:
    def test_strips_headers_timings_tags_and_dedupes(self):
        assert video_tool._vtt_to_text(_VTT) == "Hello world second line"

    def test_handles_srt(self):
        assert video_tool._vtt_to_text(_SRT) == "first cue second cue"


def test_execute_prefers_captions_over_asr(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=False):
            assert self.opts.get("skip_download") is True
            out = os.path.dirname(self.opts["outtmpl"])
            with open(os.path.join(out, "sub.en.vtt"), "w", encoding="utf-8") as fh:
                fh.write(_VTT)
            return {"title": "My Video"}

    monkeypatch.setitem(sys.modules, "yt_dlp", types.SimpleNamespace(YoutubeDL=FakeYDL))

    def no_asr(*a, **k):
        raise AssertionError("ASR must not run when captions exist")

    monkeypatch.setattr(video_tool, "_main_transcript", no_asr)

    ctx = types.SimpleNamespace(
        chat_request=types.SimpleNamespace(message="summarize https://youtu.be/dQw4w9WgXcQ")
    )
    res = asyncio.run(video_tool.execute(ctx))
    assert res.text == "Hello world second line"
    assert res.title == "My Video"
    assert res.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert ctx.transcript == "Hello world second line"
    assert ctx.transcript_title == "My Video"
    assert ctx.transcript_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
