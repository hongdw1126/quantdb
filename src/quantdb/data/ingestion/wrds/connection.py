"""계정 정보를 읽고 WRDS 연결을 생성한다."""

import json
from pathlib import Path


def load_credentials(env_path: Path) -> tuple[str, str]:
    """프로젝트의 .env 파일에서 WRDS 아이디와 비밀번호를 읽는다."""
    values = {}
    credential_keys = ("WRDS_USERNAME", "WRDS_PASSWORD")
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            key = key.strip()
            if separator and key in credential_keys:
                value = value.strip()
                values[key] = json.loads(value) if value.startswith('"') else value.strip("'")

    return values.get("WRDS_USERNAME", ""), values.get("WRDS_PASSWORD", "")


def create_connection(username: str, password: str):
    """with 블록을 벗어날 때 닫히는 WRDS 연결을 연다."""
    import wrds

    return wrds.Connection(
        wrds_username=username,
        wrds_password=password,
    )
