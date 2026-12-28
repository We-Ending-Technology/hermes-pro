from backend.app.api_videos import _public_video


def test_public_video_response_never_exposes_internal_paths_or_upload_tokens():
    row = {
        "id": "video-id",
        "status": "uploaded_private",
        "video_path": "/tmp/private/final.mp4",
        "thumbnail_path": "/tmp/private/thumb.jpg",
        "youtube_upload_session_url": "https://upload.example/session-secret",
        "script": {"private": "script"},
        "audit_report": {"private": "audit"},
        "captions_srt": "1\n00:00:00,000 --> 00:00:01,000\nTexto",
        "video_bytes": 1024,
        "youtube_video_id": "youtube-id",
    }
    result = _public_video(row)
    assert result["has_captions"] is True
    assert result["preview_url"] == "/api/v1/videos/video-id/file"
    assert result["youtube_url"] == "https://www.youtube.com/watch?v=youtube-id"
    assert "video_path" not in result
    assert "thumbnail_path" not in result
    assert "youtube_upload_session_url" not in result
    assert "script" not in result
    assert "captions_srt" not in result
