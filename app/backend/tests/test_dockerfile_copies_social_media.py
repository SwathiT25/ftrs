"""backend/Dockerfile copies an explicit list of folders; socialmon reads its config from social_media/ at runtime."""
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def test_dockerfile_copies_social_media_config():
    assert "COPY social_media ./social_media" in (BACKEND / "Dockerfile").read_text()
    assert (BACKEND / "social_media/YOUTUBE1/config/youtube_keywords.json").is_file()


def test_dockerignore_keeps_social_media():
    ignored = [l.strip() for l in (BACKEND / ".dockerignore").read_text().splitlines()]
    assert not any(l.startswith("social_media") for l in ignored)
