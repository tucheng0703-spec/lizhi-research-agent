from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from backend.repositories.agent_repository import AgentRepository

from backend.agents.library_manager import PersonalLibraryManager
from backend.agents.intent import IntentRecognizer
from backend.agents.model_provider import ModelResponseError
from backend.agents.research_agent import ResearchAgent
from backend.agents.tools import ToolInvocationError
from backend.agents.workflows import WorkflowRouter
from backend.agents.workflows import MultiRoundRetriever, RetrievalRound
from backend.schemas.agent import EvidenceItem
from backend.schemas.permission import PermissionAction, PermissionRequestCreate


def approve_import(client, path: Path) -> str:
    requested = client.post(
        "/api/permissions/request",
        json={
            "action": "import",
            "target": str(path),
            "reason": "建立科研智能体测试证据库",
        },
    )
    permission_id = requested.json()["id"]
    client.post(
        f"/api/permissions/{permission_id}/decision",
        json={"approved": True},
    )
    return permission_id


def wait_for_batch(client, batch_id: str) -> dict:
    for _ in range(100):
        batch = client.get(f"/api/imports/{batch_id}").json()
        if batch["status"] in {"completed", "failed"}:
            return batch
        time.sleep(0.03)
    raise AssertionError("import batch did not finish")


def seed_evidence(client, tmp_path: Path) -> None:
    library = tmp_path / "evidence"
    library.mkdir()
    (library / "peer-support.txt").write_text(
        "在线同伴支持能够通过情绪支持帮助慢性病患者克服健康恐惧。"
        "同伴分享自身经验还可以降低患者的不确定感。",
        encoding="utf-8",
    )
    (library / "information-support.txt").write_text(
        "在线同伴通过信息支持帮助慢性病患者理解治疗方案，"
        "并通过经验交流缓解健康恐惧。",
        encoding="utf-8",
    )
    permission_id = approve_import(client, library)
    space_id = client.get("/api/spaces").json()[0]["id"]
    started = client.post(
        "/api/library/import",
        json={
            "permission_id": permission_id,
            "path": str(library),
            "space_id": space_id,
            "recursive": True,
        },
    )
    batch = wait_for_batch(client, started.json()["id"])
    assert batch["failed"] == 0


def test_agent_runs_tools_and_validates_page_citations(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    index = client.get("/api/agent/index")
    assert index.status_code == 200
    assert index.json()["pages"] == 2
    assert index.json()["chunks"] == 2

    response = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者克服健康恐惧？",
            "max_evidence": 6,
        },
    )
    assert response.status_code == 201
    run = response.json()
    assert run["status"] == "completed"
    assert run["mode"] == "evidence_only"
    assert len(run["citations"]) >= 2
    assert all(item["verified"] for item in run["citations"])
    assert all(
        f"〔{item['marker']}〕" in run["answer"]
        for item in run["citations"]
    )
    assert any(
        step["tool_name"] == "search_local_literature"
        for step in run["steps"]
    )
    assert run["steps"][-1]["tool_name"] == "validate_citations"


def test_agent_stops_when_local_evidence_is_missing(client, tmp_path: Path):
    seed_evidence(client, tmp_path)
    response = client.post(
        "/api/agent/runs",
        json={"question": "量子引力如何改变黑洞事件视界？"},
    )
    run = response.json()
    assert run["status"] == "insufficient_evidence"
    assert run["stop_reason"] == "no_local_evidence"
    assert run["citations"] == []


