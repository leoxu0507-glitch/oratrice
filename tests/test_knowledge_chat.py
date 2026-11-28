from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
import yaml

from core.application import build_application
from oratrice_api.app import create_api
from providers.base import ChatResponse
from router import RouteDecision


QUESTION = "蓝桦项目的验收窗口是多少？"
INSUFFICIENT = "所选资料中未找到依据。"


class RecordingRouter:
    def __init__(self):
        self.calls = []
        self.model = "gpt_oss"

    def route(self, request):
        self.calls.append(request)
        return RouteDecision(model=self.model, provider="gateway", reason="test")


class RecordingModel:
    def __init__(self, answer):
        self.calls = []
        self.answer = answer

    def chat(self, request):
        self.calls.append(request)
        return ChatResponse(content=self.answer, finish_reason="stop", metadata={"sources": ["untrusted"]})


@pytest.fixture
def configured(tmp_path):
    for folder, text in (
        ("甲组", "# 甲组\n\n蓝桦项目的验收窗口为 17 分钟。\n"),
        ("乙组", "# 乙组\n\n说明\n\n白栎项目的验收窗口为 29 分钟。\n"),
    ):
        directory = tmp_path / "docs" / folder
        directory.mkdir(parents=True)
        (directory / "交接.md").write_text(text, encoding="utf-8")
    config = {
        "version": 1,
        "providers": {
            "direct": {"type": "llama_cpp", "base_url": "http://127.0.0.1:8080/v1"},
            "gateway": {"type": "litellm_gateway", "base_url": "http://127.0.0.1:4000/v1"},
        },
        "models": {"gpt": {"provider": "direct", "alias": "gpt-oss", "gateway_alias": "gpt_oss"}},
        "routes": {"route.default": {"model": "gpt", "provider": "gateway", "policy": "local"}},
        "policies": {"local": {"require_local": True, "allow_cloud": False}},
        "knowledge_base": {"root": "docs", "files": [
            {"id": "a", "path": "甲组/交接.md"}, {"id": "b", "path": "乙组/交接.md"},
        ]},
    }
    path = tmp_path / "profile.yaml"
    router = RecordingRouter()
    local = RecordingModel("17 分钟。[1]")
    gateway = RecordingModel("ordinary reply")

    def build(**options):
        path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
        app = build_application(
            config_path=path, router=router, provider_instances={"direct": local, "gateway": gateway},
            auto_start=False,
        )
        return TestClient(create_api(application=app, **options))

    return SimpleNamespace(build=build, router=router, local=local, gateway=gateway, config=config, root=tmp_path)


def test_selected_excerpt_reaches_only_local_gpt_and_original_question_reaches_router(configured):
    with configured.build() as client:
        listed = client.get("/knowledge/files")
        assert listed.json() == {"enabled": True, "files": [
            {"id": "a", "path": "甲组/交接.md"}, {"id": "b", "path": "乙组/交接.md"},
        ]}
        response = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]})
        ordinary = client.post("/chat", json={"message": "ordinary question", "history": []})

    assert response.status_code == 200, response.json()
    assert response.json()["metadata"] == {"citation_status": "verified", "sources": [
        {"id": 1, "path": "甲组/交接.md", "line_start": 3, "line_end": 3,
         "excerpt": "蓝桦项目的验收窗口为 17 分钟。"},
    ]}
    assert configured.router.calls[0].message == QUESTION
    assert configured.router.calls[0].model == "gpt_oss"
    assert configured.router.calls[0].provider == "gateway"
    (request,) = configured.local.calls
    assert request.model == "gpt-oss"
    assert request.max_tokens == 256
    assert [turn.role for turn in request.messages] == ["system", "user"]
    assert "17 分钟" in request.messages[-1].content
    assert "29 分钟" not in request.messages[-1].content
    assert ordinary.json()["content"] == "ordinary reply"
    assert len(configured.gateway.calls) == 1


def test_related_wrong_document_can_return_no_evidence_and_a_changed_file_is_reread(configured):
    with configured.build() as client:
        configured.local.answer = INSUFFICIENT
        response = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["b"]})
        assert response.json()["metadata"] == {"citation_status": "no_evidence", "sources": []}
        assert "29 分钟" in configured.local.calls[0].messages[-1].content
        before = len(configured.local.calls)
        unseen = client.post("/chat", json={"message": "xylophone", "knowledge_file_ids": ["a"]})
        assert unseen.json()["content"] == INSUFFICIENT
        assert len(configured.local.calls) == before
        file_path = configured.root / "docs/甲组/交接.md"
        file_path.write_text("\n\n蓝桦项目的验收窗口为 23 分钟。", encoding="utf-8")
        configured.local.answer = "23 分钟。[1]"
        changed = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]})
        assert "23 分钟" in changed.json()["metadata"]["sources"][0]["excerpt"]


