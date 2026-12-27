from collections.abc import Collection
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from torappu.consts import BASE_DIR
from torappu.regions import Region, regional_schemas


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        populate_by_name=True,
    )

    environment: Literal["production", "debug"] = "debug"

    region: Region = Field(default=Region.CN, validation_alias="TORAPPU_REGION")

    log_level: int | str = "DEBUG"

    timeout: int = 10

    max_concurrent_downloads: int = 16

    sentry_dsn: str | None = None

    # Filesystem layout. Defaults anchor to the repository root (what the
    # editable install and the Docker image use); override via STORAGE_DIR /
    # FBS_DIR / ASSETS_DIR or constructor kwargs when torappu is installed as a
    # wheel or embedded as a library.
    storage_dir: Path = BASE_DIR / "storage"
    fbs_dir: Path = BASE_DIR / "OpenArknightsFBS" / "FBS"
    assets_dir: Path = BASE_DIR / "assets"

    @field_validator("storage_dir", "fbs_dir", "assets_dir")
    @classmethod
    def _expand_user(cls, value: Path) -> Path:
        return value.expanduser()

    @property
    def assetbundle_dir(self) -> Path:
        return self.region.scope(self.storage_dir / "assetbundle")

    @property
    def hot_update_list_dir(self) -> Path:
        return self.region.scope(self.storage_dir / "hot_update_list")

    @property
    def gamedata_dir(self) -> Path:
        return self.region.scope(self.storage_dir / "asset" / "gamedata")

    @property
    def raw_dir(self) -> Path:
        return self.region.scope(self.storage_dir / "asset" / "raw")

    def for_region(self, region: Region | str) -> "Config":
        return self.model_copy(update={"region": Region(region)})

    def gamedata_schemas(self, assets: Collection[str]) -> Path:
        if self.region is Region.CN:
            return self.fbs_dir
        # Explicit standalone schema directories support historical snapshots.
        if (
            "fbs_dir" in self.model_fields_set
            and not (self.fbs_dir.parent / "regions.json").is_file()
        ):
            return self.fbs_dir
        return regional_schemas(self.fbs_dir.parent, self.region, assets)

    def is_production(self):
        return self.environment == "production"