def test_agent_run_can_be_read_back(client, tmp_path: Path):
    seed_evidence(client, tmp_path)
    created = client.post(
        "/api/agent/runs",
        json={"question": "在线同伴如何提供信息支持？"},
    ).json()
    fetched = client.get(f"/api/agent/runs/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == created["id"]
    listed = client.get("/api/agent/runs").json()
    assert listed[0]["id"] == created["id"]


def test_agent_runs_can_be_filtered_by_session(client, tmp_path: Path):
    seed_evidence(client, tmp_path)
    first = client.post(
        "/api/agent/runs",
        json={"question": "在线同伴如何提供信息支持？"},
    ).json()
    second = client.post(
        "/api/agent/runs",
        json={
            "question": "那情绪支持起什么作用？",
            "session_id": first["session_id"],
        },
    ).json()
    client.post(
        "/api/agent/runs",
        json={"question": "量子引力如何改变黑洞事件视界？"},
    )

    filtered = client.get(
        "/api/agent/runs",
        params={"session_id": first["session_id"]},
    )
    assert filtered.status_code == 200
    run_ids = [item["id"] for item in filtered.json()]
    assert run_ids == [second["id"], first["id"]]


def test_agent_augments_query_and_runs_multi_round_retrieval(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    run = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者克服健康恐惧？",
            "max_evidence": 6,
        },
    ).json()
    augmentation = next(
        step for step in run["steps"]
        if step["step_type"] == "query_augmentation"
    )
    assert augmentation["input"]["original_query"].startswith("在线同伴")
    assert "online peers" in augmentation["output"]["augmented_query"]
    assert augmentation["output"]["additions"]
    assert augmentation["output"]["reasons"]
    retrieval_rounds = {
        step["input"]["round_name"]
        for step in run["steps"]
        if step["tool_name"] == "search_local_literature"
    }
    assert len(retrieval_rounds) >= 2
    assert run["plan"]["workflow"] == "mechanism_analysis"


def test_agent_reuses_session_and_detects_intent_switch(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    first = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者克服健康恐惧？"
        },
    ).json()
    follow_up = client.post(
        "/api/agent/runs",
        json={
            "question": "那信息支持具体起什么作用？",
            "session_id": first["session_id"],
        },
    ).json()
    assert follow_up["session_id"] == first["session_id"]
    assert follow_up["slots"]["topic"] == first["slots"]["topic"]
    assert follow_up["intent_transition"] in {"continue", "refine"}

    switched = client.post(
        "/api/agent/runs",
        json={
            "question": "改为比较情绪支持与信息支持",
            "session_id": first["session_id"],
        },
    ).json()
    assert switched["intent"] == "comparison"
    assert switched["intent_transition"] == "switch"
    assert switched["slots"]["comparison_a"] == "情绪支持"
    assert switched["slots"]["comparison_b"] == "信息支持"


