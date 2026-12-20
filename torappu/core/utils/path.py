import re

# Older resource versions use an underscore before the suffix, newer ones a dash.
RES_VERSION_PATTERN = re.compile(
    r"^(?P<timestamp>[0-9]{2}(?:-[0-9]{2}){5})[-_][0-9a-f]+\Z"
)


def resource_timestamp(version: str) -> str:
    match = RES_VERSION_PATTERN.fullmatch(version)
    if match is None:
        raise ValueError(f"invalid resource version {version!r}")
    return match["timestamp"]


def hg_normalize_url(path: str) -> str:
    return path.replace("\\", "/").replace("/", "_").replace("#", "__")
