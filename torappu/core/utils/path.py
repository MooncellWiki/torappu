import re

# Older resource versions use an underscore before the suffix, newer ones a dash.
RES_VERSION_PATTERN = re.compile(
    r"^(?P<timestamp>[0-9]{2}(?:-[0-9]{2}){5})[-_][0-9a-f]+\Z"
)


def hg_normalize_url(path: str) -> str:
    return path.replace("\\", "/").replace("/", "_").replace("#", "__")