def test_agent_asks_for_missing_comparison_slots_before_retrieval(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    run = client.post(
        "/api/agent/runs",
        json={"question": "请比较这两种方法"},
    ).json()
    assert run["status"] == "needs_clarification"
    assert set(run["missing_slots"]) == {"comparison_a", "comparison_b"}
    assert "请补充" in run["answer"]
    assert not any(
        step["tool_name"] == "search_local_literature"
        for step in run["steps"]
    )


def test_personal_library_can_be_imported_indexed_and_queried(
    client, tmp_path: Path
):
    library = tmp_path / "my-own-papers"
    library.mkdir()
    (library / "custom-topic.txt").write_text(
        "社区花园通过共同劳动增加邻里互动，并可能提升居民的地方依恋。",
        encoding="utf-8",
    )
    state = client.app.state
    manager = PersonalLibraryManager(
        documents=state.document_repository,
        permissions=state.permission_service,
        library=state.library_service,
        agent_repository=state.agent_repository,
    )
    permission = state.permission_service.request(
        PermissionRequestCreate(
            action=PermissionAction.IMPORT,
            target=str(library),
            reason="测试用户导入自己的文献",
        )
    )
    state.permission_service.decide(permission.id, True)
    result = manager.import_approved(
        permission.id,
        library,
        space_name="城市社区研究",
        discipline="城市治理",
        research_question="社区空间如何影响居民关系？",
        recursive=True,
    )
    assert result.batch.imported == 1
    assert result.indexed_pages == 1
    run = client.post(
        "/api/agent/runs",
        json={
            "question": "社区花园如何影响邻里互动？",
            "space_id": result.space.id,
        },
    ).json()
    assert run["status"] == "completed"
    assert run["citations"][0]["title"] == "custom topic"


def test_source_lookup_extracts_focus_and_avoids_generic_query_terms():
    question = "我想知道我的风险分层是那一篇文献"
    decision = IntentRecognizer().recognize(question)
    assert decision.intent.value == "evidence_lookup"
    assert decision.slots["focus"] == "风险分层"
    router = WorkflowRouter()
    augmentation = router.augment_query(question, decision)
    assert "risk stratification" in augmentation.augmented_query
    assert "evidence findings" not in augmentation.augmented_query
    rounds = router.build_rounds(question, decision, augmentation)
    assert rounds[0].queries[0] == "风险分层"
    assert sum(len(item.queries) for item in rounds) == 3


def test_semantic_gate_rejects_unrelated_fragment_match():
    item = EvidenceItem(
        chunk_id="fragment",
        document_id="document",
        title="Distance effects in online healthcare",
        authors=[],
        year=2022,
        doi=None,
        page_number=6,
        quote="The gravity equation is commonly used in economics.",
        score=1.0,
        relative_path="fragment.txt",
    )
    augmented_query = (
        "量子引力如何改变黑洞事件视界 quantum gravity "
        "black hole event horizon mechanism pathway"
    )
    assert MultiRoundRetriever._semantic_coverage(
        item, augmented_query
    ) == 0
def test_cross_lingual_title_boost_prioritizes_target_medical_team_paper():
    query = "医生医疗团队在不同风险的疾病下的作用，找出相似论文"
    target = (
        "Does the physicians’ medical team joining behavior affect their "
        "performance on an online healthcare platform? Evidence from two "
        "quasi-experiments"
    )
    distractor = "在线医疗平台患者择医行为研究：医生团队的作用"
    assert AgentRepository._title_concept_score(
        target, query
    ) > AgentRepository._title_concept_score(distractor, query)
    fallback_terms = WorkflowRouter._expanded_queries(
        query, {"population": "医生 团队"}
    )
    assert any("medical team" in item for item in fallback_terms)
    assert any("physician performance" in item for item in fallback_terms)


def test_pdf_metadata_mojibake_is_repaired():
    broken = (
        "Does the physiciansâ&#x80;&#x99; medical team joining behavior "
        "affect their performance"
    )
    assert "physicians’ medical team" in (
        AgentRepository._clean_metadata_text(broken)
    )


def test_multi_round_fusion_keeps_cross_lingual_target_title_ahead():
    query = (
        "医生医疗团队在不同风险的疾病下的作用 "
        "online medical teams physician performance"
    )
    target = (
        "Does the physicians’ medical team joining behavior affect their "
        "performance on an online healthcare platform?"
    )
    distractor = "在线医疗平台患者择医行为研究：医生团队的作用"
    assert MultiRoundRetriever._title_alignment(
        target, query
    ) > MultiRoundRetriever._title_alignment(distractor, query)


def test_literature_finding_ranks_title_alignment_before_repeated_fragments():
    query = (
        "医生医疗团队在不同风险的疾病下的作用，找出相似论文 "
        "medical team physician team disease risk role function"
    )
    distractor = EvidenceItem(
        chunk_id="cn",
        document_id="cn-doc",
        title="在线医疗平台患者择医行为研究：医生团队的作用",
        authors=[],
        year=2020,
        doi=None,
        page_number=2,
        quote="医生团队会影响患者在在线医疗平台中的选择行为。",
        score=10,
        relative_path="cn.pdf",
    )
    target = EvidenceItem(
        chunk_id="en",
        document_id="en-doc",
        title=(
            "Does the physicians’ medical team joining behavior affect "
            "their performance on an online healthcare platform?"
        ),
        authors=[],
        year=2023,
        doi="10.1016/j.tre.2023.103040",
        page_number=2,
        quote=(
            "We examine medical team joining behavior and physicians' "
            "performance on an online healthcare platform."
        ),
        score=9,
        relative_path="en.pdf",
    )

    class FakeTools:
        @staticmethod
        def search_local_literature(*args, **kwargs):
            return [distractor, target]

    selected, _ = MultiRoundRetriever(FakeTools()).retrieve(
        [RetrievalRound("exact_keywords", [query])],
        max_evidence=2,
        space_id=None,
        anchor_query=query,
    )
    assert selected[0].doi == "10.1016/j.tre.2023.103040"
    assert len({item.document_id for item in selected}) == len(selected)
    answer = ResearchAgent._literature_finding_answer(selected)
    assert "10.1016/j.tre.2023.103040" in answer
    assert "〔1〕" in answer


def test_model_response_failure_falls_back_to_verified_local_evidence(
    client, tmp_path: Path, monkeypatch
):
    seed_evidence(client, tmp_path)
    space_id = client.get("/api/spaces").json()[0]["id"]
    client.post("/api/agent/index/rebuild")

    def fail_generation(*args, **kwargs):
        raise ModelResponseError("temporary provider response failure")

    provider_type = type(client.app.state.model_provider)
    monkeypatch.setattr(provider_type, "configured", property(lambda self: True))
    monkeypatch.setattr(provider_type, "generate_json", lambda *args, **kwargs: {})
    monkeypatch.setattr(provider_type, "generate", fail_generation)
    run = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者缓解健康恐惧？",
            "space_id": space_id,
        },
    ).json()
    assert run["status"] == "completed"
    assert run["mode"] == "evidence_only"
    assert run["citations"]
    synthesis = next(
        step for step in run["steps"] if step["step_type"] == "synthesis"
    )
    assert synthesis["output"]["model_fallback"] == "ModelResponseError"