def test_each_fact_can_reference_a_different_file_with_the_same_name(configured):
    configured.local.answer = "蓝桦 17 分钟。[1] 白栎 29 分钟。[2]"
    with configured.build() as client:
        response = client.post("/chat", json={
            "message": "蓝桦项目和白栎项目的验收窗口各是多少？", "knowledge_file_ids": ["b", "a"],
        })
    sources = response.json()["metadata"]["sources"]
    assert [(item["id"], item["path"], item["line_start"]) for item in sources] == [
        (1, "甲组/交接.md", 3), (2, "乙组/交接.md", 5),
    ]


@pytest.mark.parametrize("answer", [
    "蓝桦项目的验收窗口为 17 分钟。[1]\n负责人是李青。",
    "蓝桦项目的验收窗口为 17 分钟。[1] White oak's window is 29 minutes.",
    "White oak's window is 29 minutes. 蓝桦项目的验收窗口为 17 分钟。[1]",
    "蓝桦项目的验收窗口为 17 分钟。[1]\n白栎项目的验收窗口为 29 分钟。",
    "白栎项目的验收窗口为 29 分钟。\n蓝桦项目的验收窗口为 17 分钟。[1]",
    "蓝桦项目的验收窗口为 17 分钟。[1]\n此外，这个结论无需核实。",
])
def test_every_fact_needs_a_valid_citation(configured, answer):
    configured.local.answer = answer
    with configured.build() as client:
        response = client.post("/chat", json={
            "message": "蓝桦和白栎项目的验收窗口各是多少？",
            "knowledge_file_ids": ["a", "b"],
        })

    assert response.status_code == 200, response.json()
    assert response.json()["metadata"] == {"citation_status": "unverified", "sources": []}


@pytest.mark.parametrize("answer", [
    "蓝桦项目的验收窗口为 17.0 分钟【1】。白栎项目的验收窗口为 29.0 分钟。[2]",
    "- Blue oak's window is 17.0 minutes.[1]\n- White oak's window is 29.0 minutes［2］.",
    "1. Blue oak's window is 17 minutes [1].\n2. White oak's window is 29 minutes [2].\u3000",
])
def test_each_cited_fact_remains_verified_across_punctuation_and_lists(configured, answer):
    configured.local.answer = answer
    with configured.build() as client:
        response = client.post("/chat", json={
            "message": "蓝桦项目和白栎项目的验收窗口各是多少？",
            "knowledge_file_ids": ["a", "b"],
        })

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["metadata"]["citation_status"] == "verified"
    assert [source["path"] for source in payload["metadata"]["sources"]] == [
        "甲组/交接.md", "乙组/交接.md",
    ]


@pytest.mark.parametrize("answer", [
    "蓝桦项目的验收窗口为 17 分钟[1]，White oak's window is 29 minutes.",
    "White oak's window is 29 minutes; 蓝桦项目的验收窗口为 17 分钟。[1]",
    "蓝桦项目的验收窗口为 17 分钟[9]，White oak's window is 29 minutes[2].",
    "蓝桦17分钟[1]，负责人是李青，白栎29分钟[2]。",
])
def test_compound_bilingual_claims_require_a_valid_citation_for_each_clause(configured, answer):
    configured.local.answer = answer
    with configured.build() as client:
        response = client.post("/chat", json={
            "message": "蓝桦项目和白栎项目的验收窗口各是多少？",
            "knowledge_file_ids": ["a", "b"],
        })

    assert response.status_code == 200, response.json()
    assert response.json()["metadata"] == {"citation_status": "unverified", "sources": []}


