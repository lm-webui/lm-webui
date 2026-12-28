"""Tests for the Tool Router (app.tools.router) and tool registry."""
import pytest

from app.modality.planner import ExecutionPlan, plan
from app.tools import registry as tool_registry
from app.tools.router import route


def _ids(requests):
    return [r.tool_id for r in requests]


class TestWebSearchRouting:
    def test_live_toggle_on_routes_search(self):
        reqs = route(message="what is the latest news about python 3.13?", web_search=True, live=True)
        assert _ids(reqs) == ["web_search"]

    def test_toggle_off_never_routes_search(self):
        assert route(message="what is the latest news?", web_search=False, live=True) == []

    def test_not_live_never_routes_search(self):
        assert route(message="hello", web_search=True, live=False) == []

    def test_disabled_web_search_not_routed(self, monkeypatch):
        monkeypatch.setattr("app.tools.router.is_enabled", lambda tool_id: tool_id != "web_search")
        assert route(message="latest news", web_search=True, live=True) == []

    def test_ambiguous_message_routes_only_the_first_non_video_url(self):
        reqs = route(
            message="compare https://example.com/a and https://example.com/b latest news",
            web_search=True, live=True)
        assert _ids(reqs) == ["url_fetch"]
        assert reqs[0].input["url"] == "https://example.com/a"


class TestUrlAndVideoRouting:
    def test_explicit_url_routes_url_fetch(self):
        reqs = route(message="analyze this article https://example.com/post.", web_search=True, live=True)
        assert _ids(reqs) == ["url_fetch"]
        assert reqs[0].input["url"] == "https://example.com/post"

    def test_youtube_url_routes_video(self):
        reqs = route(message="summarize https://www.youtube.com/watch?v=dQw4w9WgXcQ please")
        assert _ids(reqs) == ["video"]

    def test_unsupported_video_url_is_plain_url_fetch(self):
        reqs = route(message="watch https://vimeo.com/123456")
        assert _ids(reqs) == ["url_fetch"]

    def test_disabled_video_not_routed(self, monkeypatch):
        monkeypatch.setattr("app.tools.router.is_enabled", lambda tool_id: tool_id != "video")
        assert route(message="summarize https://youtu.be/dQw4w9WgXcQ") == []

    def test_disabled_url_fetch_not_routed(self, monkeypatch):
        monkeypatch.setattr("app.tools.router.is_enabled", lambda tool_id: tool_id != "url_fetch")
        assert route(message="read https://example.com/a") == []

    def test_video_with_live_cue_can_also_search(self):
        reqs = route(message="latest video https://youtu.be/dQw4w9WgXcQ", web_search=True, live=True)
        assert set(_ids(reqs)) == {"video", "web_search"}


class TestRegistry:
    def test_registered_tools_have_definitions(self):
        for tool_id in ("web_search", "url_fetch", "video"):
            tool = tool_registry.TOOLS.get(tool_id)
            assert tool is not None and tool.id == tool_id and tool.category

    def test_unknown_tool_lookup(self):
        assert tool_registry.TOOLS.get("browser") is None

    def test_tools_enabled_by_default(self):
        assert tool_registry.is_enabled("web_search") is True


class TestPlannerDelegation:
    def test_planner_sets_url_fetch_from_router(self):
        p = plan(message="explain https://example.com/article")
        assert isinstance(p, ExecutionPlan)
        assert p.url_fetch is True
        assert p.search is False

    def test_planner_keeps_video_transcribe(self):
        p = plan(message="summarize https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert p.transcribe is True

    def test_live_with_a_video_still_transcribes_and_searches(self):
        p = plan(message="latest news about https://youtu.be/dQw4w9WgXcQ", web_search=True)
        assert p.transcribe is True
        assert p.search is True

    def test_image_mode_with_url_is_diffusion_only(self):
        p = plan(message="make it look like https://example.com", image_mode=True)
        assert p.diffusion is True and p.url_fetch is False

    def test_generate_hint_with_url_is_diffusion_only(self):
        p = plan(message="generate an image of the site https://example.com")
        assert p.diffusion is True and p.url_fetch is False

    def test_doc_query_with_search_toggle_composes(self):
        doc = [{"filename": "report.pdf", "type": "file", "mime": "application/pdf"}]
        p = plan(message="what is the latest news in this document?", file_references=doc,
                 web_search=True)
        assert p.file_context is True
        assert p.search is True
        assert "latest" in p.tool_inputs["web_search"]["query"]

    def test_doc_with_explicit_url_does_both(self):
        doc = [{"filename": "report.pdf", "type": "file", "mime": "application/pdf"}]
        p = plan(message="compare this doc with https://example.com/article",
                 file_references=doc)
        assert p.file_context is True
        assert p.url_fetch is True

    def test_disabled_video_with_live_cue_still_searches(self, monkeypatch):
        monkeypatch.setattr("app.tools.router.is_enabled", lambda tool_id: tool_id != "video")
        p = plan(message="latest news about https://youtu.be/dQw4w9WgXcQ", web_search=True)
        assert p.transcribe is False
        assert p.search is True


class TestConfigDefaults:
    def test_tool_and_execution_defaults(self):
        from app.core.config_manager import AppConfig
        cfg = AppConfig()
        for t in ("web_search", "url_fetch", "video"):
            assert getattr(cfg.tools, t).enabled is True
        assert cfg.tools.video.max_filesize_mb == 100
        assert cfg.execution.default_timeout == 120.0
        assert cfg.execution.max_retries == 1

    def test_invalid_execution_timeout_rejected(self):
        from pydantic import ValidationError
        from app.core.config_manager import AppConfig
        with pytest.raises(ValidationError):
            AppConfig(execution={"default_timeout": 0})