def test_user_can_restore_history_memory_and_team_trace(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    space_id = client.get("/api/spaces").json()[0]["id"]
    first = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者克服健康恐惧？",
            "space_id": space_id,
        },
    ).json()
    follow_up = client.post(
        "/api/agent/runs",
        json={
            "question": "根据现有文献进一步分析这个内容",
            "session_id": first["session_id"],
            "space_id": space_id,
        },
    ).json()

    sessions = client.get(
        "/api/agent/sessions",
        params={"space_id": space_id},
    )
    assert sessions.status_code == 200
    summary = sessions.json()[0]
    assert summary["id"] == first["session_id"]
    assert summary["message_count"] == 4
    assert summary["current_topic"]

    detail = client.get(
        f"/api/agent/sessions/{first['session_id']}"
    )
    assert detail.status_code == 200
    payload = detail.json()
    assert [run["id"] for run in payload["runs"]] == [
        first["id"],
        follow_up["id"],
    ]
    assert len(payload["memory"]["recent_questions"]) == 2
    memory_step = next(
        step
        for step in follow_up["steps"]
        if step["step_type"] == "memory_resolution"
    )
    assert "current_topic" in memory_step["output"]["memory_used"]
    route = next(
        step
        for step in follow_up["steps"]
        if step["step_type"] == "team_routing"
    )
    assert {
        "research_coordinator",
        "literature_researcher",
        "research_analyst",
    }.issubset(set(route["output"]["roles"]))
    assert any(
        step["tool_name"] == "document_reader_agent"
        for step in follow_up["steps"]
    )