@pytest.mark.parametrize(("answer", "expected_paths"), [
    (
        "蓝桦项目的验收窗口是“17 分钟”[1]。White oak's window is \"29 minutes\"[2].",
        ["甲组/交接.md", "乙组/交接.md"],
    ),
    (
        "Dr. Lee says the blue oak window is approx. 17 minutes, e.g. about 17 minutes [1].",
        ["甲组/交接.md"],
    ),
    (
        "Blue oak window is 1,020 seconds ([1]); white oak window is 1,740 seconds ([2]).",
        ["甲组/交接.md", "乙组/交接.md"],
    ),
    (
        "蓝桦项目的验收窗口为 17 分钟[1]；White oak's window is 29 minutes[2].",
        ["甲组/交接.md", "乙组/交接.md"],
    ),
    (
        "1.蓝桦项目的验收窗口为 17 分钟[1]\n2.White oak's window is 29 minutes[2]",
        ["甲组/交接.md", "乙组/交接.md"],
    ),
    (
        "“蓝桦项目的验收窗口为 17 分钟。”[1] White oak's window is 29 minutes[2].",
        ["甲组/交接.md", "乙组/交接.md"],
    ),
])
def test_citations_support_quotes_abbreviations_parentheses_and_clause_lists(
    configured, answer, expected_paths
):
    configured.local.answer = answer
    with configured.build() as client:
        response = client.post("/chat", json={
            "message": "蓝桦项目和白栎项目的验收窗口各是多少？",
            "knowledge_file_ids": ["a", "b"],
        })

    assert response.status_code == 200, response.json()
    payload = response.json()
    assert payload["metadata"]["citation_status"] == "verified"
    assert [source["path"] for source in payload["metadata"]["sources"]] == expected_paths


@pytest.mark.parametrize("answer", ["17 分钟。", "17 分钟。[9]", "17 分钟。[1] [1, 2]"])
def test_unverified_citations_never_return_source_metadata(configured, answer):
    configured.local.answer = answer
    with configured.build() as client:
        response = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]})
    assert response.json()["metadata"] == {"citation_status": "unverified", "sources": []}


@pytest.mark.parametrize(("citation", "status"), [("【1】", "verified"), ("［1］", "verified"), ("【9】", "unverified")])
def test_cjk_brackets_resolve_only_valid_source_ids(configured, citation, status):
    configured.local.answer = "17 分钟。" + citation
    with configured.build() as client:
        reply = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]}).json()
    assert reply["metadata"]["citation_status"] == status
    if status == "verified":
        assert reply["content"] == "17 分钟。[1]"
        assert reply["metadata"]["sources"][0]["path"] == "甲组/交接.md"
    else:
        assert reply["metadata"]["sources"] == []


def test_invalid_inputs_and_context_limit_stop_before_model_and_release_admission(configured):
    with configured.build(chat_settings={"max_context_bytes": 600}) as client:
        file_path = configured.root / "docs/甲组/交接.md"
        file_path.write_text("蓝桦项目的验收窗口" + "原文" * 1000, encoding="utf-8")
        base = {"message": QUESTION}
        for body, code in (
            ({"knowledge_file_ids": []}, "knowledge_invalid_files"),
            ({"knowledge_file_ids": ["unknown"]}, "knowledge_invalid_files"),
            ({"knowledge_file_ids": ["a"], "metadata": {"allow_cloud": True}}, "knowledge_invalid_request"),
            ({"knowledge_file_ids": ["a"], "history": [
                {"role": "user", "content": "earlier"}, {"role": "assistant", "content": "previous"},
            ]}, "knowledge_invalid_request"),
            ({"knowledge_file_ids": ["a"]}, "knowledge_context_limit"),
        ):
            response = client.post("/chat", json={**base, **body})
            assert response.status_code == 422 and response.json()["error"]["code"] == code
        file_path.unlink()
        missing = client.post("/chat", json={**base, "knowledge_file_ids": ["a"]})
        assert missing.json()["error"]["code"] == "knowledge_file_unavailable"
        streaming = client.post("/chat/stream", json={**base, "knowledge_file_ids": ["a"]})
        assert streaming.json()["error"]["code"] == "knowledge_stream_unsupported"
        assert client.get("/status").json()["operation"] is None
    assert not configured.router.calls and not configured.local.calls and not configured.gateway.calls


@pytest.mark.parametrize("remote", [False, True])
def test_mismatched_route_or_nonlocal_endpoint_cannot_receive_excerpts(configured, remote):
    if remote:
        configured.config["providers"]["direct"]["base_url"] = "http://192.0.2.1:8080/v1"
    else:
        configured.router.model = "other"
    with configured.build() as client:
        response = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]})
    assert response.status_code == 503 and response.json()["error"]["code"] == "knowledge_model_unavailable"
    assert not configured.local.calls and not configured.gateway.calls


def test_disabled_is_default(configured):
    del configured.config["knowledge_base"]
    with configured.build() as client:
        assert client.get("/knowledge/files").json() == {"enabled": False, "files": []}
        response = client.post("/chat", json={"message": QUESTION, "knowledge_file_ids": ["a"]})
        assert response.json()["error"]["code"] == "knowledge_disabled"
    assert not configured.router.calls and not configured.local.calls
