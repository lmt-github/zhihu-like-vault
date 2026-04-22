import os
from dataclasses import dataclass
from pathlib import Path


def _read_dotenv(path: Path = Path(".env")) -> dict[str, str]:
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _setting(name: str, default: str, dotenv: dict[str, str]) -> str:
    env_name = f"ZHIHU_{name}"
    return os.environ.get(env_name) or dotenv.get(env_name) or default


@dataclass(frozen=True)
class Settings:
    home_url: str
    profile_url: str
    auth_state_path: Path
    raw_data_dir: Path
    processed_data_dir: Path
    markdown_dir: Path
    logs_dir: Path


def load_settings() -> Settings:
    dotenv = _read_dotenv()
    return Settings(
        home_url=_setting("HOME_URL", "https://www.zhihu.com/", dotenv),
        profile_url=_setting(
            "PROFILE_URL",
            "https://www.zhihu.com/people/your-profile-token",
            dotenv,
        ),
        auth_state_path=Path(_setting("AUTH_STATE_PATH", "auth/zhihu_state.json", dotenv)),
        raw_data_dir=Path(_setting("RAW_DATA_DIR", "data/raw", dotenv)),
        processed_data_dir=Path(_setting("PROCESSED_DATA_DIR", "data/processed", dotenv)),
        markdown_dir=Path(_setting("MARKDOWN_DIR", "output/markdown", dotenv)),
        logs_dir=Path(_setting("LOGS_DIR", "logs", dotenv)),
    )