def test_relation_analysis_reuses_session_documents_and_exposes_progress(
    client, tmp_path: Path, monkeypatch
):
    seed_evidence(client, tmp_path)
    space_id = client.get("/api/spaces").json()[0]["id"]
    first = client.post(
        "/api/agent/runs",
        json={
            "question": "在线同伴如何帮助慢性病患者克服健康恐惧？",
            "space_id": space_id,
        },
    ).json()
    assert first["citations"]

    provider_type = type(client.app.state.model_provider)
    monkeypatch.setattr(provider_type, "configured", property(lambda self: True))
    monkeypatch.setattr(
        client.app.state.model_provider,
        "model",
        "deepseek-v4-flash",
    )
    monkeypatch.setattr(
        provider_type,
        "generate_json",
        lambda *args, **kwargs: {
            "direct_answer": "这些文献从互补角度解释同一研究问题。",
            "claims": [
                {
                    "claim_id": "c1",
                    "text": "现有文献形成了可核验的互补关系。",
                    "claim_type": "cross_document_inference",
                    "citation_markers": [1],
                    "confidence": "medium",
                    "boundary_conditions": [],
                }
            ],
            "conflicts": [],
            "evidence_gaps": [],
            "follow_up_suggestion": "",
        },
    )
    follow_up = client.post(
        "/api/agent/runs",
        json={
            "question": "帮我分析一下这几篇论文之间的关联",
            "session_id": first["session_id"],
            "space_id": space_id,
        },
    ).json()

    assert follow_up["intent"] == "relation_analysis"
    scope = next(
        step
        for step in follow_up["steps"]
        if step["step_type"] == "evidence_scope_resolution"
    )
    assert scope["output"]["full_library_search_skipped"] is True
    assert not any(
        step["tool_name"] == "search_local_literature"
        for step in follow_up["steps"]
    )
    request_step = next(
        step
        for step in follow_up["steps"]
        if step["step_type"] == "model_request"
    )
    assert request_step["output"]["model_name"]
    assert request_step["output"]["thinking"] == "disabled"
    analysis_input = request_step["input"]["analysis_request"]
    assert analysis_input["intent"] == "relation_analysis"
    assert analysis_input["memory_topic"]
    assert analysis_input["document_scope"]["full_library_search_skipped"] is True
    assert analysis_input["evidence_package_id"]

    progress = client.get(
        f"/api/agent/runs/{follow_up['id']}/progress"
    )
    assert progress.status_code == 200
    progress_body = progress.json()
    assert progress_body["intent"] == "relation_analysis"
    assert "answer" not in progress_body
    assert progress_body["steps"]


