from backend.app.services.video_factory import (
    _format_srt_timestamp,
    audit_script,
    build_srt,
    build_kids_script,
    parse_and_audit_script,
)


def sample_script():
    return {
        "title": "Como organizar melhor sua rotina",
        "description": "Um guia prático e original para organizar tarefas, prioridades e tempo no dia a dia.",
        "tags": ["rotina", "organização", "produtividade"],
        "scenes": [
            {
                "heading": f"Etapa {index}",
                "caption": f"Etapa prática {index}",
                "narration": (
                    "Comece identificando uma tarefa importante e divida essa atividade "
                    "em pequenas ações que possam ser realizadas com clareza e consistência."
                ),
            }
            for index in range(1, 6)
        ],
    }


def test_video_script_audit_accepts_valid_evergreen_script():
    result = audit_script(sample_script())
    assert result["passed"] is True
    assert result["scene_count"] == 5


def test_video_script_audit_rejects_guaranteed_income_claims():
    script = sample_script()
    script["description"] = "Este método oferece renda garantida para qualquer pessoa."
    result = audit_script(script)
    assert result["passed"] is False
    assert any("renda garantida" in error for error in result["errors"])


def test_srt_timestamps_and_captions_are_valid():
    assert _format_srt_timestamp(62.345) == "00:01:02,345"
    srt = build_srt(sample_script()["scenes"][:2], [4.0, 5.0])
    assert "00:00:00,000 --> 00:00:04,000" in srt
    assert "00:00:04,000 --> 00:00:09,000" in srt
    assert srt.startswith("1\n")


def test_script_parser_accepts_json_code_fence():
    fence = chr(96) * 3
    raw = fence + "json\n" + __import__("json").dumps(sample_script()) + "\n" + fence
    parsed, audit = parse_and_audit_script(raw)
    assert parsed["source_policy"] == "evergreen_original_no_external_claims"
    assert audit["passed"] is True


def test_offline_kids_story_is_audited_and_cost_free():
    script, audit = build_kids_script("amizade", target_seconds=60)
    assert audit["passed"] is True
    assert script["audience"] == "children"
    assert script["made_for_kids"] is True
    assert script["source_policy"] == "original_offline_template"
    assert len(script["scenes"]) == 5
    assert all(18 <= len(scene["narration"].split()) <= 90 for scene in script["scenes"])
