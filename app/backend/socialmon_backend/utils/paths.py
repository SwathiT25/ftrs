import os
from pathlib import Path

# Project root
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Shared social_media project
#
# In Docker, social_media is mounted at /app/social_media.
# Locally, it remains alongside the backend directory.
_sm_env = os.getenv("SOCIAL_MEDIA_ROOT")
_candidates = [
    Path(_sm_env).resolve() if _sm_env else None,
    (PROJECT_ROOT / "social_media").resolve(),
    (PROJECT_ROOT.parent / "social_media").resolve(),
]
SOCIAL_MEDIA_ROOT = next(
    (p for p in _candidates if p and (p / "facebook").is_dir()),
    (PROJECT_ROOT / "social_media").resolve(),
)

# Platform roots

YOUTUBE_ROOT = SOCIAL_MEDIA_ROOT / "YOUTUBE1"
# Lower-case "linkedin" — the directory on disk. Upstream this read "linkedIn",
# which resolves fine on Windows/macOS but misses on the Linux container's
# case-sensitive filesystem, silently emptying every LinkedIn log view.
LINKEDIN_ROOT = SOCIAL_MEDIA_ROOT / "linkedin"
SNAPCHAT_ROOT = SOCIAL_MEDIA_ROOT / "snapchat"
PINTEREST_ROOT = SOCIAL_MEDIA_ROOT / "pinterest"
TWITTER_ROOT = SOCIAL_MEDIA_ROOT / "twitter"
REDDIT_ROOT = SOCIAL_MEDIA_ROOT / "reddit"
FACEBOOK_ROOT = SOCIAL_MEDIA_ROOT / "facebook"
INSTAGRAM_ROOT = SOCIAL_MEDIA_ROOT / "instagram"
TELEGRAM_ROOT = SOCIAL_MEDIA_ROOT / "telegram"
WHATSAPP_ROOT = SOCIAL_MEDIA_ROOT / "whatsapp"

# Baidu Tieba uses the shared social_media root in this project.
BAIDU_TIEBA_ROOT = SOCIAL_MEDIA_ROOT

# Baidu Video has its own scraper directory.
_BAIDU_VIDEO_CANDIDATES = [
    SOCIAL_MEDIA_ROOT / "BaiduVideo",
    SOCIAL_MEDIA_ROOT / "baidu_video",
    PROJECT_ROOT / "BaiduVideo",
    PROJECT_ROOT / "baidu_video",
]
BAIDU_VIDEO_ROOT = next(
    (path for path in _BAIDU_VIDEO_CANDIDATES if path.is_dir()),
    _BAIDU_VIDEO_CANDIDATES[0],
)

# Baidu Image has its own scraper directory (social_media/BaiduImage).
_BAIDU_IMAGE_CANDIDATES = [
    SOCIAL_MEDIA_ROOT / "BaiduImage",
    SOCIAL_MEDIA_ROOT / "baidu_image",
    SOCIAL_MEDIA_ROOT / "BaiduImages",
    PROJECT_ROOT / "BaiduImage",
    PROJECT_ROOT / "baidu_image",
]
BAIDU_IMAGE_ROOT = next(
    (path for path in _BAIDU_IMAGE_CANDIDATES if path.is_dir()),
    _BAIDU_IMAGE_CANDIDATES[0],
)

MASTODON_ROOT = SOCIAL_MEDIA_ROOT / "Mastodon_Social"

# Discord has its own scraper directory (social_media/Discord).
_DISCORD_CANDIDATES = [
    SOCIAL_MEDIA_ROOT / "Discord",
    SOCIAL_MEDIA_ROOT / "discord",
    SOCIAL_MEDIA_ROOT / "discord_scraper",
    PROJECT_ROOT / "Discord",
]
DISCORD_ROOT = next(
    (path for path in _DISCORD_CANDIDATES if path.is_dir()),
    _DISCORD_CANDIDATES[0],
)

TIKTOK_ROOT = SOCIAL_MEDIA_ROOT / "tiktok"
TRUTHSOCIAL_ROOT = SOCIAL_MEDIA_ROOT / "truth_social"

# Weibo scraper directory: social_media/Weibo. Pick the candidate that
# actually contains config/keywords.json.
_WEIBO_CANDIDATES = [
    SOCIAL_MEDIA_ROOT / "Weibo",
    SOCIAL_MEDIA_ROOT / "weibo",
    SOCIAL_MEDIA_ROOT / "wiebo",
]
WEIBO_ROOT = next(
    (p for p in _WEIBO_CANDIDATES if (p / "config" / "keywords.json").is_file()),
    _WEIBO_CANDIDATES[0],
)

CHIRPWIRE_ROOT = SOCIAL_MEDIA_ROOT / "ChirpWire"

# Rocket.Chat scraper directory: social_media/RocketChat (contains
# rocketchat_data.py, config/config.json and logs/.logs/).
_ROCKETCHAT_CANDIDATES = [
    SOCIAL_MEDIA_ROOT / "RocketChat",
    SOCIAL_MEDIA_ROOT / "rocketchat",
    SOCIAL_MEDIA_ROOT / "Rocket.Chat",
    SOCIAL_MEDIA_ROOT / "rocket_chat",
]
ROCKETCHAT_ROOT = next(
    (p for p in _ROCKETCHAT_CANDIDATES if (p / "config" / "config.json").is_file()),
    _ROCKETCHAT_CANDIDATES[0],
)

# Common shared folders

YOUTUBE_LOGS = YOUTUBE_ROOT / "logs"
LINKEDIN_LOGS = LINKEDIN_ROOT / "logs"
SNAPCHAT_LOGS = SNAPCHAT_ROOT / "logs"
TELEGRAM_LOGS = TELEGRAM_ROOT / "logs"
REDDIT_LOGS = REDDIT_ROOT / "logs"
PINTEREST_LOGS = PINTEREST_ROOT / "logs"
FACEBOOK_LOGS = FACEBOOK_ROOT / "logs"
INSTAGRAM_LOGS = INSTAGRAM_ROOT / "logs"
TWITTER_LOGS = TWITTER_ROOT / "logs"
TRUTHSOCIAL_LOGS = TRUTHSOCIAL_ROOT / "logs"
WEIBO_LOGS = WEIBO_ROOT / "logs"
CHIRPWIRE_LOGS = CHIRPWIRE_ROOT / "logs"
ROCKETCHAT_LOGS = ROCKETCHAT_ROOT / "logs"

YOUTUBE_OUTPUT = YOUTUBE_ROOT / "output"
LINKEDIN_OUTPUT = LINKEDIN_ROOT / "output"
TELEGRAM_OUTPUT = TELEGRAM_ROOT / "output"

WHATSAPP_LOGS = WHATSAPP_ROOT / "logs"
WHATSAPP_OUTPUT = WHATSAPP_ROOT / "output"

# Truecaller
TRUECALLER_ROOT = SOCIAL_MEDIA_ROOT / "Truecaller"
TRUECALLER_LOGS = TRUECALLER_ROOT / "logs"