def test_metadata_question_uses_structured_authors_without_model(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    database_path = client.app.state.settings.database_path
    with sqlite3.connect(database_path) as connection:
        document_id = connection.execute(
            "SELECT id FROM documents WHERE status = 'parsed' LIMIT 1"
        ).fetchone()[0]
        connection.execute(
            """
            UPDATE documents
            SET title = ?, normalized_title = ?, authors_json = ?,
                year = ?, doi = ?
            WHERE id = ?
            """,
            (
                "Online Peer Support and Health Fear",
                "onlinepeersupportandhealthfear",
                json.dumps(["Lin Jia", "Han Yang"]),
                2024,
                "10.1234/peer.2024.1",
                document_id,
            ),
        )
    run = client.post(
        "/api/agent/runs",
        json={
            "question": (
                "Online Peer Support and Health Fear 这是谁的文章，作者是谁？"
            )
        },
    ).json()
    assert run["status"] == "completed"
    assert run["mode"] == "evidence_only"
    assert "Lin Jia、Han Yang" in run["answer"]
    assert "10.1234/peer.2024.1" in run["answer"]
    assert run["citations"][0]["authors"] == ["Lin Jia", "Han Yang"]


def test_user_can_select_and_archive_finished_sessions(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    first = client.post(
        "/api/agent/runs",
        json={"question": "在线同伴如何提供信息支持？"},
    ).json()
    second = client.post(
        "/api/agent/runs",
        json={"question": "在线同伴如何提供情绪支持？"},
    ).json()
    response = client.post(
        "/api/agent/sessions/archive",
        json={"session_ids": [first["session_id"]]},
    )
    assert response.status_code == 200
    assert response.json()["archived"] == 1
    listed_ids = {
        item["id"] for item in client.get("/api/agent/sessions").json()
    }
    assert first["session_id"] not in listed_ids
    assert second["session_id"] in listed_ids
    assert client.get(
        f"/api/agent/sessions/{first['session_id']}"
    ).status_code == 200


def test_scout_locates_and_reader_opens_target_document(
    client, tmp_path: Path
):
    library = tmp_path / "team-papers"
    library.mkdir()
    (library / "medical-team-joining-performance.txt").write_text(
        (
            "Does the physicians' medical team joining behavior affect "
            "their performance on an online healthcare platform? "
            "Evidence from two quasi-experiments. The study examines "
            "medical team joining and physician performance."
        ),
        encoding="utf-8",
    )
    (library / "patient-choice.txt").write_text(
        (
            "Patient choice on online healthcare platforms is affected "
            "by physician service quality and consultation experience."
        ),
        encoding="utf-8",
    )
    permission_id = approve_import(client, library)
    space_id = client.get("/api/spaces").json()[0]["id"]
    started = client.post(
        "/api/library/import",
        json={
            "permission_id": permission_id,
            "path": str(library),
            "space_id": space_id,
            "recursive": True,
        },
    )
    assert wait_for_batch(client, started.json()["id"])["failed"] == 0

    tools = client.app.state.research_tools
    candidates = tools.locate_relevant_documents(
        "医疗团队加入如何影响医生绩效",
        space_id=space_id,
        limit=5,
    )
    assert candidates
    assert "medical team joining" in candidates[0].title.lower()
    evidence = tools.deep_read_documents(
        "医疗团队加入如何影响医生绩效",
        [candidates[0].document_id],
        limit=4,
    )
    assert evidence
    assert evidence[0].document_id == candidates[0].document_id
    assert "medical team" in evidence[0].quote.lower()


def test_async_user_run_exposes_progress_without_blocking(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    started = client.post(
        "/api/agent/runs/async",
        json={"question": "在线同伴如何提供信息支持？"},
    )
    assert started.status_code == 202
    run_id = started.json()["id"]
    terminal = {
        "completed",
        "failed",
        "needs_clarification",
        "insufficient_evidence",
    }
    for _ in range(100):
        run = client.get(f"/api/agent/runs/{run_id}").json()
        if run["status"] in terminal:
            break
        time.sleep(0.03)
    assert run["status"] == "completed"
    assert any(
        step["step_type"] == "team_routing"
        for step in run["steps"]
    )


def test_pending_task_resumes_original_intent_and_fills_slots(
    client, tmp_path: Path
):
    seed_evidence(client, tmp_path)
    first = client.post(
        "/api/agent/runs",
        json={"question": "请比较这两种方法"},
    ).json()

    resumed = client.post(
        "/api/agent/runs",
        json={
            "question": "情绪支持和信息支持",
            "session_id": first["session_id"],
        },
    ).json()

    assert resumed["intent"] == "comparison"
    assert resumed["missing_slots"] == []
    assert resumed["slots"]["comparison_a"] == "情绪支持"
    assert resumed["slots"]["comparison_b"] == "信息支持"
    assert any(
        step["step_type"] == "pending_task_resume"
        for step in resumed["steps"]
    )
    assert (
        client.app.state.agent_repository.get_active_pending_task(
            first["session_id"]
        )
        is None
    )


def test_retrieval_failure_is_recoverable_and_persisted_as_events(
    client, monkeypatch
):
    tools = client.app.state.research_tools

    def unavailable(*args, **kwargs):
        raise ToolInvocationError(
            "sqlite busy",
            retryable=True,
            attempts=2,
            timed_out=True,
        )

    monkeypatch.setattr(tools, "locate_relevant_documents", unavailable)
    monkeypatch.setattr(tools, "search_local_literature", unavailable)
    monkeypatch.setattr(tools, "deep_read_documents", unavailable)

    run = client.post(
        "/api/agent/runs",
        json={"question": "在线同伴如何帮助慢性病患者？"},
    ).json()

    assert run["status"] == "recoverable_error"
    assert run["stop_reason"] == "retrieval_temporarily_unavailable"
    assert any(
        step["step_type"] == "retrieval_recovery"
        for step in run["steps"]
    )
    events = client.app.state.agent_repository.list_events(run["id"])
    assert any(event.event_type == "step" for event in events)
    assert events[-1].status == "recoverable_error"

    stream = client.get(f"/api/agent/runs/{run['id']}/events")
    assert stream.status_code == 200
    assert "event: step" in stream.text
    assert "event: stream_end" in stream.text
