"""Android release channels and the corresponding OpenArknightsFBS layouts."""

import json
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from httpx2 import URL

from torappu.consts import HG_CN_BASEURL


class Region(StrEnum):
    CN = "CN"
    TW = "TW"
    KR = "KR"
    JP = "JP"
    EN = "EN"

    @classmethod
    def _missing_(cls, value: object):
        if isinstance(value, str):
            return cls.__members__.get(value.upper())
        return None

    def scope(self, directory: Path) -> Path:
        """Retain the pre-regional directory layout for existing CN installs."""
        return directory if self is Region.CN else directory / self.value


@dataclass(frozen=True, slots=True)
class Endpoints:
    version: URL
    assets: URL


def _yostar(host: str) -> Endpoints:
    base = URL(f"https://{host}.yo-star.com/assetbundle/official/Android/")
    return Endpoints(base.join("version"), base.join("assets/"))


ENDPOINTS = {
    Region.CN: Endpoints(
        URL("https://ak-conf.hypergryph.com/config/prod/official/Android/version"),
        HG_CN_BASEURL,
    ),
    Region.TW: Endpoints(
        URL("https://ak-conf-tw.gryphline.com/config/prod/official/Android/version"),
        URL("https://ak-tw.hg-cdn.com/assetbundle/official/Android/assets/"),
    ),
    Region.KR: _yostar("ark-kr-static-online-1300509597"),
    Region.JP: _yostar("ark-jp-static-online"),
    Region.EN: _yostar("ark-us-static-online"),
}


def regional_schemas(root: Path, region: Region, assets: Collection[str]) -> Path:
    """Resolve a pinned schema set and check the manifest's type suffixes.

    A newer schema can silently decode an older table with shifted fields.
    Refuse known-incompatible layouts before writing any decoded files.
    """
    index = root / "regions.json"
    if not index.is_file():
        raise FileNotFoundError(f"missing {index}, update OpenArknightsFBS")
    catalog = json.loads(index.read_bytes())
    profile = catalog["profiles"][catalog["regions"][region.value]]
    directory = root / profile["directory"]
    if not directory.is_dir():
        raise FileNotFoundError(f"missing {region} schemas at {directory}")
    expected: dict[str, str] = profile.get("tableHashes", {})
    for path, suffix in expected.items():
        if path + suffix not in assets:
            raise ValueError(
                f"{region} schema mismatch, expected {path}{suffix}. "
                "Update OpenArknightsFBS or set FBS_DIR to matching schemas."
            )
    return directory
